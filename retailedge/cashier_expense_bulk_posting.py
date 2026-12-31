"""Bounded, preview-confirmed bulk cashier expense posting.

Each item is posted by its own authenticated POST request and uses the existing
single-expense Journal Entry engine. No bulk approval, role bypass, aggregation
into one accounting voucher, manual commits, or retry after uncertain outcome.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import date
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, flt
from retailedge.cashier_expense import user_has_any_role
from retailedge.cashier_expense_posting import (
	build_cashier_expense_posting_preview,
	get_cashier_expense_posting_settings,
	get_effective_cashier_expense_posting_settings,
)
from retailedge.cashier_expense_read_scope import apply_cashier_expense_read_scope
from retailedge.operating_context import get_operating_context
from retailedge.reporting_capabilities import require_report_view_access

from retailedge.cashier_expense_accounting import (
	_lock_cashier_expense,
	_posting_permission_block_reason,
	_posting_reference_state,
	get_cashier_expense_posting_permissions,
	get_effective_cashier_expense_posting_roles,
	post_cashier_expense_to_accounts,
)

DOCTYPE = "RetailEdge Cashier Expense"
MAX_ROWS = 250
MAX_DAYS = 366
PREVIEW_TTL = 1800
TOKEN = re.compile(r"[a-f0-9]{64}")


def _deny(message):
	frappe.throw(_(message), frappe.PermissionError)


def can_bulk_post():
	"""Only a UI hint. All entry points repeat the role and native ACL checks."""
	previous_messages = list(getattr(frappe.local, "message_log", []) or [])
	try:
		require_report_view_access("expense-review")
		settings = get_cashier_expense_posting_settings()
		return bool(
			frappe.session.user not in (None, "", "Guest")
			and settings["enabled"]
			and frappe.has_permission(DOCTYPE, "read")
			and frappe.has_permission(DOCTYPE, "write")
			and user_has_any_role(
				roles=get_effective_cashier_expense_posting_roles(settings, automatic=False)
			)
			and all(frappe.has_permission("Journal Entry", ptype) for ptype in ("read", "create", "submit"))
		)
	except Exception:
		# An unavailable optional accounting action must not break the review page.
		frappe.local.message_log = previous_messages
		return False


def _assert_access():
	require_report_view_access("expense-review")
	if not can_bulk_post():
		_deny("You do not have permission to post cashier expenses to accounts.")


def _text(value):
	return str(value or "").strip()


def _date(value):
	if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
		frappe.throw(_("Select a valid posting date range."))
	try:
		return date.fromisoformat(value)
	except ValueError:
		frappe.throw(_("Select a valid posting date range."))


def _scope(company, branch, from_date, to_date):
	company, branch = _text(company), _text(branch)
	if not company:
		frappe.throw(_("Company is required."))
	start, end = _date(from_date), _date(to_date)
	if start > end or (end - start).days + 1 > MAX_DAYS:
		frappe.throw(_("Select a date range of no more than 366 days."))
	query = {
		"company": company,
		"expense_date": ["between", [start.isoformat(), end.isoformat()]],
		"docstatus": 1,
	}
	if branch:
		query["branch"] = branch
	scoped = apply_cashier_expense_read_scope(query)
	if scoped.get("company") != company:
		_deny("The selected Company does not match your active expense scope.")
	allowed = scoped.get("branch")
	if branch:
		if (
			allowed
			and allowed != branch
			and not (
				isinstance(allowed, (list, tuple))
				and len(allowed) == 2
				and allowed[0] == "in"
				and branch in allowed[1]
			)
		):
			_deny("The selected Branch does not match your active expense scope.")
		# The read helper may remove a requested branch in explicit company-wide
		# mode. Narrow back to the explicitly requested branch, never broaden.
		scoped["branch"] = branch
	context = get_operating_context() or {}
	bound_context = {
		"company": _text(context.get("company")),
		"branch": _text(context.get("branch")),
		"company_wide": bool(context.get("company_wide")),
	}
	return dict(scoped), bound_context


def _identity():
	user, sid = _text(frappe.session.user), _text(frappe.session.sid)
	if not user or user == "Guest" or not sid or sid == "Guest":
		_deny("An authenticated browser session is required.")
	return {"user": user, "sid_hash": hashlib.sha256(sid.encode()).hexdigest()}


def _digest(value):
	return hashlib.sha256(
		json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
	).hexdigest()


def _cache_key(token):
	if not isinstance(token, str) or not TOKEN.fullmatch(token):
		_deny("This posting preview is invalid or expired. Preview again.")
	return f"retailedge:cashier-bulk-post:{token}"


def _fingerprint(doc, preview, settings):
	return _digest(
		{
			"name": doc.name,
			"modified": str(doc.modified),
			"company": doc.company,
			"branch": doc.branch,
			"date": str(doc.expense_date),
			"amount": str(Decimal(str(doc.amount))),
			"status": doc.expense_status,
			"ledger_status": doc.ledger_status,
			"reference": _text(doc.posting_reference),
			"mode": settings["posting_mode"],
			"enabled": settings["enabled"],
			"roles": sorted(settings.get("posting_roles") or []),
			"workflow_state": settings.get("posting_workflow_state"),
			"debit": preview.get("debit_account"),
			"credit": preview.get("credit_account"),
			"cost_center": preview.get("cost_center"),
			"lines": preview.get("preview_lines"),
			"remarks": preview.get("remarks"),
		}
	)


def _row(doc):
	if not doc.has_permission("read"):
		_deny("You no longer have permission to view this expense.")
	settings = get_effective_cashier_expense_posting_settings(doc)
	permissions = get_cashier_expense_posting_permissions(doc, settings=settings, automatic=False)
	row = {
		"name": doc.name,
		"company": doc.company,
		"branch": doc.branch,
		"expense_date": str(doc.expense_date),
		"expense_category": doc.expense_category,
		"amount": flt(doc.amount),
		"expense_status": doc.expense_status,
		"ledger_status": doc.ledger_status,
		"posting_mode": settings["posting_mode"],
		"state": "Blocked",
		"reason": "",
	}
	if cint(doc.docstatus) != 1:
		row["reason"] = _("Only submitted expenses may be posted.")
		return row, None
	if not permissions.get("can_post"):
		row["reason"] = _posting_permission_block_reason(permissions)
		return row, None
	ref = _posting_reference_state(doc)
	if ref["exists"] or doc.ledger_status == "Posted":
		if ref["submitted"] and doc.ledger_status == "Posted":
			row["state"] = "Already Posted"
			row["reason"] = _("A submitted Journal Entry is already linked.")
		else:
			row["reason"] = _(
				"Existing posting reference or ledger status requires reconciliation. No new journal will be created."
			)
		return row, None
	if doc.expense_status in {"Cancelled", "Rejected", "Draft"}:
		row["reason"] = _("Rejected, cancelled and draft expenses are excluded from bulk posting.")
		return row, None
	if not settings["enabled"]:
		row["reason"] = _("Accounting posting is disabled.")
		return row, None
	preview = build_cashier_expense_posting_preview(doc)
	if not preview.get("posting_ready"):
		row["reason"] = preview.get("posting_block_reason") or _("Expense is not posting-ready.")
		return row, None
	row.update(
		{
			"state": "Eligible",
			"debit_account": preview.get("debit_account"),
			"credit_account": preview.get("credit_account"),
			"cost_center": preview.get("cost_center"),
		}
	)
	return row, {"modified": str(doc.modified), "fingerprint": _fingerprint(doc, preview, settings)}


@frappe.whitelist(methods=["POST"])
def preview_bulk_cashier_expense_posting(company: str, from_date: str, to_date: str, branch: str = ""):
	_assert_access()
	identity = _identity()
	scope, current_context = _scope(company, branch, from_date, to_date)
	# Only native permission-filtered reads. Bound query, no partial/truncated preview.
	found = frappe.get_list(
		DOCTYPE,
		filters=scope,
		fields=["name"],
		order_by="expense_date asc, name asc",
		limit_page_length=MAX_ROWS + 1,
	)
	if len(found) > MAX_ROWS:
		frappe.throw(_("More than 250 expenses match. Narrow the Branch or date range before bulk posting."))
	rows, eligible = [], {}
	for item in found:
		doc = frappe.get_doc(DOCTYPE, item.name)
		row, anchor = _row(doc)
		rows.append(row)
		if anchor:
			eligible[doc.name] = anchor
	token = secrets.token_hex(32)
	# Only server-derived eligible identities and their exact preimages are stored.
	frappe.cache.set_value(
		_cache_key(token),
		{
			"phase": "preview",
			"identity": identity,
			"requested": [company, branch, from_date, to_date],
			"scope": scope,
			"context": current_context,
			"eligible": eligible,
		},
		expires_in_sec=PREVIEW_TTL,
	)
	return {
		"preview_token": token,
		"expires_in_seconds": PREVIEW_TTL,
		"company": scope["company"],
		"branch_scope": scope.get("branch") or _("All permitted branches"),
		"currency": frappe.db.get_value("Company", scope["company"], "default_currency") or "",
		"from_date": from_date,
		"to_date": to_date,
		"rows": rows,
		"eligible_count": len(eligible),
		"blocked_count": sum(row["state"] == "Blocked" for row in rows),
		"already_posted_count": sum(row["state"] == "Already Posted" for row in rows),
	}


def _load_plan(token, phase):
	cached = frappe.cache.get_value(_cache_key(token))
	if not isinstance(cached, dict) or cached.get("phase") != phase or cached.get("identity") != _identity():
		_deny("This posting preview is invalid or expired. Preview again.")
	scope, current_context = _scope(*cached["requested"])
	if _digest(scope) != _digest(cached["scope"]) or current_context != cached["context"]:
		_deny("Your Company or Branch context changed. Preview again.")
	return cached, scope


@frappe.whitelist(methods=["POST"])
def confirm_bulk_cashier_expense_posting(preview_token: str, selected_names: list | str):
	"""Bind the operator's explicitly confirmed selection to a separate execution token."""
	_assert_access()
	cached, _scope_filters = _load_plan(preview_token, "preview")
	if isinstance(selected_names, str):
		try:
			selected_names = json.loads(selected_names)
		except TypeError, ValueError:
			frappe.throw(_("Select valid expenses to post."))
	if (
		not isinstance(selected_names, list)
		or not 0 < len(selected_names) <= MAX_ROWS
		or any(not isinstance(name, str) or not 0 < len(name) <= 140 for name in selected_names)
		or len(set(selected_names)) != len(selected_names)
	):
		frappe.throw(_("Select unique eligible expenses to post."))
	eligible = cached.get("eligible") or {}
	if any(name not in eligible for name in selected_names):
		_deny("Only expenses eligible in this preview can be confirmed.")
	token = secrets.token_hex(32)
	frappe.cache.set_value(
		_cache_key(token),
		{**cached, "phase": "execution", "eligible": {name: eligible[name] for name in selected_names}},
		expires_in_sec=PREVIEW_TTL,
	)
	return {"execution_token": token, "count": len(selected_names)}


@frappe.whitelist(methods=["POST"])
def post_bulk_cashier_expense_item(execution_token: str, expense_name: str):
	"""One commit/rollback boundary per item; no exceptions swallowed.

	A network interruption is unknown until a fresh preview. Repeated requests
	cannot create a second Journal Entry after the source row is locked.
	"""
	_assert_access()
	cached, scope = _load_plan(execution_token, "execution")
	anchor = (cached.get("eligible") or {}).get(expense_name)
	if not anchor:
		_deny("This expense was not selected in the confirmed posting preview.")

	# Check permission-filtered membership before locking. Recheck current
	# document permissions, data, scope, and posting policy under row lock.
	found = frappe.get_list(
		DOCTYPE, filters={**scope, "name": expense_name}, fields=["name"], limit_page_length=1
	)
	if not found:
		_deny("This expense is no longer in your confirmed scope.")
	_lock_cashier_expense(expense_name)
	# Repeat context checks after waiting for a database lock.
	_load_plan(execution_token, "execution")
	doc = frappe.get_doc(DOCTYPE, expense_name, for_update=True)
	branch = scope.get("branch")
	if isinstance(branch, (tuple, list)) and (len(branch) != 2 or branch[0] != "in"):
		_deny("The confirmed Branch scope is invalid. Preview again.")
	if (
		doc.company != scope["company"]
		or (
			branch
			and (doc.branch not in branch[1] if isinstance(branch, (tuple, list)) else doc.branch != branch)
		)
		or not scope["expense_date"][1][0] <= str(doc.expense_date) <= scope["expense_date"][1][1]
	):
		_deny("This expense is no longer in your confirmed scope.")
	row, current_anchor = _row(doc)
	if row["state"] == "Already Posted":
		return {
			"expense_name": expense_name,
			"posted": True,
			"idempotent": True,
			"posting_reference": doc.posting_reference,
		}
	if not current_anchor or current_anchor != anchor:
		frappe.throw(_("Expense or posting eligibility changed. Refresh the preview before posting."))
	# Existing manual engine locks again and checks the same expected revision,
	# policy, workflow, role, ledger permissions and live accounting readiness.
	return post_cashier_expense_to_accounts(expense_name, expected_modified=anchor["modified"])
