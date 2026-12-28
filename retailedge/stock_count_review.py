"""Approve an exact saved count through the native submit lifecycle; no stock posting."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime

from retailedge.stock_count_access import COUNT, can_view_valuation, count_basis

_HEADER_INPUTS = ("company", "branch", "warehouse", "as_at_date", "notes", "evidence", "evidence_sha256", "currency")
_ROW_INPUTS = (
	"name", "item_code", "batch_no", "serial_no", "item_name", "stock_uom", "counted", "reason", "counted_by", "counted_on",
)


def _comparable(value):
	return "" if value is None else str(value)


def _row_inputs(doc):
	return [
		(
			*(_comparable(row.get(field)) for field in _ROW_INPUTS),
			*(flt(row.get(field)) for field in ("physical_qty", "system_qty", "variance_qty")),
		)
		for row in doc.get("items") or []
	]


def approve_saved_count(doc, previous, *, valuation_available: bool):
	"""Require saved, complete evidence, a distinct authorized reviewer and a stable ledger."""
	if not previous or cint(previous.get("docstatus")) or previous.get("count_status") != "Ready for Review":
		frappe.throw(_("Save a completed Stock Count before approving it."))
	if not can_view_valuation(frappe.session.user) or not frappe.has_permission(COUNT, "submit", doc=previous, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to approve this Stock Count."), frappe.PermissionError)
	if count_basis(doc) != count_basis(previous) or any(
		_comparable(doc.get(field)) != _comparable(previous.get(field)) for field in _HEADER_INPUTS
	):
		frappe.throw(_("Save the changes and review the updated Stock Count before approving."))
	if (
		not previous.get("ledger_fingerprint")
		or not previous.get("baseline_cutoff")
		or not doc.get("baseline_cutoff")
		or doc.get("ledger_fingerprint") != previous.get("ledger_fingerprint")
		or get_datetime(doc.get("baseline_cutoff")) != get_datetime(previous.get("baseline_cutoff"))
		or _row_inputs(doc) != _row_inputs(previous)
		or cint(doc.get("later_movements")) != cint(previous.get("later_movements"))
	):
		frappe.throw(_("Stock Count evidence changed. Save and review it before approving."))
	rows = doc.get("items") or []
	if not rows or any(not cint(row.counted) or not row.counted_by or not row.counted_on for row in rows):
		frappe.throw(_("Complete all physical quantities before approving."))
	if any(row.counted_by == frappe.session.user for row in rows):
		frappe.throw(_("A different authorized reviewer must approve this Stock Count."), frappe.PermissionError)
	differences = [row for row in rows if row.variance_qty]
	if any(not str(row.reason or "").strip() for row in differences):
		frappe.throw(_("Enter a reason for every stock difference before approving."))
	if not differences:
		doc.count_status = "Balanced"
	elif cint(doc.later_movements):
		doc.count_status = "Movement Review Required"
	elif not valuation_available:
		doc.count_status = "Valuation Review Required"
	else:
		doc.count_status = "Awaiting Reconciliation"
	doc.approved_by = frappe.session.user
	doc.approved_on = now_datetime()
