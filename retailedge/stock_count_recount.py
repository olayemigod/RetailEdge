"""Immutable original-to-replacement count evidence; no stock or GL mutation."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, nowdate

from retailedge.stock_count_access import COUNT, can_view_valuation, is_item_count

RECOUNT = "RetailEdge Stock Count Recount"
HANDOFF = "RetailEdge Stock Count Handoff"
NATIVE = "Stock Reconciliation"
_SCOPE = ("company", "branch", "warehouse", "as_at_date")


def get_recount(name, *, lock=False):
	if not name or not frappe.db.table_exists(RECOUNT):
		return None
	return frappe.db.get_value(RECOUNT, {"stock_count": name},
		["replacement_count", "reason", "requested_by", "requested_on"], as_dict=True, for_update=lock)


def assert_not_superseded(name, *, lock=False):
	closure = get_recount(name, lock=lock)
	if closure:
		if closure.replacement_count:
			frappe.throw(_("This count was replaced by a recount. Open the replacement count."))
		frappe.throw(_("This Stock Count was abandoned and cannot be changed."))


def is_replacement(name):
	return bool(name and frappe.db.table_exists(RECOUNT) and frappe.db.exists(RECOUNT, {"replacement_count": name}))


def validate_replacement_scope(doc, previous):
	if not previous or not is_replacement(previous.name):
		return
	if (
		any(str(doc.get(field)) != str(previous.get(field)) for field in _SCOPE)
		or {row.item_code for row in doc.get("items") or []}
		!= {row.item_code for row in previous.get("items") or []}
	):
		frappe.throw(_("A recount must retain its original Company, Branch, Warehouse, date and item selection."))


def _native_status(name, *, lock=False):
	reference = frappe.db.get_value(HANDOFF, {"stock_count": name}, "stock_reconciliation", for_update=lock)
	if not reference:
		return None
	status = frappe.db.get_value(NATIVE, reference, "docstatus", for_update=lock)
	# Missing native references must not be silently treated as unposted.
	return cint(status) if status is not None else -1


def can_close_count(doc, *, lock=False):
	if not is_item_count(doc) or not doc.get("quantity_only") or not doc.get("items") or get_recount(doc.name, lock=lock):
		return False
	user = frappe.session.user
	if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		return False
	if cint(doc.docstatus) == 0:
		return bool(frappe.has_permission(COUNT, "write", doc=doc, ignore_share_permissions=True))
	if cint(doc.docstatus) != 1 or doc.count_status == "Balanced":
		return False
	if not can_view_valuation(user) or not frappe.has_permission(COUNT, "submit", ignore_share_permissions=True):
		return False
	return _native_status(doc.name, lock=lock) in (None, 0, 2)


def can_start_recount(doc, *, lock=False):
	return can_close_count(doc, lock=lock) and bool(
		frappe.has_permission(COUNT, "create", ignore_share_permissions=True)
	)


def _validate_reason(reason):
	if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
		frappe.throw(_("Enter a reason (up to 1000 characters)."))
	return reason.strip()


def abandon_count(doc, reason):
	"""Retain original evidence without creating another count or posting stock."""
	reason = _validate_reason(reason)
	existing = get_recount(doc.name, lock=True)
	if existing:
		if existing.replacement_count:
			frappe.throw(_("This count already has a replacement."))
		return doc
	if not can_close_count(doc, lock=True):
		frappe.throw(_("You cannot abandon this count. A posted reconciliation must be cancelled first."), frappe.PermissionError)
	frappe.get_doc({
		"doctype": RECOUNT, "stock_count": doc.name,
		"reason": reason, "requested_by": frappe.session.user,
		"requested_on": frappe.utils.now_datetime(),
	}).insert(ignore_permissions=True)
	return doc


def create_recount(doc, reason):
	"""Caller holds the original parent lock and has checked its read/revision.

	Native draft insertion and immutable reference creation share one transaction.
	Any existing replacement is returned only with native read authorization.
	"""
	reason = _validate_reason(reason)
	existing = get_recount(doc.name, lock=True)
	if existing:
		if not existing.replacement_count:
			frappe.throw(_("This count was abandoned. Create a new Stock Count if needed."))
		replacement = frappe.get_doc(COUNT, existing.replacement_count)
		if not frappe.has_permission(COUNT, "read", doc=replacement, ignore_share_permissions=True):
			frappe.throw(_("You do not have permission to view the replacement count."), frappe.PermissionError)
		return replacement
	if not can_start_recount(doc, lock=True):
		frappe.throw(_("You cannot recount this record. A posted reconciliation must be cancelled first."), frappe.PermissionError)
	replacement = frappe.get_doc({
		"doctype": COUNT, "company": doc.company, "branch": doc.branch,
		"warehouse": doc.warehouse, "as_at_date": nowdate(),
		"items": [{"item_code": row.item_code, "counted": 0, "physical_qty": 0} for row in doc.get("items")],
	}).insert()
	frappe.get_doc({
		"doctype": RECOUNT, "stock_count": doc.name, "replacement_count": replacement.name,
		"reason": reason.strip(), "requested_by": frappe.session.user,
		"requested_on": frappe.utils.now_datetime(),
	}).insert(ignore_permissions=True)
	return replacement
