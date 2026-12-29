"""Permission-aware Stock Count workspace; native documents remain authoritative."""

from __future__ import annotations

from decimal import Decimal

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.utils import cint, get_datetime, nowdate

from retailedge.guided_entry_context import (
	get_guided_branch_search_filters,
	get_guided_warehouse_search_filters,
	resolve_guided_company,
)
from retailedge.operating_context import get_operating_context
from retailedge.stock_count_write_guard import safe_count_write
from retailedge.stock_count_access import BATCH_BASIS, COUNT, COUNT_VALUATION, ITEM_BASIS, SERIAL_BASIS, _scope_locations, can_access, can_view_valuation, count_basis, is_item_count
from retailedge.stock_count_batch_access import (
	batch_capture_context, batch_review_context, can_capture_batch_counts, can_edit_batch_count,
	can_review_batch_counts, can_submit_batch_count,
)
from retailedge.stock_count_baseline import _validate_location, read_count_baseline, resolve_count_cutoff
from retailedge.stock_count_serial_access import (
	can_read_serial_counts, can_read_mixed_serials, can_capture_serial_counts,
	can_edit_serial_count, serial_capture_context, can_review_serial_counts,
	can_submit_serial_count, serial_review_context,
)
from retailedge.stock_count_serial_capture import identity
from retailedge.stock_count_serial_reconciliation import (
	can_prepare_serial_handoff, serial_draft_targets, can_create_retained_serial_bundles,
)
from retailedge.stock_count_movement_guard import assert_unchanged, read_ledger_guard
from retailedge.stock_count_reconciliation import HANDOFF, NATIVE, posting_enabled
from retailedge.stock_count_batch_reconciliation import can_prepare_batch_handoff
from retailedge.stock_count_batch_posting import batch_posting_enabled
from retailedge.stock_count_serial_posting import serial_posting_enabled
from retailedge.stock_count_valuation import calculate_valuation, get_approved_valuation
from retailedge.stock_count_recount import (
	RECOUNT, abandon_count, batch_closure_available, serial_closure_available, can_close_count, can_start_recount, create_recount, get_recount, is_replacement,
)

REGISTER_FIELDS = (
	"name", "company", "branch", "warehouse", "as_at_date", "count_status",
	"items_counted", "variance_items", "docstatus", "modified",
)
HEADER_INPUTS = ("company", "branch", "warehouse", "as_at_date", "notes")
ROW_INPUTS = ("item_code", "counted", "physical_qty", "reason")
ROW_OUTPUTS = ROW_INPUTS + ("item_name", "stock_uom", "system_qty", "variance_qty", "counted_by", "counted_on")
BASE_STATUSES = (
	"Counting", "Ready for Review", "Balanced", "Awaiting Reconciliation",
	"Movement Review Required", "Valuation Review Required",
)
NATIVE_STATUSES = {0: "Reconciliation Draft", 1: "Reconciled", 2: "Reconciliation Cancelled"}
UNAVAILABLE_STATUS = "Reconciliation Reference Unavailable"
STATUSES = BASE_STATUSES + tuple(NATIVE_STATUSES.values()) + (UNAVAILABLE_STATUS, "Recounted", "Abandoned")
BATCH_STATUSES = STATUSES
SERIAL_STATUSES = STATUSES


def _require_access():
	if not can_access(frappe.session.user) or not frappe.has_permission(COUNT, "read", ignore_share_permissions=True):
		frappe.throw(_("You do not have access to Stock Count."), frappe.PermissionError)


def _permission(ptype, doc=None):
	return bool(frappe.has_permission(COUNT, ptype, doc=doc, ignore_share_permissions=True))


def _batch_capture_available():
	return can_capture_batch_counts(frappe.session.user)


def _batch_workspace_available():
	from retailedge.stock_count_batch_access import can_read_batch_counts

	return can_read_batch_counts(frappe.session.user)


def _require_batch_write():
	if not _batch_capture_available():
		frappe.throw(_("You cannot change this batch count."), frappe.PermissionError)


def _require_basis(basis):
	if basis == ITEM_BASIS:
		return
	if basis == SERIAL_BASIS:
		if not can_read_serial_counts(frappe.session.user):
			frappe.throw(_("You do not have access to Serial Count."), frappe.PermissionError)
		return
	if basis != BATCH_BASIS:
		frappe.throw(_("Choose a valid Stock Count basis."))
	if not _batch_workspace_available():
		frappe.throw(_("You do not have access to batch Stock Count."), frappe.PermissionError)


def _load(name, *, lock=False, basis=ITEM_BASIS):
	_require_access()
	_require_basis(basis)
	if not isinstance(name, str) or not name.strip():
		frappe.throw(_("Select a Stock Count."))
	doc = frappe.get_doc(COUNT, name)
	if not _permission("read", doc):
		frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	if lock:
		doc = frappe.get_doc(COUNT, name, for_update=True)
		if not _permission("read", doc):
			frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	if count_basis(doc) != basis:
		frappe.throw(_("This Stock Count is not available in the selected register."), frappe.PermissionError)
	return doc


def _object(values):
	if isinstance(values, str):
		values = frappe.parse_json(values)
	if not isinstance(values, dict):
		frappe.throw(_("Enter valid Stock Count details."))
	return values


def _assert_revision(doc, modified):
	if not modified or str(doc.modified) != str(modified):
		frappe.throw(_("This count has changed. Open it again before saving."), frappe.TimestampMismatchError)


def _can_approve(doc):
	return (
		not cint(doc.docstatus) and doc.count_status == "Ready for Review"
		and can_view_valuation(frappe.session.user)
		and (can_submit_serial_count(doc) if count_basis(doc) == SERIAL_BASIS else
			can_submit_batch_count(doc) if count_basis(doc) == BATCH_BASIS else is_item_count(doc) and _permission("submit", doc))
		and all(
			row.counted_by and row.counted_by != frappe.session.user
			and (not row.variance_qty or str(row.reason or "").strip())
			for row in doc.get("items") or []
		)
	)


def _reconciliation(name, *, basis=ITEM_BASIS):
	"""Only called after permission to read the exact parent has been checked."""
	reference = frappe.db.get_value(HANDOFF, {"stock_count": name}, "stock_reconciliation")
	if not reference:
		return None
	status = frappe.db.get_value(NATIVE, reference, "docstatus")
	if status is None:
		return {"status": UNAVAILABLE_STATUS}
	result = {"status": NATIVE_STATUSES.get(cint(status), UNAVAILABLE_STATUS)}
	if (
		can_view_valuation(frappe.session.user)
		and (basis != BATCH_BASIS or can_review_batch_counts(frappe.session.user))
		and (basis != SERIAL_BASIS or can_review_serial_counts(frappe.session.user))
		and frappe.has_permission(NATIVE, "read", doc=reference, ignore_share_permissions=True)
	):
		result["name"] = reference
		result["docstatus"] = cint(status)
	return result


def _valuation_summary(doc):
	if not cint(doc.docstatus) or not can_view_valuation(frappe.session.user):
		return {}
	if count_basis(doc) == BATCH_BASIS and not can_review_batch_counts(frappe.session.user):
		return {}
	if count_basis(doc) == SERIAL_BASIS and not can_review_serial_counts(frappe.session.user):
		return {}
	row = frappe.db.get_value(
		COUNT_VALUATION, {"stock_count": doc.name},
		["currency", "cost_available", "shortage_value", "excess_value", "net_variance_value", "ledger_fingerprint"],
		as_dict=True,
	)
	if not row or row.ledger_fingerprint != doc.ledger_fingerprint:
		return {}
	return {
		"currency": row.currency,
		**{field: row.get(field) if cint(row.cost_available) else None
			for field in ("shortage_value", "excess_value", "net_variance_value")},
	}


@frappe.whitelist()
def get_context():
	_require_access()
	context = get_operating_context() or {}
	return {
		"company": context.get("company") or "",
		"branch": context.get("branch") or "",
		"as_at_date": nowdate(),
		"can_create": _permission("create"),
		"can_view_batch": _batch_workspace_available(),
		"can_view_serial": can_read_serial_counts(frappe.session.user),
		"show_serial_costs": can_review_serial_counts(frappe.session.user),
		"can_capture_serial": can_capture_serial_counts(frappe.session.user),
		"serial_statuses": list(SERIAL_STATUSES),
		"show_batch_costs": can_review_batch_counts(frappe.session.user),
		"can_capture_batch": _batch_capture_available(),
		"show_costs": can_view_valuation(frappe.session.user),
		"statuses": list(STATUSES),
		"batch_statuses": list(BATCH_STATUSES),
		"posting_enabled": posting_enabled(),
		"batch_posting_enabled": posting_enabled() and batch_posting_enabled(),
		"serial_posting_enabled": posting_enabled() and serial_posting_enabled(),
	}


@frappe.whitelist()
def search_options(kind: str, txt: str = "", company: str = "", branch: str = "", register: int = 0,
	count_basis: str = ITEM_BASIS):
	_require_access()
	_require_basis(count_basis)
	if count_basis == BATCH_BASIS and not cint(register):
		_require_batch_write()
	if count_basis == SERIAL_BASIS and not cint(register) and not can_capture_serial_counts(frappe.session.user):
		frappe.throw(_("You cannot change this serial count."), frappe.PermissionError)
	txt = str(txt or "").strip()[:100]
	if kind == "company":
		doctype, filters = "Company", {}
		if not cint(register):
			active = (get_operating_context() or {}).get("company")
			if active:
				filters["name"] = active
	elif kind in {"branch", "warehouse", "item", "item_group"}:
		if not company or not frappe.has_permission("Company", "read", doc=company, ignore_share_permissions=True):
			return []
		if not cint(register):
			resolve_guided_company(company, user=frappe.session.user)
		if kind == "branch":
			doctype = "Branch"
			filters = get_guided_branch_search_filters(company) if not cint(register) else {
				"name": ["in", list(_scope_locations(company, frappe.session.user))],
			}
		elif kind == "warehouse":
			doctype = "Warehouse"
			if not cint(register):
				if not branch:
					return []
				filters = get_guided_warehouse_search_filters(company, branch)
				if filters is None:
					return []
			else:
				locations = _scope_locations(company, frappe.session.user)
				allowed = locations.get(branch, set()) if branch else set().union(*locations.values())
				filters = {"company": company, "name": ["in", sorted(allowed)]}
		elif kind == "item_group":
			if cint(register) or not branch or count_basis != ITEM_BASIS:
				return []
			doctype, filters = "Item Group", {}
		else:
			if cint(register) or not branch:
				return []
			doctype = "Item"
			if count_basis == SERIAL_BASIS:
				filters = {"disabled": 0, "is_stock_item": 1, "has_serial_no": 1}
				if not can_read_mixed_serials(frappe.session.user):
					filters["has_batch_no"] = 0
			else:
				filters = {"disabled": 0, "is_stock_item": 1, "has_batch_no": int(count_basis == BATCH_BASIS), "has_serial_no": 0}
	else:
		frappe.throw(_("Choose a supported Stock Count filter."))
	if not frappe.has_permission(doctype, "read", ignore_share_permissions=True):
		return []
	from edgesuite_ui.search_ranking import rank_search_records

	fields = ["name", "item_name", "stock_uom"] if doctype == "Item" else ["name"]
	or_filters = {"name": ["like", f"%{txt}%"]}
	if doctype == "Item":
		or_filters["item_name"] = ["like", f"%{txt}%"]
	rows = frappe.get_list(doctype, filters=filters, or_filters=or_filters, fields=fields,
		order_by="name asc", limit_page_length=80)
	rows = [row for row in rows if frappe.has_permission(doctype, "read", doc=row.name, ignore_share_permissions=True)]
	ranked = rank_search_records(rows, txt, exact_fields=("name",), search_fields=("name", "item_name"), limit=20)
	return [{"value": row["name"], "label": row.get("item_name") or row["name"],
		"description": row.get("stock_uom") or ""} for row in ranked]


@frappe.whitelist()
def get_warehouse_items(company: str, branch: str, warehouse: str, as_at_date: str,
	item_group: str = "", name: str = ""):
	"""Select ordinary item identities with ledger history as at the date, not stock values.

	This is a count-sheet convenience, not a complete inventory assertion.
	The existing save controller still establishes and verifies the native balance.
	"""
	_require_access()
	if name:
		doc = _load(name)
		if not _permission("write", doc) or cint(doc.docstatus) or get_recount(doc.name) or is_replacement(doc.name):
			frappe.throw(_("You cannot change the selected items for this count."), frappe.PermissionError)
		if any(row.counted for row in doc.get("items") or []):
			frappe.throw(_("Start a recount before changing the selected items."))
	elif not _permission("create"):
		frappe.throw(_("You cannot create a Stock Count."), frappe.PermissionError)
	if not all(isinstance(value, str) and value.strip() for value in (company, branch, warehouse)):
		frappe.throw(_("Company, Branch and Warehouse are required."))
	if not isinstance(item_group, str):
		frappe.throw(_("Select a valid Item Group."))
	cutoff = resolve_count_cutoff(as_at_date)
	ledger_fields = _validate_location(company, branch, warehouse)
	if "item_code" not in ledger_fields:
		frappe.throw(_("You do not have permission to view stock item codes."), frappe.PermissionError)
	if frappe.session.user != "Administrator" and warehouse not in _scope_locations(company, frappe.session.user).get(branch, set()):
		frappe.throw(_("Select a permitted Warehouse for this Branch."), frappe.PermissionError)
	if item_group and not frappe.has_permission("Item Group", "read", doc=item_group, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to view this Item Group."), frappe.PermissionError)
	if not {"item_name", "stock_uom"}.issubset(get_permitted_fields("Item", user=frappe.session.user, permission_type="read")):
		frappe.throw(_("You do not have permission to view item names and stock units."), frappe.PermissionError)

	# Keyset pagination across distinct native ledger item identities. Do not
	# use current Bin quantities for a historical count or silently cap the sheet.
	result = []
	cursor = ""
	while True:
		ledger_rows = frappe.get_list("Stock Ledger Entry", fields=["item_code"], distinct=True,
			filters={"company": company, "warehouse": warehouse, "posting_datetime": ["<=", cutoff],
				"is_cancelled": 0, "item_code": [">", cursor]},
			order_by="item_code asc", limit=200)
		if not ledger_rows:
			break
		codes = [row["item_code"] for row in ledger_rows]
		if not codes[-1] or codes[-1] == cursor:
			frappe.throw(_("Unable to load the warehouse item list. Please retry."))
		cursor = codes[-1]
		filters = {"name": ["in", codes], "disabled": 0, "is_stock_item": 1,
			"has_batch_no": 0, "has_serial_no": 0, "has_variants": 0}
		if item_group:
			filters["item_group"] = item_group
		for row in frappe.get_list("Item", filters=filters, fields=["name", "item_name", "stock_uom"],
			order_by="name asc", limit=len(codes)):
			if row.stock_uom and frappe.has_permission("Item", "read", doc=row.name, ignore_share_permissions=True):
				result.append({"item_code": row.name, "item_name": row.item_name or row.name, "stock_uom": row.stock_uom})
		if len(ledger_rows) < 200:
			break
	return result


def _status_condition(status):
	"""Filter the effective register status before pagination, not persisted docstatus.

	Only the authorized parent list is returned. Private links are used solely
	to derive its already-disclosed action status; never select link references.
	"""
	count = frappe.qb.DocType(COUNT)
	closure = frappe.qb.DocType(RECOUNT)
	handoff = frappe.qb.DocType(HANDOFF)
	native = frappe.qb.DocType(NATIVE)
	closed = frappe.qb.from_(closure).select(closure.stock_count).where(closure.stock_count.notnull())
	replaced = closure.replacement_count.notnull() & (closure.replacement_count != "")
	if status in ("Recounted", "Abandoned"):
		abandoned = closure.replacement_count.isnull() | (closure.replacement_count == "")
		return count.name.isin(closed.where(replaced if status == "Recounted" else abandoned))
	linked = frappe.qb.from_(handoff).select(handoff.stock_count).where(
		handoff.stock_count.notnull() & handoff.stock_reconciliation.notnull()
		& (handoff.stock_reconciliation != "")
	)
	if status in BASE_STATUSES:
		return (count.count_status == status) & count.name.notin(closed) & count.name.notin(linked)
	if status == UNAVAILABLE_STATUS:
		selected = linked.left_join(native).on(handoff.stock_reconciliation == native.name).where(
			native.name.isnull() | native.docstatus.notin(tuple(NATIVE_STATUSES))
		)
	else:
		native_status = next(key for key, value in NATIVE_STATUSES.items() if value == status)
		selected = linked.join(native).on(handoff.stock_reconciliation == native.name).where(native.docstatus == native_status)
	return count.name.notin(closed) & count.name.isin(selected)


def _quantity_summary(doc):
	"""Never sum different stock units or treat uncounted items as zero."""
	totals = {}
	for row in doc.get("items") or []:
		if not cint(row.counted) or not row.stock_uom:
			continue
		shortage, excess = totals.setdefault(row.stock_uom, [Decimal(0), Decimal(0)])
		variance = Decimal(str(row.variance_qty or 0))
		if variance < 0:
			shortage -= variance
		elif variance > 0:
			excess += variance
		totals[row.stock_uom] = [shortage, excess]
	return [
		{"stock_uom": uom, "shortage_qty": float(shortage), "excess_qty": float(excess)}
		for uom, (shortage, excess) in sorted(totals.items())
	]


@frappe.whitelist()
def get_register(filters=None, page: int = 1, page_size: int = 25, basis: str = ITEM_BASIS):
	_require_access()
	_require_basis(basis)
	filters = _object(filters or {})
	query = {}
	for field in ("company", "branch", "warehouse", "as_at_date", "count_status"):
		if filters.get(field):
			if not isinstance(filters[field], str):
				frappe.throw(_("Choose a valid Stock Count filter."))
			query[field] = filters[field]
	if "as_at_date" in query:
		resolve_count_cutoff(query["as_at_date"])
	status = query.pop("count_status", None)
	if status and status not in (SERIAL_STATUSES if basis == SERIAL_BASIS else BATCH_STATUSES if basis == BATCH_BASIS else STATUSES):
		frappe.throw(_("Select a valid Stock Count status."))
	if filters.get("reference"):
		query["name"] = ["like", "%" + str(filters["reference"])[:100].strip() + "%"]
	page, page_size = max(1, cint(page)), max(1, min(cint(page_size) or 25, 100))
	register_query = frappe.get_list(COUNT, filters=query, fields=list(REGISTER_FIELDS),
		order_by="as_at_date desc, name desc", limit_start=(page - 1) * page_size,
		limit_page_length=page_size + 1, run=False)
	count = frappe.qb.DocType(COUNT)
	if basis == SERIAL_BASIS:
		register_query = register_query.where((count.count_basis == SERIAL_BASIS) & count.docstatus.isin((0, 1)))
	elif basis == BATCH_BASIS:
		register_query = register_query.where((count.count_basis == BATCH_BASIS) & count.docstatus.isin((0, 1)))
	else:
		register_query = register_query.where(count.count_basis.isnull() | count.count_basis.isin(("", ITEM_BASIS)))
	if status:
		register_query = register_query.where(_status_condition(status))
	rows = register_query.run(as_dict=True)
	result = []
	for row in rows[:page_size]:
		doc = frappe.get_doc(COUNT, row.name)
		if not _permission("read", doc) or count_basis(doc) != basis:
			continue
		if basis == SERIAL_BASIS:
			closure = get_recount(doc.name)
			reconciliation = _reconciliation(doc.name, basis=SERIAL_BASIS)
			result.append({**row, **_valuation_summary(doc), "count_basis": SERIAL_BASIS, "quantity_differences": _quantity_summary(doc),
				"action_status": _closure_status(closure) if closure else reconciliation["status"] if reconciliation else row.count_status})
			continue
		if basis == BATCH_BASIS:
			closure = get_recount(doc.name)
			reconciliation = _reconciliation(doc.name, basis=BATCH_BASIS)
			result.append({**row, **_valuation_summary(doc), "count_basis": BATCH_BASIS, "quantity_differences": _quantity_summary(doc),
				"action_status": _closure_status(closure) if closure else reconciliation["status"] if reconciliation else row.count_status})
			continue
		reconciliation = _reconciliation(doc.name)
		recount = get_recount(doc.name)
		result.append({**row, **_valuation_summary(doc), "quantity_differences": _quantity_summary(doc),
			"action_status": _closure_status(recount) if recount else reconciliation["status"] if reconciliation else row.count_status})
	return {"rows": result, "page": page, "has_next": len(rows) > page_size, "has_previous": page > 1}


def _closure_status(recount):
	return "Recounted" if recount.replacement_count else "Abandoned"


def _recount_summary(recount, *, basis=ITEM_BASIS):
	if not recount:
		return None
	result = {"status": _closure_status(recount), "reason": recount.reason, "requested_by": recount.requested_by, "requested_on": recount.requested_on}
	if recount.replacement_count and _permission("read", recount.replacement_count):
		# Do not expose a cross-basis reference even if legacy data is malformed.
		stored_basis = frappe.db.get_value(COUNT, recount.replacement_count, "count_basis") or ITEM_BASIS
		if stored_basis == basis:
			result["replacement_count"] = recount.replacement_count
	return result


def _detail(doc):
	if not is_item_count(doc):
		frappe.throw(_("Batch counts are not available in this workspace."), frappe.PermissionError)
	reconciliation = _reconciliation(doc.name)
	recount = get_recount(doc.name)
	editable = not recount and not cint(doc.docstatus) and _permission("write", doc)
	valuation = None
	if cint(doc.docstatus) and can_view_valuation(frappe.session.user) and cint(doc.quantity_only):
		valuation = get_approved_valuation(doc.name)
	can_approve = not recount and _can_approve(doc)
	doc.apply_fieldlevel_read_permissions()
	result = {key: doc.get(key) for key in REGISTER_FIELDS + ("notes", "evidence", "approved_by", "approved_on", "later_movements")}
	result["items"] = [{key: row.get(key) for key in ROW_OUTPUTS} for row in doc.get("items") or []]
	result.update({
		"valuation": valuation, "reconciliation": reconciliation,
		"action_status": _closure_status(recount) if recount else reconciliation["status"] if reconciliation else doc.count_status,
		"recount": _recount_summary(recount), "is_recount": is_replacement(doc.name),
		"can_recount": can_start_recount(doc),
		"can_abandon": can_close_count(doc),
		"can_edit": editable, "can_approve": can_approve,
		"can_prepare_reconciliation": bool(
			not recount and not reconciliation and cint(doc.docstatus) == 1 and doc.count_status == "Awaiting Reconciliation"
			and can_view_valuation(frappe.session.user)
			and frappe.has_permission(NATIVE, "create", ignore_share_permissions=True)
		),
	})
	return result


@frappe.whitelist()
def get_count(name: str):
	return _detail(_load(name))


@frappe.whitelist(methods=["POST"])
@safe_count_write()
def save_count(values, name: str = "", modified: str = ""):
	_require_access()
	values = _object(values)
	if values.get("count_basis") not in (None, "", ITEM_BASIS):
		frappe.throw(_("Batch counts are not available in this workspace."), frappe.PermissionError)
	if name:
		doc = _load(name, lock=True)
		_assert_revision(doc, modified)
		if cint(doc.docstatus) or not _permission("write", doc):
			frappe.throw(_("You cannot edit this Stock Count."), frappe.PermissionError)
	else:
		if not _permission("create"):
			frappe.throw(_("You cannot create a Stock Count."), frappe.PermissionError)
		doc = frappe.new_doc(COUNT)
	for field in HEADER_INPUTS:
		if field in values:
			doc.set(field, values[field])
	rows = values.get("items")
	if not isinstance(rows, list) or not rows:
		frappe.throw(_("Select at least one item to count."))
	# Preserve native child identities for unchanged items; never accept
	# client-supplied approval, stock balance, monetary values or docstatus.
	previous = {row.item_code: row for row in doc.get("items") or []}
	updated = []
	for source in rows:
		if not isinstance(source, dict) or not isinstance(source.get("item_code"), str):
			frappe.throw(_("Enter valid item details."))
		if source.get("batch_no") or source.get("serial_no"):
			frappe.throw(_("Ordinary Stock Count does not accept tracked rows."))
		if source.get("counted") in (1, "1") and source.get("physical_qty") in (None, ""):
			frappe.throw(_("Enter a physical quantity for every counted item."))
		item = previous.get(source.get("item_code"))
		row = {key: source.get(key) for key in ROW_INPUTS}
		if item:
			row["name"] = item.name
		updated.append(row)
	doc.set("items", updated)
	if name:
		doc.save()
	else:
		doc.insert()
	return _detail(doc)


def _batch_detail(doc):
	_require_basis(BATCH_BASIS)
	if count_basis(doc) != BATCH_BASIS or cint(doc.docstatus) not in (0, 1) or not _permission("read", doc):
		frappe.throw(_("You do not have access to this batch count."), frappe.PermissionError)
	closure = get_recount(doc.name)
	reconciliation = _reconciliation(doc.name, basis=BATCH_BASIS)
	show_costs = can_review_batch_counts(frappe.session.user)
	valuation = get_approved_valuation(doc.name) if cint(doc.docstatus) == 1 and show_costs else None
	can_approve = not closure and _can_approve(doc)
	editable = not closure and not cint(doc.docstatus) and can_edit_batch_count(doc)
	doc.apply_fieldlevel_read_permissions()
	result = {key: doc.get(key) for key in REGISTER_FIELDS + ("notes", "later_movements", "approved_by", "approved_on")}
	result["items"] = [{key: row.get(key) for key in ROW_OUTPUTS + ("batch_no",)}
		for row in doc.get("items") or []]
	result.update({
		"count_basis": BATCH_BASIS,
		"action_status": _closure_status(closure) if closure else reconciliation["status"] if reconciliation else doc.count_status,
		"can_edit": editable, "quantity_differences": _quantity_summary(doc),
		"native_editable": bool(editable and frappe.session.user == "Administrator" and _permission("write", doc)),
		"recount": _recount_summary(closure, basis=BATCH_BASIS), "is_recount": is_replacement(doc.name),
		"can_recount": can_start_recount(doc, basis=BATCH_BASIS),
		"can_abandon": can_close_count(doc, basis=BATCH_BASIS),
		"can_approve": can_approve,
		"can_prepare_reconciliation": bool(
			not closure and not reconciliation and cint(doc.docstatus) == 1
			and doc.count_status == "Awaiting Reconciliation"
			and can_prepare_batch_handoff(frappe.session.user)
			and frappe.has_permission(NATIVE, "create", ignore_share_permissions=True)
		),
		"reconciliation": reconciliation,
	})
	if show_costs:
		result["valuation"] = valuation
	return result


@frappe.whitelist()
def get_batch_count(name: str):
	return _batch_detail(_load(name, basis=BATCH_BASIS))


@frappe.whitelist(methods=["POST"])
def save_batch_count(values, name: str = "", modified: str = ""):
	_require_access()
	_require_basis(BATCH_BASIS)
	_require_batch_write()
	if not isinstance(name, str):
		frappe.throw(_("Select a valid Stock Count."))
	with batch_capture_context(name):
		return _save_batch_count(values, name, modified)


def _save_batch_count(values, name, modified):
	values = _object(values)
	if values.get("count_basis") not in (None, BATCH_BASIS):
		frappe.throw(_("The Stock Count basis cannot be changed."))
	if name:
		doc = _load(name, lock=True, basis=BATCH_BASIS)
		_assert_revision(doc, modified)
		if get_recount(doc.name, lock=True) or cint(doc.docstatus) or not _permission("write", doc):
			frappe.throw(_("You cannot edit this Stock Count."), frappe.PermissionError)
	else:
		if not _permission("create"):
			frappe.throw(_("You cannot create a Stock Count."), frappe.PermissionError)
		doc = frappe.new_doc(COUNT)
		doc.count_basis = BATCH_BASIS
	for field in HEADER_INPUTS:
		if field in values:
			doc.set(field, values[field])
	rows = values.get("items")
	if not isinstance(rows, list) or not rows:
		frappe.throw(_("Select at least one batch-tracked item to count."))
	previous = {(row.item_code, row.batch_no): row for row in doc.get("items") or []}
	updated = []
	seen = set()
	for source in rows:
		if not isinstance(source, dict) or not isinstance(source.get("item_code"), str):
			frappe.throw(_("Enter valid item details."))
		if source.get("counted") in (1, "1") and source.get("physical_qty") in (None, ""):
			frappe.throw(_("Enter a physical quantity for every counted batch."))
		if source.get("serial_no"):
			frappe.throw(_("Record serial numbers in a Serial Count."))
		batch_no = source.get("batch_no")
		if name and (not isinstance(batch_no, str) or not batch_no.strip()):
			frappe.throw(_("Select a valid batch."))
		if not name and batch_no not in (None, ""):
			frappe.throw(_("Save the complete batch count sheet before entering physical quantities."))
		key = (source["item_code"], batch_no or "")
		if key in seen or (name and key not in previous):
			frappe.throw(_("The saved batch count identities cannot be changed."))
		seen.add(key)
		row = {field: source.get(field) for field in ROW_INPUTS}
		if name:
			row.update({"batch_no": batch_no, "name": previous[key].name})
		updated.append(row)
	if name and seen != set(previous):
		frappe.throw(_("The saved batch count identities cannot be changed."))
	doc.set("items", updated)
	if name:
		doc.save()
	else:
		doc.insert()
	return _batch_detail(doc)


@frappe.whitelist(methods=["POST"])
def approve_batch_count(name: str, modified: str):
	doc = _load(name, lock=True, basis=BATCH_BASIS)
	_assert_revision(doc, modified)
	if get_recount(doc.name, lock=True) or not _can_approve(doc):
		frappe.throw(_("You cannot approve this count. Check the quantities, reasons and reviewer."), frappe.PermissionError)
	with batch_review_context(doc.name):
		doc.submit()
	return _batch_detail(doc)


@frappe.whitelist()
def preview_batch_valuation(name: str):
	from retailedge.stock_count_batch_valuation import calculate_batch_valuation

	doc = _load(name, basis=BATCH_BASIS)
	if not can_review_batch_counts(frappe.session.user):
		frappe.throw(_("You do not have permission to view batch valuation."), frappe.PermissionError)
	if cint(doc.docstatus) == 1:
		return get_approved_valuation(name)
	if get_recount(doc.name) or doc.count_status != "Ready for Review":
		frappe.throw(_("Save the completed count before reviewing its valuation."))
	return {"currency": doc.currency, **calculate_batch_valuation(doc)}


@frappe.whitelist(methods=["POST"])
@safe_count_write()
def approve_count(name: str, modified: str):
	doc = _load(name, lock=True)
	_assert_revision(doc, modified)
	if not _can_approve(doc):
		frappe.throw(_("You cannot approve this count. Check the quantities, reasons and reviewer."), frappe.PermissionError)
	doc.submit()
	return _detail(doc)


@frappe.whitelist()
def preview_valuation(name: str):
	doc = _load(name)
	if not can_view_valuation(frappe.session.user):
		frappe.throw(_("You do not have permission to view stock valuation."), frappe.PermissionError)
	if cint(doc.docstatus):
		return get_approved_valuation(name)
	if doc.count_status != "Ready for Review" or not doc.ledger_fingerprint:
		frappe.throw(_("Save the completed count before reviewing its valuation."))
	snapshot = read_count_baseline(
		company=doc.company, branch=doc.branch, warehouse=doc.warehouse,
		as_at_date=doc.as_at_date, frozen_cutoff=doc.baseline_cutoff,
		item_codes=[row.item_code for row in doc.get("items")], include_costs=True,
	)
	assert_unchanged(doc.ledger_fingerprint, read_ledger_guard(snapshot))
	precision = frappe.new_doc(COUNT_VALUATION)
	precision.currency = doc.currency
	return {"currency": doc.currency, **calculate_valuation(
		doc, snapshot, currency_precision=precision.precision("net_variance_value"),
	)}


@frappe.whitelist(methods=["POST"])
@safe_count_write()
def attach_evidence(name: str, modified: str, file_url: str):
	doc = _load(name, lock=True)
	_assert_revision(doc, modified)
	if cint(doc.docstatus) or not _permission("write", doc):
		frappe.throw(_("You cannot change the count evidence."), frappe.PermissionError)
	if not isinstance(file_url, str) or not file_url.startswith("/private/files/"):
		frappe.throw(_("Select a private file attached to this count."), frappe.PermissionError)
	file_name = frappe.db.get_value("File", {
		"file_url": file_url, "attached_to_doctype": COUNT,
		"attached_to_name": doc.name, "is_private": 1,
	}, "name")
	if not file_name or not frappe.has_permission("File", "read", doc=file_name, ignore_share_permissions=True):
		frappe.throw(_("Select a private file attached to this count."), frappe.PermissionError)
	doc.evidence = file_url
	doc.save()
	return _detail(doc)


@frappe.whitelist(methods=["POST"])
@safe_count_write()
def start_recount(name: str, modified: str, reason: str):
	doc = _load(name, lock=True)
	_assert_revision(doc, modified)
	return _detail(create_recount(doc, reason))


@frappe.whitelist(methods=["POST"])
def abandon_saved_count(name: str, modified: str, reason: str):
	doc = _load(name, lock=True)
	_assert_revision(doc, modified)
	return _detail(abandon_count(doc, reason))


@frappe.whitelist(methods=["POST"])
def start_batch_recount(name: str, modified: str, reason: str):
	_require_access()
	_require_basis(BATCH_BASIS)
	if not batch_closure_available():
		frappe.throw(_("You cannot close this batch count."), frappe.PermissionError)
	doc = _load(name, lock=True, basis=BATCH_BASIS)
	_assert_revision(doc, modified)
	return _batch_detail(create_recount(doc, reason, basis=BATCH_BASIS))


@frappe.whitelist(methods=["POST"])
def abandon_batch_count(name: str, modified: str, reason: str):
	_require_access()
	_require_basis(BATCH_BASIS)
	if not batch_closure_available():
		frappe.throw(_("You cannot close this batch count."), frappe.PermissionError)
	doc = _load(name, lock=True, basis=BATCH_BASIS)
	_assert_revision(doc, modified)
	return _batch_detail(abandon_count(doc, reason, basis=BATCH_BASIS))


def _serial_detail(doc):
	_require_basis(SERIAL_BASIS)
	if count_basis(doc) != SERIAL_BASIS or cint(doc.docstatus) not in (0, 1) or not _permission("read", doc):
		frappe.throw(_("You do not have permission to view this serial count."), frappe.PermissionError)
	closure = get_recount(doc.name)
	reconciliation = _reconciliation(doc.name, basis=SERIAL_BASIS)
	editable = not closure and can_edit_serial_count(doc)
	show_costs = can_review_serial_counts(frappe.session.user)
	valuation = get_approved_valuation(doc.name) if cint(doc.docstatus) == 1 and show_costs else None
	can_approve = not closure and _can_approve(doc)
	targets = serial_draft_targets(doc, valuation) if (
		not closure and not reconciliation and valuation
		and can_prepare_serial_handoff(frappe.session.user)
		and frappe.has_permission(NATIVE, "create", ignore_share_permissions=True)
	) else None
	can_prepare = bool(targets and can_create_retained_serial_bundles(targets))
	can_recount = can_start_recount(doc, basis=SERIAL_BASIS)
	can_abandon = can_close_count(doc, basis=SERIAL_BASIS)
	doc.apply_fieldlevel_read_permissions()
	result = {key: doc.get(key) for key in REGISTER_FIELDS + ("notes", "later_movements", "approved_by", "approved_on")}
	result["items"] = [{key: row.get(key) for key in ROW_OUTPUTS + ("serial_no", "batch_no")}
		for row in doc.get("items") or []]
	# The native document can contain ISO strings immediately after save
	# and datetime objects after reload. Preserve the identical public
	# evidence representation, including all microseconds, in both paths.
	for row in result["items"]:
		row["counted_on"] = get_datetime(row["counted_on"]).isoformat() if row["counted_on"] else None
	result.update({
		"count_basis": SERIAL_BASIS, "action_status": _closure_status(closure) if closure else reconciliation["status"] if reconciliation else doc.count_status,
		"quantity_differences": _quantity_summary(doc), "can_edit": editable,
		"native_editable": bool(editable and frappe.session.user == "Administrator"),
		"recount": _recount_summary(closure, basis=SERIAL_BASIS), "is_recount": is_replacement(doc.name),
		"can_recount": can_recount, "can_abandon": can_abandon,
		"can_approve": can_approve, "can_prepare_reconciliation": can_prepare,
		"reconciliation": reconciliation,
	})
	if show_costs:
		result["valuation"] = valuation
	return result


@frappe.whitelist()
def get_serial_count(name: str):
	return _serial_detail(_load(name, basis=SERIAL_BASIS))


@frappe.whitelist(methods=["POST"])
def save_serial_count(values, name: str = "", modified: str = ""):
	_require_access()
	_require_basis(SERIAL_BASIS)
	if not can_capture_serial_counts(frappe.session.user):
		frappe.throw(_("You cannot change this serial count."), frappe.PermissionError)
	if not isinstance(name, str):
		frappe.throw(_("Select a valid Stock Count."))
	with serial_capture_context(name):
		return _save_serial_count(values, name, modified)


def _save_serial_count(values, name, modified):
	values = _object(values)
	if values.get("count_basis") not in (None, SERIAL_BASIS):
		frappe.throw(_("The Stock Count basis cannot be changed."))
	if name:
		doc = _load(name, lock=True, basis=SERIAL_BASIS)
		_assert_revision(doc, modified)
		if get_recount(doc.name, lock=True) or cint(doc.docstatus) or not _permission("write", doc):
			frappe.throw(_("You cannot edit this Stock Count."), frappe.PermissionError)
	else:
		if not _permission("create"):
			frappe.throw(_("You cannot create a Stock Count."), frappe.PermissionError)
		doc = frappe.new_doc(COUNT)
		doc.count_basis = SERIAL_BASIS
	for field in HEADER_INPUTS:
		if field in values:
			doc.set(field, values[field])
	rows = values.get("items")
	if not isinstance(rows, list) or not rows:
		frappe.throw(_("Select at least one serialized item."))
	previous = {identity(row): row for row in doc.get("items") or []}
	updated, seen = [], set()
	for source in rows:
		if not isinstance(source, dict) or not isinstance(source.get("item_code"), str):
			frappe.throw(_("Enter valid item details."))
		serial, batch = source.get("serial_no"), source.get("batch_no") or ""
		if not isinstance(batch, str) or (name and (not isinstance(serial, str) or not serial.strip())):
			frappe.throw(_("Select a valid serial number and batch."))
		if not name and (serial or batch):
			frappe.throw(_("Save the serial count sheet before recording presence."))
		if source.get("counted") in (1, "1") and source.get("physical_qty") in (None, ""):
			frappe.throw(_("Record each counted serial as present or missing."))
		key = (source["item_code"], serial or None, batch)
		if key in seen or (name and key not in previous):
			frappe.throw(_("The saved serial count identities cannot be changed."))
		seen.add(key)
		row = {field: source.get(field) for field in ROW_INPUTS}
		if name:
			row.update({"serial_no": serial, "batch_no": batch, "name": previous[key].name})
		updated.append(row)
	if name and seen != set(previous):
		frappe.throw(_("The saved serial count identities cannot be changed."))
	doc.set("items", updated)
	if name:
		doc.save()
	else:
		doc.insert()
	return _serial_detail(doc)


@frappe.whitelist(methods=["POST"])
def start_serial_recount(name: str, modified: str, reason: str):
	_require_access()
	_require_basis(SERIAL_BASIS)
	if not serial_closure_available():
		frappe.throw(_("You cannot close this serial count."), frappe.PermissionError)
	doc = _load(name, lock=True, basis=SERIAL_BASIS)
	_assert_revision(doc, modified)
	return _serial_detail(create_recount(doc, reason, basis=SERIAL_BASIS))


@frappe.whitelist(methods=["POST"])
def abandon_serial_count(name: str, modified: str, reason: str):
	_require_access()
	_require_basis(SERIAL_BASIS)
	if not serial_closure_available():
		frappe.throw(_("You cannot close this serial count."), frappe.PermissionError)
	doc = _load(name, lock=True, basis=SERIAL_BASIS)
	_assert_revision(doc, modified)
	return _serial_detail(abandon_count(doc, reason, basis=SERIAL_BASIS))


@frappe.whitelist()
def preview_serial_valuation(name: str):
	from retailedge.stock_count_serial_valuation import calculate_serial_valuation

	doc = _load(name, basis=SERIAL_BASIS)
	if not can_review_serial_counts(frappe.session.user):
		frappe.throw(_("You do not have permission to view serial valuation."), frappe.PermissionError)
	if cint(doc.docstatus) == 1:
		return get_approved_valuation(name)
	if get_recount(doc.name) or doc.count_status != "Ready for Review":
		frappe.throw(_("Save the completed count before reviewing its valuation."))
	return {"currency": doc.currency, **calculate_serial_valuation(doc)}


@frappe.whitelist(methods=["POST"])
def approve_serial_count(name: str, modified: str):
	doc = _load(name, lock=True, basis=SERIAL_BASIS)
	_assert_revision(doc, modified)
	if get_recount(doc.name, lock=True) or not _can_approve(doc):
		frappe.throw(_("You cannot approve this count. Check the quantities, reasons and reviewer."), frappe.PermissionError)
	with serial_review_context(doc.name):
		doc.submit()
	return _serial_detail(doc)
