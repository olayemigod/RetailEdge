from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import frappe
from frappe import _

from retailedge.branch_assignment import (
	get_active_branch_assignments,
	get_assignment_branches,
	has_branch_assignments,
)
from retailedge.branch_context import (
	get_user_allowed_branches,
	resolve_branch_from_opening_shift,
	resolve_branch_from_pos_profile,
	resolve_branch_from_user,
	user_has_global_branch_access,
	validate_user_branch_access,
)
from retailedge.branch_profile import (
	get_branch_profile_defaults,
	get_enabled_branch_profile_companies,
	get_enabled_branch_profiles,
	get_user_branch_profiles,
	resolve_branch_pos_requirement,
	user_has_pos_profile_assignment,
)
from retailedge.user_readiness import SETUP_INCOMPLETE_MESSAGE, get_retailedge_user_readiness

OPERATING_CONTEXT_TTL_SECONDS = 12 * 60 * 60
OPERATING_CONTEXT_CACHE_PREFIX = "retailedge:operating-context"
OPERATING_CONTEXT_SESSION_KEY = "retailedge_operating_context"


@contextmanager
def company_wide_report_read(company):
	"""Read-only request scope for Hub report composition; never write session/defaults."""
	user = frappe.session.user
	company = _clean(company)
	if not company or not can_use_company_wide_branch_view(company=company, user=user):
		frappe.throw(_("You do not have company-wide Branch reporting access."), frappe.PermissionError)
	previous = getattr(frappe.flags, "retailedge_report_read_scope", None)
	frappe.flags.retailedge_report_read_scope = (user, company)
	try:
		yield
	finally:
		frappe.flags.retailedge_report_read_scope = previous


@frappe.whitelist()
def get_operating_context(company: str = "") -> dict[str, Any]:
	"""Return the current session-scoped operating Company/Branch context.

	The operating context guides new work only. Existing documents continue to use
	their stored Company/Branch/Warehouse truth and are never rewritten from this
	selection.
	"""
	user = frappe.session.user
	requested_company = _clean(company)
	read_context = getattr(getattr(frappe, "flags", None), "retailedge_report_read_scope", None)
	if read_context and read_context[0] == user:
		if requested_company and requested_company != read_context[1]:
			frappe.throw(_("The requested Company is outside this reporting scope."), frappe.PermissionError)
		return _build_context(company=read_context[1], branch="", user=user, source="report_read", company_wide=True)
	persisted = _read_session_context()
	cached = persisted or _read_cached_context(user=user)

	shared, shared_blocker = _resolve_shared_operating_context(
		requested_company=requested_company, user=user, cached=cached
	)
	if shared is not None:
		return shared

	if cached:
		cached_company = _clean(cached.get("company"))
		company_wide = bool(cached.get("company_wide"))
		validated = (
			_validate_company_wide_context(
				company=cached_company,
				user=user,
				throw=False,
			)
			if company_wide
			else _validate_context(
				company=cached_company,
				branch=_clean(cached.get("branch")),
				user=user,
				throw=False,
			)
		)
		if validated.get("allowed"):
			if not requested_company or validated.get("company") == requested_company:
				context = _build_context(
					company=validated.get("company") or "",
					branch=validated.get("branch") or "",
					user=user,
					source="session",
					company_wide=bool(validated.get("company_wide")),
				)
				if shared_blocker:
					context["shared_branch_blocker"] = shared_blocker
				return context
		else:
			_clear_session_context()
			_clear_cached_context(user=user)

	context = _resolve_fallback_context(company=requested_company, user=user)
	if shared_blocker:
		context["shared_branch_blocker"] = shared_blocker
	return context


def _resolve_shared_operating_context(*, requested_company, user, cached):
	"""Read the permission-checked Foundation selection on every new context read.

	The launcher handshake remains useful, but native Desk routes and direct
	links do not necessarily call it. Do not write session/cache state on GET,
	do not override explicit Company scope, and do not move an open POS shift.
	"""
	if not user or user == "Guest" or getattr(frappe.flags, "retailedge_shared_context_read", False):
		return None, ""
	providers = frappe.get_hooks("processedge_branch_current_providers", default=[])
	if not providers:
		return None, ""
	if len(providers) != 1:
		frappe.throw(_("Shared branch configuration is ambiguous."), frappe.PermissionError)
	frappe.flags.retailedge_shared_context_read = True
	try:
		shared = frappe.get_attr(providers[0])("retailedge", user=user)
	finally:
		frappe.flags.retailedge_shared_context_read = False
	if not shared:
		return None, ""
	company = _clean(shared.get("company"))
	branch = _clean(shared.get("branch"))
	if not company or not branch or (requested_company and requested_company != company):
		return None, ""
	validated = _validate_context(company=company, branch=branch, user=user, throw=False)
	if not validated.get("allowed"):
		return None, ""
	# Only adopt a different shared selection when the existing switch authority
	# would permit it. Keep the native POS session usable if another app has
	# selected a different location; the server still rejects an unsafe switch.
	cached_pair = (_clean(cached.get("company")), _clean(cached.get("branch")))
	if (company, branch) != cached_pair or cached.get("company_wide"):
		blocker = _context_switch_blocker(company=company, branch=branch, user=user)
		if blocker:
			return None, blocker
	return _build_context(company=company, branch=branch, user=user, source="shared_branch"), ""


@frappe.whitelist()
def get_allowed_operating_contexts(company: str = "") -> dict[str, Any]:
	"""Return permission-aware Companies and Branches for the switcher."""
	user = frappe.session.user
	requested_company = _clean(company)
	companies = _allowed_companies(user=user)
	if requested_company and requested_company not in companies:
		frappe.throw(
			_("You do not have access to Company {0}.").format(requested_company), frappe.PermissionError
		)

	current = get_operating_context()
	selected_company = (
		requested_company
		or _clean(current.get("company"))
		or _clean(frappe.defaults.get_user_default("Company"))
	)
	if selected_company not in companies:
		selected_company = companies[0] if len(companies) == 1 else ""

	branches = _allowed_branches(company=selected_company, user=user) if selected_company else []
	can_view_all_branches = (
		can_use_company_wide_branch_view(company=selected_company, user=user) if selected_company else False
	)
	readiness = (
		_get_scope_readiness(company=selected_company, user=user)
		if selected_company
		else get_retailedge_user_readiness(user=user)
	)
	return {
		"companies": companies,
		"branches": branches,
		"selected_company": selected_company,
		"current": current,
		"pos_required": user_has_pos_profile_assignment(user=user),
		"can_switch_company": len(companies) > 1,
		"can_view_all_branches": can_view_all_branches,
		"can_switch_branch": len(branches) + (1 if can_view_all_branches else 0) > 1,
		"switch_blockers": _get_switch_blockers(user=user),
		"readiness": readiness,
	}


@frappe.whitelist()
def preview_operating_context(company: str, branch: str) -> dict[str, Any]:
	"""Preview Branch Setup defaults/POS readiness without mutating session state."""
	user = frappe.session.user
	company = _clean(company)
	branch = _clean(branch)
	validate_operating_branch(company=company, branch=branch, user=user, throw=True)
	return _build_context(company=company, branch=branch, user=user, source="preview")


def _shared_branch_selection(product, **kwargs):
	providers = frappe.get_hooks("processedge_branch_selection_providers", default=[])
	if not providers:
		return lambda: None
	if len(providers) != 1:
		frappe.throw(_("Shared branch configuration is ambiguous."), frappe.PermissionError)
	return frappe.get_attr(providers[0])(product, **kwargs)


@frappe.whitelist()
def switch_operating_context(company: str, branch: str) -> dict[str, Any]:
	"""Switch the user's operating context after server-side validation."""
	user = frappe.session.user
	company = _clean(company)
	branch = _clean(branch)
	if not company:
		frappe.throw(_("Company is required."))
	if not branch:
		frappe.throw(_("Branch is required."))

	validated = _validate_context(company=company, branch=branch, user=user, throw=True)
	_assert_switch_safe(company=validated["company"], branch=validated["branch"], user=user)
	context = _build_context(
		company=validated["company"],
		branch=validated["branch"],
		user=user,
		source="session",
	)
	shared_record = _shared_branch_selection(
		"retailedge", company=validated["company"], branch=validated["branch"]
	)
	_write_session_context(context)
	_write_cached_context(context, user=user)
	shared_record()
	return context


@frappe.whitelist()
def switch_company_wide_context(company: str) -> dict[str, Any]:
	"""Use an explicit Company-wide read/view context for an unrestricted user."""
	user = frappe.session.user
	company = _clean(company)
	if not company:
		frappe.throw(_("Company is required."))

	validated = _validate_company_wide_context(company=company, user=user, throw=True)
	_assert_switch_safe(company=validated["company"], branch="", user=user)
	context = _build_context(
		company=validated["company"],
		branch="",
		user=user,
		source="session",
		company_wide=True,
	)
	shared_record = _shared_branch_selection("retailedge", clear=True)
	_write_session_context(context)
	_write_cached_context(context, user=user)
	shared_record()
	return context


@frappe.whitelist()
def clear_operating_context() -> dict[str, Any]:
	"""Clear only the session override and safely restore the normal fallback context."""
	user = frappe.session.user
	fallback = _resolve_fallback_context(company="", user=user)
	_assert_switch_safe(
		company=_clean(fallback.get("company")),
		branch=_clean(fallback.get("branch")),
		user=user,
	)
	shared_record = _shared_branch_selection("retailedge", clear=True)
	_clear_session_context()
	_clear_cached_context(user=user)
	shared_record()
	return fallback


def get_effective_operating_context(company: str = "", branch: str = "") -> dict[str, Any]:
	"""Internal helper for new-document/default flows.

	Explicit arguments win. Session context is used only when the caller has not
	already supplied Company/Branch truth.
	"""
	explicit_company = _clean(company)
	explicit_branch = _clean(branch)
	if explicit_company and explicit_branch:
		validated = _validate_context(
			company=explicit_company,
			branch=explicit_branch,
			user=frappe.session.user,
			throw=True,
		)
		return _build_context(
			company=validated["company"],
			branch=validated["branch"],
			user=frappe.session.user,
			source="explicit",
		)

	current = get_operating_context(company=explicit_company)
	if explicit_branch:
		validated = _validate_context(
			company=explicit_company or current.get("company") or "",
			branch=explicit_branch,
			user=frappe.session.user,
			throw=True,
		)
		return _build_context(
			company=validated["company"],
			branch=validated["branch"],
			user=frappe.session.user,
			source="explicit_branch",
		)
	return current


def get_allowed_operating_branches(company: str, user: str | None = None) -> list[str]:
	"""Shared Company→Branch option resolver for Operating Context and smart forms."""
	return _allowed_branches(company=_clean(company), user=user or frappe.session.user)


def can_use_company_wide_branch_view(company: str, user: str | None = None) -> bool:
	"""Return whether the user may deliberately broaden the current Company to all Branches."""
	company = _clean(company)
	user = user or frappe.session.user
	if not company:
		return False
	try:
		_assert_company_access(company, user=user)
		scope = get_operational_branch_scope(company=company, user=user)
		branches = _allowed_branches(company=company, user=user)
		return bool(not scope.get("restricted") and branches)
	except Exception:
		return False


def _get_scope_readiness(*, company: str, user: str) -> dict[str, Any]:
	"""Keep global-manager landing readiness separate from global operational scope."""
	readiness_company = "" if user_has_global_branch_access(user=user) else _clean(company)
	return get_retailedge_user_readiness(user=user, company=readiness_company)


def get_operational_branch_scope(company: str, user: str | None = None) -> dict[str, Any]:
	"""Return explicit unrestricted/restricted Branch scope for operational writes.

	Branch Assignment history is authoritative when it exists. RetailEdge-role users
	must additionally pass the explicit user-readiness contract before legacy empty
	restrictions can ever be interpreted as unrestricted. Global RetailEdge managers
	still retain their legitimate global Branch scope after readiness is established.
	"""
	company = _clean(company)
	user = user or frappe.session.user
	if not company:
		return {
			"company": "",
			"restricted": False,
			"allowed_branches": [],
			"source": "no_company",
		}
	has_global_access = user_has_global_branch_access(user=user)
	readiness = _get_scope_readiness(company=company, user=user)
	if readiness.get("applicable") and not readiness.get("ready"):
		return {
			"company": company,
			"restricted": True,
			"allowed_branches": [],
			"source": "user_readiness",
			"readiness_message": readiness.get("message") or SETUP_INCOMPLETE_MESSAGE,
		}
	if has_global_access:
		return {
			"company": company,
			"restricted": False,
			"allowed_branches": [],
			"source": "global",
		}

	if has_branch_assignments(user=user):
		allowed = list(dict.fromkeys(get_allowed_operating_branches(company=company, user=user)))
		return {
			"company": company,
			"restricted": True,
			"allowed_branches": allowed,
			"source": "branch_assignment",
		}

	legacy = list(get_user_allowed_branches(user=user, company=company).get("branches") or [])
	profile_rows = get_user_branch_profiles(user=user, company=company)
	profile_branches = [
		_clean(row.get("branch")) for row in profile_rows if row.get("enabled") and _clean(row.get("branch"))
	]
	if not legacy and not profile_branches:
		return {
			"company": company,
			"restricted": False,
			"allowed_branches": [],
			"source": "unrestricted_legacy",
		}

	allowed = list(dict.fromkeys(get_allowed_operating_branches(company=company, user=user)))
	return {
		"company": company,
		"restricted": True,
		"allowed_branches": allowed,
		"source": "legacy_branch_restriction",
	}


def resolve_operational_branch(
	company: str,
	branch: str = "",
	user: str | None = None,
) -> dict[str, Any]:
	"""Validate an operational Branch or safely resolve one unambiguous Branch."""
	company = _clean(company)
	branch = _clean(branch)
	user = user or frappe.session.user
	if not company:
		frappe.throw(_("Company is required."))

	scope = get_operational_branch_scope(company, user=user)
	allowed = scope["allowed_branches"]
	if scope.get("source") == "user_readiness":
		frappe.throw(scope.get("readiness_message") or SETUP_INCOMPLETE_MESSAGE, frappe.PermissionError)
	if branch:
		if scope["restricted"] and branch not in allowed:
			frappe.throw(
				_("You do not have active operational access to Branch {0}.").format(branch),
				frappe.PermissionError,
			)
		validate_operating_branch(company=company, branch=branch, user=user, throw=True)
		return {**scope, "branch": branch}

	if not scope["restricted"]:
		return {**scope, "branch": ""}
	if not allowed:
		frappe.throw(
			_("Your Branch operating access is not active for Company {0}.").format(company),
			frappe.PermissionError,
		)
	if len(allowed) > 1:
		frappe.throw(_("Choose a Branch before continuing this operation."))

	resolved_branch = allowed[0]
	validate_operating_branch(
		company=company,
		branch=resolved_branch,
		user=user,
		throw=True,
	)
	return {**scope, "branch": resolved_branch}


def validate_operating_branch(
	company: str,
	branch: str,
	user: str | None = None,
	throw: bool = True,
) -> dict[str, Any]:
	"""Validate Company→Branch setup/access without imposing POS document semantics."""
	company = _clean(company)
	branch = _clean(branch)
	user = user or frappe.session.user
	if not company or not branch:
		result = {"allowed": False, "company": company, "branch": branch, "reason": "missing_context"}
		if throw:
			frappe.throw(_("Company and Branch are required."))
		return result

	readiness = _get_scope_readiness(company=company, user=user)
	if readiness.get("applicable") and not readiness.get("ready"):
		result = {"allowed": False, "company": company, "branch": branch, "reason": "setup_incomplete"}
		if throw:
			frappe.throw(readiness.get("message") or SETUP_INCOMPLETE_MESSAGE, frappe.PermissionError)
		return result

	try:
		_assert_company_access(company, user=user)
		_assert_branch_exists_and_active(branch, user=user, company=company)
		branch_company = _branch_company(branch)
		if branch_company and branch_company != company:
			frappe.throw(_("Branch {0} does not belong to Company {1}.").format(branch, company))

		configured_rows = get_enabled_branch_profiles(company=company)
		configured_branches = {
			_clean(row.get("branch")) for row in configured_rows if _clean(row.get("branch"))
		}
		has_any_setup = bool(frappe.db.exists("RetailEdge Branch Profile", {"company": company}))
		if has_any_setup and branch not in configured_branches:
			frappe.throw(
				_("Branch {0} is not enabled in Branch Setup for Company {1}.").format(branch, company)
			)

		mapped_companies = get_enabled_branch_profile_companies(branch=branch)
		if mapped_companies and company not in mapped_companies:
			frappe.throw(_("Branch {0} does not belong to Company {1}.").format(branch, company))
		if len(mapped_companies) > 1:
			frappe.throw(
				_(
					"Branch {0} is configured for multiple Companies. Correct Branch Setup before using it."
				).format(branch)
			)

		if not user_has_global_branch_access(user=user) and has_branch_assignments(user=user):
			assigned = set(get_assignment_branches(user=user, company=company))
			if branch not in assigned:
				frappe.throw(
					_("You do not have an active Branch Assignment for Branch {0}.").format(branch),
					frappe.PermissionError,
				)
		else:
			validate_user_branch_access(branch, user=user, company=company, throw=True)

		if branch not in _allowed_branches(company=company, user=user):
			frappe.throw(_("You do not have access to Branch {0}.").format(branch), frappe.PermissionError)
		return {"allowed": True, "company": company, "branch": branch, "reason": "validated"}
	except Exception:
		if throw:
			raise
		return {"allowed": False, "company": company, "branch": branch, "reason": "validation_failed"}


def _validate_company_wide_context(*, company: str, user: str, throw: bool) -> dict[str, Any]:
	"""Validate an explicit all-Branches view without turning blank Branch into write authority."""
	company = _clean(company)
	previous_messages = list(getattr(frappe.local, "message_log", []) or []) if not throw else None
	try:
		if not company:
			frappe.throw(_("Company is required."))
		_assert_company_access(company, user=user)
		scope = get_operational_branch_scope(company=company, user=user)
		branches = _allowed_branches(company=company, user=user)
		if scope.get("restricted") or not branches:
			frappe.throw(
				_("You do not have company-wide Branch access for Company {0}.").format(company),
				frappe.PermissionError,
			)
		return {
			"allowed": True,
			"company": company,
			"branch": "",
			"company_wide": True,
			"reason": "company_wide_validated",
		}
	except Exception:
		if throw:
			raise
		return {
			"allowed": False,
			"company": company,
			"branch": "",
			"company_wide": True,
			"reason": "validation_failed",
		}
	finally:
		if previous_messages is not None:
			frappe.local.message_log = previous_messages


def _resolve_fallback_context(*, company: str, user: str) -> dict[str, Any]:
	requested_company = _clean(company)
	fallback_company = requested_company or _clean(frappe.defaults.get_user_default("Company"))
	has_assignments = has_branch_assignments(user=user)
	global_access = user_has_global_branch_access(user=user)

	# For restricted users, Branch Assignment history is authoritative. A passive
	# user default may point at a Company from an old assignment and must not strand
	# the user there. Explicit Company arguments are different: they remain
	# authoritative requests and still fail closed if the user lacks current access.
	if has_assignments and not global_access and not requested_company:
		active_companies = {
			_clean(row.get("company"))
			for row in get_active_branch_assignments(user=user)
			if _clean(row.get("company"))
		}
		if fallback_company not in active_companies:
			fallback_company = ""

	assignment_anchor = (
		_resolve_assignment_fallback(user=user, company=fallback_company) if has_assignments else {}
	)

	# Branch Assignment can provide a deterministic initial operating anchor even
	# for RetailEdge global-access roles. It selects the starting Company/Branch;
	# it does not narrow their effective operational Branch scope.
	if not fallback_company:
		fallback_company = _clean(assignment_anchor.get("company"))
	if fallback_company:
		_assert_company_access(fallback_company, user=user)

	if _clean(assignment_anchor.get("branch")):
		resolved = assignment_anchor
	elif not global_access and has_assignments:
		# Assignment history remains authoritative for restricted users, including
		# the explicit restricted-zero case when no assignment is currently active.
		resolved = assignment_anchor
	else:
		resolved = resolve_branch_from_user(user=user, company=fallback_company or None)

	fallback_branch = _clean(resolved.get("branch"))
	fallback_company = _clean(resolved.get("company")) or fallback_company
	if fallback_branch and fallback_company:
		validated = _validate_context(
			company=fallback_company,
			branch=fallback_branch,
			user=user,
			throw=False,
		)
		if validated.get("allowed"):
			return _build_context(
				company=fallback_company,
				branch=fallback_branch,
				user=user,
				source=resolved.get("source") or "fallback",
			)

	return _build_context(
		company=fallback_company,
		branch="",
		user=user,
		source="branch_assignment"
		if has_assignments
		else ("company_default" if fallback_company else "empty"),
	)


def _resolve_assignment_fallback(*, user: str, company: str) -> dict[str, str]:
	rows = get_active_branch_assignments(user=user, company=company or None)
	if not rows:
		return {"branch": "", "company": company or "", "source": "Branch Assignment"}
	primary = [row for row in rows if row.get("is_primary")]
	candidate = primary[0] if len(primary) == 1 else (rows[0] if len(rows) == 1 else None)
	if not candidate:
		return {"branch": "", "company": company or "", "source": "Branch Assignment"}
	return {
		"branch": _clean(candidate.get("branch")),
		"company": _clean(candidate.get("company")) or company or "",
		"source": "Branch Assignment",
	}


def _build_context(
	*,
	company: str,
	branch: str,
	user: str,
	source: str,
	company_wide: bool = False,
) -> dict[str, Any]:
	defaults = (
		get_branch_profile_defaults(company=company or None, branch=branch or None, user=user)
		if company and branch
		else {}
	)
	pos_state = resolve_branch_pos_requirement(company=company, branch=branch, user=user)
	return {
		"company": company or "",
		"branch": branch or "",
		"company_wide": bool(company_wide),
		"source": source,
		"defaults": defaults,
		"default_pos_profile": defaults.get("default_pos_profile") or "",
		"pos_required": bool(pos_state.get("pos_required")),
		"pos_profile": pos_state.get("pos_profile") or "",
		"pos_ready": bool(pos_state.get("pos_ready")),
		"pos_message": pos_state.get("pos_message") or "",
		"default_stock_location": defaults.get("default_warehouse") or "",
		"default_source_stock_location": defaults.get("default_source_warehouse") or "",
		"default_destination_stock_location": defaults.get("default_target_warehouse") or "",
	}


def _validate_context(*, company: str, branch: str, user: str, throw: bool) -> dict[str, Any]:
	# Fallback/cache validation is intentionally non-interactive. Frappe throw()
	# records server messages before raising, so caught probe failures must restore
	# the caller's message log or Desk will render a permission modal from a probe.
	previous_messages = list(getattr(frappe.local, "message_log", []) or []) if not throw else None
	try:
		validated = validate_operating_branch(company=company, branch=branch, user=user, throw=throw)
		if not validated.get("allowed"):
			return validated

		# Operating Company/Branch selection is a general business context, not a POS
		# entitlement gate. POS readiness is still exposed by _build_context() for
		# guidance, but it is enforced only when POS is actually launched.
		return validated
	finally:
		if previous_messages is not None:
			frappe.local.message_log = previous_messages


def _get_switch_blockers(*, user: str) -> list[dict[str, str]]:
	"""Return server-detectable blockers without changing state."""
	blockers: list[dict[str, str]] = []
	try:
		from retailedge.cashier_context import find_open_pos_opening_shift

		opening_shift = find_open_pos_opening_shift(user=user)
	except Exception:
		opening_shift = None
	if opening_shift:
		shift_company = _clean(getattr(opening_shift, "company", None))
		resolved = resolve_branch_from_opening_shift(opening_shift, company=shift_company or None)
		blockers.append(
			{
				"code": "open_pos_shift",
				"message": _("Close the active POS shift before switching to another operating context."),
				"company": shift_company,
				"branch": _clean(resolved.get("branch")),
				"reference": _clean(getattr(opening_shift, "name", None)),
			}
		)

	opening_entry = _find_open_erpnext_pos_opening(user=user)
	if opening_entry:
		entry_company = _clean(opening_entry.get("company"))
		profile = _clean(opening_entry.get("pos_profile"))
		resolved = resolve_branch_from_pos_profile(profile, company=entry_company or None) if profile else {}
		blockers.append(
			{
				"code": "open_erpnext_pos",
				"message": _(
					"Close the active POS Opening Entry before switching to another operating context."
				),
				"company": entry_company,
				"branch": _clean(resolved.get("branch")),
				"reference": _clean(opening_entry.get("name")),
			}
		)
	return blockers


def _find_open_erpnext_pos_opening(*, user: str) -> dict[str, Any] | None:
	"""Probe native ERPNext POS state without leaking permission messages."""
	previous_messages = list(getattr(frappe.local, "message_log", []) or [])
	try:
		if not frappe.db.exists("DocType", "POS Opening Entry"):
			return None
		try:
			if not frappe.has_permission("POS Opening Entry", "read", user=user):
				return None
		except Exception:
			return None
		try:
			meta = frappe.get_meta("POS Opening Entry")
		except Exception:
			return None
		filters: dict[str, Any] = {"docstatus": ["in", [0, 1]]}
		if meta.has_field("user"):
			filters["user"] = user
		elif meta.has_field("owner"):
			filters["owner"] = user
		if meta.has_field("status"):
			filters["status"] = ["in", ["Open", "Opened"]]
		fields = ["name"]
		for fieldname in ("company", "pos_profile", "status"):
			if meta.has_field(fieldname):
				fields.append(fieldname)
		try:
			rows = frappe.get_list(
				"POS Opening Entry",
				filters=filters,
				fields=fields,
				order_by="creation desc",
				limit_page_length=1,
			)
		except Exception:
			return None
		return dict(rows[0]) if rows else None
	finally:
		frappe.local.message_log = previous_messages


def _context_switch_blocker(*, company: str, branch: str, user: str) -> str:
	for blocker in _get_switch_blockers(user=user):
		blocker_company = _clean(blocker.get("company"))
		blocker_branch = _clean(blocker.get("branch"))
		if blocker_company and blocker_company != company:
			return blocker["message"]
		if not blocker_branch or blocker_branch != branch:
			return blocker["message"]
	return ""


def _assert_switch_safe(*, company: str, branch: str, user: str) -> None:
	blocker = _context_switch_blocker(company=company, branch=branch, user=user)
	if blocker:
		frappe.throw(blocker)


def _allowed_companies(*, user: str) -> list[str]:
	global_access = user_has_global_branch_access(user=user)
	assignment_authoritative = has_branch_assignments(user=user) and not global_access
	try:
		# RetailEdge global-access roles are the product-level authority for the
		# operating switcher. Their Company options must not disappear merely
		# because the generic Company DocType has no explicit read grant.
		reader = frappe.get_all if global_access else frappe.get_list
		rows = reader(
			"Company",
			fields=["name"],
			order_by="name asc",
			limit_page_length=100,
		)
	except Exception:
		rows = []
	companies = [_clean(row.get("name")) for row in rows if _clean(row.get("name"))]
	if global_access or not assignment_authoritative:
		return companies

	active_companies = {
		_clean(row.get("company"))
		for row in get_active_branch_assignments(user=user)
		if _clean(row.get("company"))
	}
	# Branch Assignment is the RetailEdge operational authority once history exists.
	# Generic Company DocType permission must not erase an otherwise valid active
	# assignment, but it also must not widen the user beyond assigned Companies.
	for company in sorted(active_companies):
		if company not in companies and frappe.db.exists("Company", company):
			companies.append(company)
	return [company for company in companies if company in active_companies]


def _allowed_branches(*, company: str, user: str) -> list[str]:
	company = _clean(company)
	if not company:
		return []

	readiness = _get_scope_readiness(company=company, user=user)
	if readiness.get("applicable") and not readiness.get("ready"):
		return []

	filters: dict[str, Any] = {}
	if _doctype_has_field("Branch", "company"):
		filters["company"] = company
	if _doctype_has_field("Branch", "disabled"):
		filters["disabled"] = 0
	global_access = user_has_global_branch_access(user=user)
	assignment_authoritative = has_branch_assignments(user=user) and not global_access
	try:
		# Global RetailEdge roles and assignment-authoritative restricted users
		# already passed the product access model. Enumerate the candidate Branch
		# set here, then apply Branch Setup / assignment constraints below.
		reader = frappe.get_all if (global_access or assignment_authoritative) else frappe.get_list
		rows = reader(
			"Branch",
			filters=filters,
			fields=["name"],
			order_by="name asc",
			limit_page_length=200,
		)
	except Exception:
		rows = []
	permission_visible = [_clean(row.get("name")) for row in rows if _clean(row.get("name"))]

	# Branch Setup is the RetailEdge Company→Branch binding whenever the Company
	# has any setup history. Disabled-only mappings deliberately produce no
	# operational Branches rather than falling back to unrelated global Branches.
	configured_rows = get_enabled_branch_profiles(company=company)
	configured_branches = {_clean(row.get("branch")) for row in configured_rows if _clean(row.get("branch"))}
	has_any_setup = bool(frappe.db.exists("RetailEdge Branch Profile", {"company": company}))
	if configured_branches:
		permission_visible = [branch for branch in permission_visible if branch in configured_branches]
	elif has_any_setup:
		permission_visible = []

	if global_access:
		return _filter_company_branch_mappings(company, permission_visible)

	# Once a user has Branch Assignment history, effective assignments are the
	# RetailEdge operational authority. Legacy User Permission / Branch Profile
	# child rows remain fallback only for users not yet migrated to assignments.
	if has_branch_assignments(user=user):
		assigned = set(get_assignment_branches(user=user, company=company))
		return _filter_company_branch_mappings(
			company, [branch for branch in permission_visible if branch in assigned]
		)

	restricted = set(get_user_allowed_branches(user=user, company=company).get("branches") or [])
	if restricted:
		permission_visible = [branch for branch in permission_visible if branch in restricted]

	profile_rows = get_user_branch_profiles(user=user, company=company)
	profile_branches = {
		_clean(row.get("branch")) for row in profile_rows if row.get("enabled") and _clean(row.get("branch"))
	}
	if profile_branches:
		permission_visible = [branch for branch in permission_visible if branch in profile_branches]
	return _filter_company_branch_mappings(company, permission_visible)


def _filter_company_branch_mappings(company: str, permission_visible: list[str]) -> list[str]:
	# Keep option discovery consistent with validate_operating_branch.
	# A globally visible Branch can still belong to another Company.
	if permission_visible:
		mappings = frappe.get_all(
			"RetailEdge Branch Profile",
			filters={"branch": ["in", permission_visible], "enabled": 1},
			fields=["branch", "company"],
			limit_page_length=0,
		)
		companies_by_branch = {}
		for row in mappings:
			mapped_branch = _clean(row.get("branch"))
			mapped_company = _clean(row.get("company"))
			if mapped_branch and mapped_company:
				companies_by_branch.setdefault(mapped_branch, set()).add(mapped_company)
		permission_visible = [
			branch
			for branch in permission_visible
			if not companies_by_branch.get(branch) or companies_by_branch[branch] == {company}
		]

	return permission_visible


def _assert_company_access(company: str, user: str | None = None) -> None:
	if not frappe.db.exists("Company", company):
		frappe.throw(_("Company {0} does not exist.").format(company))
	user = user or frappe.session.user
	if frappe.has_permission("Company", "read", doc=company) or user_has_global_branch_access(user=user):
		return
	if has_branch_assignments(user=user):
		active_companies = {
			_clean(row.get("company"))
			for row in get_active_branch_assignments(user=user)
			if _clean(row.get("company"))
		}
		if company in active_companies:
			return
	frappe.throw(_("You do not have access to Company {0}.").format(company), frappe.PermissionError)


def _assert_branch_exists_and_active(
	branch: str,
	user: str | None = None,
	company: str | None = None,
) -> None:
	if not frappe.db.exists("Branch", branch):
		frappe.throw(_("Branch {0} does not exist.").format(branch))
	if _doctype_has_field("Branch", "disabled") and frappe.db.get_value("Branch", branch, "disabled"):
		frappe.throw(_("Branch {0} is disabled.").format(branch))

	user = user or frappe.session.user
	if frappe.has_permission("Branch", "read", doc=branch) or user_has_global_branch_access(user=user):
		return
	if has_branch_assignments(user=user) and branch in set(
		get_assignment_branches(user=user, company=company or None)
	):
		return
	frappe.throw(_("You do not have access to Branch {0}.").format(branch), frappe.PermissionError)


def _branch_company(branch: str) -> str:
	if not _doctype_has_field("Branch", "company"):
		return ""
	return _clean(frappe.db.get_value("Branch", branch, "company"))


def _doctype_has_field(doctype: str, fieldname: str) -> bool:
	try:
		return bool(frappe.get_meta(doctype).has_field(fieldname))
	except Exception:
		return False


def _read_session_context() -> dict[str, Any]:
	"""Read the active Company/Branch from Frappe's authenticated session payload.

	This is the authoritative persistence layer for the user's current Desk session.
	The legacy Redis key remains as a compatibility mirror only.
	"""
	try:
		data = getattr(frappe.session, "data", None)
		value = data.get(OPERATING_CONTEXT_SESSION_KEY) if data else None
		return value if isinstance(value, dict) else {}
	except Exception:
		return {}


def _write_session_context(context: dict[str, Any]) -> None:
	payload = {
		"company": context.get("company") or "",
		"branch": context.get("branch") or "",
		"company_wide": bool(context.get("company_wide")),
	}
	data = getattr(frappe.session, "data", None)
	if data is None:
		return
	data[OPERATING_CONTEXT_SESSION_KEY] = payload

	# Frappe otherwise persists sessiondata on a time threshold. A branch switch
	# must survive the very next route/API request, so flush this session change now.
	session_obj = getattr(frappe.local, "session_obj", None)
	if session_obj and hasattr(session_obj, "update"):
		session_obj.update(force=True)


def _clear_session_context() -> None:
	try:
		data = getattr(frappe.session, "data", None)
		if data is None:
			return
		data.pop(OPERATING_CONTEXT_SESSION_KEY, None)
		session_obj = getattr(frappe.local, "session_obj", None)
		if session_obj and hasattr(session_obj, "update"):
			session_obj.update(force=True)
	except Exception:
		return


def _cache_key(*, user: str) -> str:
	sid = _clean(getattr(frappe.session, "sid", "")) or "session"
	return f"{OPERATING_CONTEXT_CACHE_PREFIX}:{user}:{sid}"


def _read_cached_context(*, user: str) -> dict[str, Any]:
	try:
		value = frappe.cache.get_value(_cache_key(user=user))
		return value if isinstance(value, dict) else {}
	except Exception:
		return {}


def _write_cached_context(context: dict[str, Any], *, user: str) -> None:
	frappe.cache.set_value(
		_cache_key(user=user),
		{
			"company": context.get("company") or "",
			"branch": context.get("branch") or "",
			"company_wide": bool(context.get("company_wide")),
		},
		expires_in_sec=OPERATING_CONTEXT_TTL_SECONDS,
	)


def _clear_cached_context(*, user: str) -> None:
	try:
		frappe.cache.delete_value(_cache_key(user=user))
	except Exception:
		return


def _clean(value: Any) -> str:
	return str(value or "").strip()
