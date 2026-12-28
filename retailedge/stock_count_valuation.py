"""Restricted monetary evidence for approved physical counts."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt

from retailedge.stock_count_access import COUNT, COUNT_VALUATION, can_view_valuation


def calculate_valuation(doc, snapshot: dict, *, currency_precision: int) -> dict:
	if not snapshot.get("show_costs"):
		frappe.throw(_("You do not have permission to review stock valuation."), frappe.PermissionError)
	sources = {row["item_code"]: row for row in snapshot["items"]}
	shortage = excess = 0.0
	available = True
	items = []
	for row in doc.get("items") or []:
		source = sources[row.item_code]
		if flt(row.system_qty, 9) != flt(source["system_qty"], 9):
			frappe.throw(_("Stock quantity changed. Review the count again."))
		rate = source.get("valuation_rate")
		variance = row.variance_qty
		value = None
		if variance and (rate is None or rate <= 0):
			available = False
		elif rate is not None:
			value = flt(variance * rate, currency_precision)
			shortage += max(0, -value)
			excess += max(0, value)
		items.append({"item_code": row.item_code, "valuation_rate": rate, "variance_value": value})
	return {
		"cost_available": int(available),
		"shortage_value": flt(shortage, currency_precision) if available else None,
		"excess_value": flt(excess, currency_precision) if available else None,
		"net_variance_value": flt(excess - shortage, currency_precision) if available else None,
		"items": items,
	}


def persist_approved_valuation(doc, valuation: dict) -> None:
	if not valuation or cint(doc.docstatus) != 1 or not can_view_valuation(frappe.session.user):
		frappe.throw(_("Stock Count valuation cannot be recorded."), frappe.PermissionError)
	if doc.approved_by != frappe.session.user or not doc.approved_on:
		frappe.throw(_("Stock Count must be approved before recording its valuation."))
	# The approved parent governs evidence creation; no user-editable monetary record.
	frappe.get_doc({
		"doctype": COUNT_VALUATION, "stock_count": doc.name, "currency": doc.currency,
		"approved_by": doc.approved_by, "approved_on": doc.approved_on,
		"ledger_fingerprint": doc.ledger_fingerprint,
		"items_json": frappe.as_json(valuation["items"]),
		**{key: valuation[key] for key in ("cost_available", "shortage_value", "excess_value", "net_variance_value")},
	}).insert(ignore_permissions=True)


@frappe.whitelist()
def get_approved_valuation(stock_count: str) -> dict:
	if not can_view_valuation(frappe.session.user):
		frappe.throw(_("You do not have permission to view stock valuation."), frappe.PermissionError)
	doc = frappe.get_doc(COUNT, stock_count)
	if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	from retailedge.stock_count_access import BATCH_BASIS, SERIAL_BASIS, count_basis
	from retailedge.stock_count_batch_access import can_review_batch_counts

	if count_basis(doc) == SERIAL_BASIS:
		from retailedge.stock_count_serial_access import can_review_serial_counts

		if not can_review_serial_counts(frappe.session.user):
			frappe.throw(_("You do not have permission to view serial valuation."), frappe.PermissionError)
	if count_basis(doc) == BATCH_BASIS and not can_review_batch_counts(frappe.session.user):
		frappe.throw(_("You do not have permission to view batch valuation."), frappe.PermissionError)
	if cint(doc.docstatus) != 1:
		frappe.throw(_("Stock Count has not been approved."))
	evidence = frappe.db.get_value(
		COUNT_VALUATION, {"stock_count": doc.name},
		["currency", "cost_available", "shortage_value", "excess_value", "net_variance_value",
		 "items_json", "ledger_fingerprint"], as_dict=True,
	)
	if not evidence or evidence.ledger_fingerprint != doc.ledger_fingerprint:
		frappe.throw(_("Approved stock valuation evidence is unavailable."))
	available = bool(evidence.cost_available)
	return {
		"currency": evidence.currency, "cost_available": available,
		"shortage_value": evidence.shortage_value if available else None,
		"excess_value": evidence.excess_value if available else None,
		"net_variance_value": evidence.net_variance_value if available else None,
		"items": frappe.parse_json(evidence.items_json),
	}
