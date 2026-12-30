"""Immutable original-to-replacement count evidence; no stock or GL mutation."""

from __future__ import annotations

from contextvars import ContextVar

import frappe
from frappe import _
from frappe.utils import cint, nowdate

from retailedge.stock_count_access import BATCH_BASIS, COUNT, ITEM_BASIS, SERIAL_BASIS, can_view_valuation, count_basis

RECOUNT = "RetailEdge Stock Count Recount"
HANDOFF = "RetailEdge Stock Count Handoff"
NATIVE = "Stock Reconciliation"
_SCOPE = ("company", "branch", "warehouse", "as_at_date")
# Only the locked batch closure service may insert its private link. The
# marker is request-local server state, never a document or RPC field.
_BATCH_CLOSURE = ContextVar("retailedge_batch_count_closure", default=None)


def _batch_closure_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_batch_closure_enabled", 0)))


def batch_closure_available():
	from retailedge.stock_count_batch_access import can_capture_batch_counts
	from retailedge.stock_count_batch_capture import batch_capture_enabled

	user = frappe.session.user
	if not batch_capture_enabled():
		return False
	if user == "Administrator":
		return True
	return bool(
		_batch_closure_enabled() and can_capture_batch_counts(user)
		and frappe.has_permission(COUNT, "write", user=user, ignore_share_permissions=True)
	)


def serial_closure_available():
	from retailedge.stock_count_serial_access import can_capture_serial_counts

	user = frappe.session.user
	return bool(can_capture_serial_counts(user) and (
		user == "Administrator" or (
			cint(frappe.conf.get("retailedge_stock_count_serial_closure_enabled", 0))
			and frappe.has_permission(COUNT, "write", user=user, ignore_share_permissions=True)
		)
	))


def _tracked_closure_available(basis):
	return batch_closure_available() if basis == BATCH_BASIS else serial_closure_available() if basis == SERIAL_BASIS else False


def _basis_allowed(doc, basis):
	return count_basis(doc) == basis and (
		basis == ITEM_BASIS or (basis in (BATCH_BASIS, SERIAL_BASIS) and _tracked_closure_available(basis))
	)


def _require_closure_basis(doc, basis):
	if not _basis_allowed(doc, basis) or not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		frappe.throw(_("You cannot close this Stock Count."), frappe.PermissionError)


def validate_new_closure(link):
	"""Prevent direct or cross-basis native inserts involving batch evidence."""
	original = frappe.db.get_value(COUNT, link.stock_count, "count_basis")
	replacement = frappe.db.get_value(COUNT, link.replacement_count, "count_basis") if link.replacement_count else None
	if not {original, replacement}.intersection((BATCH_BASIS, SERIAL_BASIS)):
		return
	if (
		original not in (BATCH_BASIS, SERIAL_BASIS) or (link.replacement_count and replacement != original)
		or _BATCH_CLOSURE.get() != (frappe.session.user, link.stock_count, link.replacement_count or "")
		or link.requested_by != frappe.session.user
		or not _tracked_closure_available(original)
	):
		frappe.throw(_("Close or replace this count through its Stock Count register."), frappe.PermissionError)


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


def can_close_count(doc, *, lock=False, basis=ITEM_BASIS):
	if not _basis_allowed(doc, basis) or not doc.get("quantity_only") or not doc.get("items") or get_recount(doc.name, lock=lock):
		return False
	user = frappe.session.user
	if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		return False
	if cint(doc.docstatus) == 0:
		if basis == SERIAL_BASIS:
			from retailedge.stock_count_serial_access import can_edit_serial_count

			return _native_status(doc.name, lock=lock) is None and can_edit_serial_count(doc)
		if basis == BATCH_BASIS:
			if _native_status(doc.name, lock=lock) is not None:
				return False
			# Same contextual native write authorization as quantity capture.
			# No generic write permission survives this check.
			from retailedge.stock_count_batch_access import can_edit_batch_count

			return can_edit_batch_count(doc)
		return bool(frappe.has_permission(COUNT, "write", doc=doc, ignore_share_permissions=True))
	if cint(doc.docstatus) != 1 or doc.count_status == "Balanced":
		return False
	if basis == SERIAL_BASIS:
		from retailedge.stock_count_serial_access import can_review_serial_counts

		if not can_review_serial_counts(user):
			return False
	if basis == BATCH_BASIS:
		from retailedge.stock_count_batch_access import can_review_batch_counts

		if not can_review_batch_counts(user):
			return False
	if not can_view_valuation(user) or not frappe.has_permission(COUNT, "submit", ignore_share_permissions=True):
		return False
	return _native_status(doc.name, lock=lock) in (None, 0, 2)


def can_start_recount(doc, *, lock=False, basis=ITEM_BASIS):
	return can_close_count(doc, lock=lock, basis=basis) and bool(
		frappe.has_permission(COUNT, "create", ignore_share_permissions=True)
	)


def _validate_reason(reason):
	if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
		frappe.throw(_("Enter a reason (up to 1000 characters)."))
	return reason.strip()


def _insert_closure(doc, reason, *, basis, replacement=None):
	link = frappe.get_doc({
		"doctype": RECOUNT, "stock_count": doc.name,
		"replacement_count": replacement.name if replacement else None,
		"reason": reason, "requested_by": frappe.session.user,
		"requested_on": frappe.utils.now_datetime(),
	})
	if basis not in (BATCH_BASIS, SERIAL_BASIS):
		link.insert(ignore_permissions=True)
		return
	token = _BATCH_CLOSURE.set((frappe.session.user, doc.name, link.replacement_count or ""))
	try:
		link.insert(ignore_permissions=True)
	finally:
		_BATCH_CLOSURE.reset(token)


def abandon_count(doc, reason, *, basis=ITEM_BASIS):
	"""Retain original evidence without creating another count or posting stock."""
	_require_closure_basis(doc, basis)
	reason = _validate_reason(reason)
	existing = get_recount(doc.name, lock=True)
	if existing:
		if existing.replacement_count:
			frappe.throw(_("This count already has a replacement."))
		return doc
	if not can_close_count(doc, lock=True, basis=basis):
		frappe.throw(_("You cannot abandon this count. A posted reconciliation must be cancelled first."), frappe.PermissionError)
	_insert_closure(doc, reason, basis=basis)
	return doc


def create_recount(doc, reason, *, basis=ITEM_BASIS):
	"""Caller holds the original parent lock and has checked its read/revision.

	Native draft insertion and immutable reference creation share one transaction.
	Any existing replacement is returned only with native read authorization.
	"""
	_require_closure_basis(doc, basis)
	reason = _validate_reason(reason)
	existing = get_recount(doc.name, lock=True)
	if existing:
		if not existing.replacement_count:
			frappe.throw(_("This count was abandoned. Create a new Stock Count if needed."))
		replacement = frappe.get_doc(COUNT, existing.replacement_count)
		if count_basis(replacement) != basis or not frappe.has_permission(COUNT, "read", doc=replacement, ignore_share_permissions=True):
			frappe.throw(_("You do not have permission to view the replacement count."), frappe.PermissionError)
		return replacement
	if not can_start_recount(doc, lock=True, basis=basis):
		frappe.throw(_("You cannot recount this record. A posted reconciliation must be cancelled first."), frappe.PermissionError)
	# Rebuild all native identities at the new cutoff for the same item
	# selection. A new lot may have appeared since the original count.
	codes = sorted({row.item_code for row in doc.get("items")}) if basis in (BATCH_BASIS, SERIAL_BASIS) else [
		row.item_code for row in doc.get("items")
	]
	replacement = frappe.get_doc({
		"doctype": COUNT, "count_basis": basis, "company": doc.company, "branch": doc.branch,
		"warehouse": doc.warehouse, "as_at_date": nowdate(),
		"items": [{"item_code": code, "counted": 0, "physical_qty": 0} for code in codes],
	})
	if basis in (BATCH_BASIS, SERIAL_BASIS):
		from retailedge.stock_count_batch_access import batch_capture_context
		from retailedge.stock_count_serial_access import serial_capture_context

		# Scope the native insertion to the replacement only.
		context = serial_capture_context if basis == SERIAL_BASIS else batch_capture_context
		with context():
			replacement.insert()
		if not frappe.has_permission(COUNT, "read", doc=replacement, ignore_share_permissions=True):
			frappe.throw(_("You do not have permission to view the replacement count."), frappe.PermissionError)
	else:
		replacement.insert()
	_insert_closure(doc, reason, basis=basis, replacement=replacement)
	return replacement
