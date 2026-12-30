"""Native permission supplement for count evidence, not a permission grant."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.permissions import get_user_permissions
from frappe.utils import cint

from retailedge.branch_context import resolve_branch_from_warehouse
from retailedge.branch_profile import get_enabled_branch_profiles
from retailedge.cost_visibility import should_hide_cost_price
from retailedge.operating_context import get_operational_branch_scope
from retailedge.reporting_batches import iter_named_rows
from retailedge.stock_count_versions import has_safe_count_history, safe_count_history_condition
from retailedge.retailedge.report.retailedge_stock_movement_history.retailedge_stock_movement_history import (
	get_branch_warehouses,
)

COUNT = "RetailEdge Stock Count"
COUNT_ITEM = "RetailEdge Stock Count Item"
COUNT_VALUATION = "RetailEdge Stock Count Valuation"
ITEM_BASIS = "Item"
BATCH_BASIS = "Batch"
SERIAL_BASIS = "Serial"
ACCESS_ROLES = frozenset({"Stock User", "Stock Manager", "System Manager", "RetailEdgeAuditor"})
# Parent list permissions do not enforce every child Link restriction. Until
# item-restricted list/detail parity is qualified, deny those personas.
_CHILD_RESTRICTIONS = frozenset({"Item", "Item Group", "Brand", "UOM", "User"})


def count_basis(doc):
	# Records created before the basis field existed are ordinary item counts.
	return doc.get("count_basis") or ITEM_BASIS


def is_item_count(doc):
	return count_basis(doc) == ITEM_BASIS


def can_access(user: str) -> bool:
	if user == "Administrator":
		return True
	if not user or user == "Guest" or not ACCESS_ROLES.intersection(frappe.get_roles(user)):
		return False
	if not frappe.has_permission("Stock Ledger Entry", "read", user=user, ignore_share_permissions=True):
		return False
	fields = set(get_permitted_fields("Stock Ledger Entry", user=user, permission_type="read"))
	if "qty_after_transaction" not in fields:
		return False
	if not frappe.has_permission("Item", "read", user=user, ignore_share_permissions=True):
		return False
	restrictions = get_user_permissions(user)
	return not any(restrictions.get(key) for key in _CHILD_RESTRICTIONS)


def can_view_valuation(user: str) -> bool:
	return (
		can_access(user)
		and not should_hide_cost_price(user=user)
		and "valuation_rate" in get_permitted_fields("Stock Ledger Entry", user=user, permission_type="read")
	)


def _readable_names(doctype: str, user: str, filters: dict | None = None) -> list[str]:
	if not frappe.has_permission(doctype, "read", user=user, ignore_share_permissions=True):
		return []
	return [
		row["name"]
		for row in iter_named_rows(
			lambda **kwargs: frappe.get_list(doctype, user=user, **kwargs),
			filters=filters or {},
			fields=["name"],
		)
		if frappe.has_permission(doctype, "read", doc=row["name"], user=user, ignore_share_permissions=True)
	]


def _scope_locations(company: str, user: str) -> dict[str, set[str]]:
	if not company or not frappe.has_permission("Company", "read", doc=company, user=user,
		ignore_share_permissions=True):
		return {}
	scope = get_operational_branch_scope(company, user=user)
	if scope.get("restricted"):
		branches = scope.get("allowed_branches") or []
	else:
		branches = _readable_names("Branch", user)
	warehouses = set(_readable_names("Warehouse", user, {"company": company, "is_group": 0}))
	# Do not associate every permitted warehouse with every permitted branch.
	# Resolve all configured branches, including ones outside the user's scope,
	# so ambiguous fallback mappings cannot become unique through filtering.
	configured = {row["branch"] for row in get_enabled_branch_profiles(company=company) if row.get("branch")}
	candidates = configured | set(branches)
	mapped = {branch: warehouses & get_branch_warehouses(company, branch) for branch in candidates if branch}
	result = {}
	for warehouse in sorted(warehouses):
		resolved = resolve_branch_from_warehouse(warehouse, company=company)
		explicit = (resolved or {}).get("branch")
		matches = {branch for branch, locations in mapped.items() if warehouse in locations}
		if explicit:
			matches &= {explicit}
		if len(matches) != 1:
			continue
		branch = next(iter(matches))
		if branch in branches:
			result.setdefault(branch, set()).add(warehouse)
	# Historical evidence is not rewritten. Until a separate historical
	# authorization policy is qualified, ordinary reads fail closed when
	# the recorded pair is no longer a valid current mapping.
	return result


def has_permission(doc, ptype=None, user=None, debug=False):
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	if count_basis(doc) == BATCH_BASIS:
		from retailedge.stock_count_batch_access import (
			can_read_batch_counts, capture_context_matches, readable_batch_names, review_context_matches,
		)

		if ptype in ("create", "write", "submit"):
			if not review_context_matches(doc, user, ptype):
				if not capture_context_matches(doc, user, ptype) or cint(doc.docstatus):
					return False
		elif ptype not in (None, "read", "select") or not can_read_batch_counts(user):
			return False
		if not doc.get("company") or not doc.get("branch") or not doc.get("warehouse"):
			return False
		if doc.warehouse not in _scope_locations(doc.company, user).get(doc.branch, set()):
			return False
		if ptype == "create":
			return True
		if not doc.get("name"):
			return False
		if ptype in ("write", "submit"):
			from retailedge.stock_count_recount import get_recount

			if get_recount(doc.name):
				return False
		table = f"`tab{COUNT}`"
		scope = " AND ".join(
			f"{table}.`{field}` = {frappe.db.escape(str(doc.get(field)))}"
			for field in ("name", "company", "branch", "warehouse")
		)
		return bool(readable_batch_names(user, scope))
	if count_basis(doc) == SERIAL_BASIS:
		from retailedge.stock_count_serial_access import (
			can_read_serial_counts, capture_context_matches, readable_serial_names, review_context_matches,
		)

		if ptype in ("create", "write", "submit"):
			if not review_context_matches(doc, user, ptype):
				if not capture_context_matches(doc, user, ptype) or cint(doc.docstatus):
					return False
		elif ptype not in (None, "read", "select") or not can_read_serial_counts(user):
			return False
		if not doc.get("company") or not doc.get("branch") or not doc.get("warehouse"):
			return False
		if doc.warehouse not in _scope_locations(doc.company, user).get(doc.branch, set()):
			return False
		if ptype == "create":
			return True
		if not doc.get("name"):
			return False
		if ptype in ("write", "submit"):
			from retailedge.stock_count_recount import get_recount

			if get_recount(doc.name):
				return False
		table = f"`tab{COUNT}`"
		scope = " AND ".join(
			f"{table}.`{field}` = {frappe.db.escape(str(doc.get(field)))}"
			for field in ("name", "company", "branch", "warehouse")
		)
		return bool(readable_serial_names(user, scope))
	if not is_item_count(doc):
		return False
	if ptype == "submit" and not can_view_valuation(user):
		return False
	if not can_access(user) or ptype in {"share", "delete", "cancel", "amend", "export", "print", "email"}:
		return False
	# Older development-only records may have monetary Version history.
	if ptype != "create" and not can_view_valuation(user) and not cint(doc.get("quantity_only")):
		return False
	if not doc.get("company") or not doc.get("branch") or not doc.get("warehouse"):
		return False
	if doc.warehouse not in _scope_locations(doc.company, user).get(doc.branch, set()):
		return False
	if ptype != "create" and not has_safe_count_history(doc.get("name")):
		return False
	if ptype in {"write", "submit"}:
		from retailedge.stock_count_recount import get_recount

		if get_recount(doc.get("name")):
			return False
		# During native submit the incoming document has docstatus 1, while
		# the persisted count is still a draft.
		status = frappe.db.get_value(COUNT, doc.name, "docstatus") if doc.get("name") else None
		if cint(status if status is not None else doc.get("docstatus")):
			return False
	return True


def get_permission_query_conditions(user=None, doctype=None):
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	if not can_access(user):
		return "1=0"
	table = f"`tab{COUNT}`"
	clauses = []
	for company in _readable_names("Company", user):
		for branch, warehouses in _scope_locations(company, user).items():
			names = ", ".join(frappe.db.escape(name) for name in sorted(warehouses))
			clauses.append(
				f"({table}.`company` = {frappe.db.escape(company)} AND "
				f"{table}.`branch` = {frappe.db.escape(branch)} AND {table}.`warehouse` IN ({names}))"
			)
	if not clauses:
		return "1=0"
	scope = "(" + " OR ".join(clauses) + ")"
	ordinary = f"({table}.`count_basis` IS NULL OR {table}.`count_basis` IN ('', 'Item'))"
	ordinary += f" AND {safe_count_history_condition()}"
	if not can_view_valuation(user):
		ordinary += f" AND {table}.`quantity_only` = 1"
	from retailedge.stock_count_batch_access import can_read_batch_counts, readable_batch_names

	if can_read_batch_counts(user):
		names = readable_batch_names(user, scope)
		if names:
			selected = ", ".join(frappe.db.escape(name) for name in names)
			ordinary = f"({ordinary}) OR ({table}.`count_basis` = 'Batch' AND {table}.`name` IN ({selected}))"
	from retailedge.stock_count_serial_access import can_read_serial_counts, readable_serial_names

	if can_read_serial_counts(user):
		names = readable_serial_names(user, scope)
		if names:
			selected = ", ".join(frappe.db.escape(name) for name in names)
			ordinary = f"({ordinary}) OR ({table}.`count_basis` = 'Serial' AND {table}.`name` IN ({selected}))"
	return f"{scope} AND ({ordinary})"


def get_child_permission_query_conditions(user=None, doctype=None):
	# Direct child list APIs can inherit only parent DocType-level permissions.
	# Ordinary users read child evidence through the governed parent document.
	return "" if (user or frappe.session.user) == "Administrator" else "1=0"


_COUNT_SHARE_TYPES = frozenset({COUNT, COUNT_ITEM, COUNT_VALUATION, "RetailEdge Stock Count Handoff", "RetailEdge Stock Count Recount"})


def _protected_share_kind(doc):
	doctype = doc.get("share_doctype")
	name = doc.get("share_name")
	if doctype in _COUNT_SHARE_TYPES:
		return "count"
	if doctype == "Version" and name:
		from retailedge.stock_count_versions import COUNT_VERSION_TYPES

		if frappe.db.get_value("Version", name, "ref_doctype") in COUNT_VERSION_TYPES:
			return "history"
	if doctype == "File" and name:
		from retailedge.stock_count_attachments import is_count_file

		file = frappe.db.get_value("File", name, ["attached_to_doctype", "file_url"], as_dict=True)
		if file and is_count_file(file):
			return "file"
	return None


def reject_count_share(doc, method=None):
	kind = _protected_share_kind(doc)
	if kind == "history":
		frappe.throw(_("Stock Count history cannot be shared separately from its Stock Count."))
	if kind == "file":
		frappe.throw(_("Count sheets cannot be shared separately from their Stock Count."))
	if kind == "count":
		frappe.throw(_("Stock Count access is governed by role and branch permissions; sharing is not available."))


def check_legacy_count_shares():
	"""Read-only deployment preflight; never delete historical share records."""
	frappe.only_for("System Manager")
	counts = {"count": 0, "history": 0, "file": 0}
	for row in iter_named_rows(
		lambda **kwargs: frappe.get_all("DocShare", **kwargs),
		filters={"share_doctype": ["in", sorted(_COUNT_SHARE_TYPES | {"Version", "File"})]},
		fields=["name", "share_doctype", "share_name"],
	):
		kind = _protected_share_kind(row)
		if kind:
			counts[kind] += 1
	return {"status": "blocked" if any(counts.values()) else "clear", **counts}
