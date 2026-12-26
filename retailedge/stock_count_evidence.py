"""Server-derived draft evidence; no stock or GL mutation."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import flt

from retailedge.stock_count_baseline import read_count_baseline


def _decimal(value) -> Decimal:
	try:
		if isinstance(value, bool):
			raise ValueError
		number = Decimal(str(value))
		if not number.is_finite():
			raise ValueError
		return number
	except (InvalidOperation, TypeError, ValueError):
		frappe.throw(_("Enter a valid physical quantity."))


def _precision(doc, fieldname, fallback):
	precision = getattr(doc, "precision", None)
	return precision(fieldname) if callable(precision) else fallback


def apply_draft_evidence(doc, *, snapshot=None):
	"""Refresh a draft preview at the server cutoff, never trust derived fields.

	The caller may supply an internally authorized frozen snapshot. Submission stays
	disabled until movement/reposting checks and approval are implemented.
	"""
	rows = doc.get("items") or []
	if snapshot is None:
		snapshot = read_count_baseline(
			company=doc.company, branch=doc.branch, warehouse=doc.warehouse,
			as_at_date=doc.as_at_date, item_codes=[row.item_code for row in rows],
		)
	doc.baseline_cutoff = snapshot["cutoff"]
	doc.currency = frappe.db.get_value("Company", doc.company, "default_currency")
	sources = {row["item_code"]: row for row in snapshot["items"]}
	counted_items = variance_items = 0
	shortage = excess = 0.0
	cost_available = bool(snapshot["show_costs"])
	amount_precision = _precision(doc, "net_variance_value", 2)
	for row in rows:
		source = sources[row.item_code]
		if row.get("counted") not in (0, 1, None, "0", "1"):
			frappe.throw(_("Select whether the item has been counted."))
		counted = row.get("counted") in (1, "1")
		raw_qty = row.get("physical_qty")
		if raw_qty in (None, "") and not counted:
			raw_qty = 0
		qty = _decimal(raw_qty)
		if qty < 0:
			frappe.throw(_("Physical quantity cannot be negative."))
		if not counted and qty:
			frappe.throw(_("Mark the item as counted before entering a quantity."))
		precision = _precision(row, "physical_qty", 9)
		if qty != Decimal(str(flt(qty, precision))):
			frappe.throw(_("Physical quantity exceeds the supported precision."))
		whole = frappe.db.get_value("UOM", source["stock_uom"], "must_be_whole_number")
		if whole and qty != qty.to_integral_value():
			frappe.throw(_("Physical quantity must be a whole number for {0}.").format(source["stock_uom"]))
		row.counted = int(counted)
		row.physical_qty = flt(qty, precision)
		row.item_name = source["item_name"]
		row.stock_uom = source["stock_uom"]
		row.system_qty = flt(source["system_qty"], precision)
		row.variance_qty = flt(row.physical_qty - row.system_qty, precision) if counted else 0
		row.valuation_rate = source.get("valuation_rate") if snapshot["show_costs"] else None
		row.variance_value = None
		if counted:
			counted_items += 1
			variance_items += int(bool(row.variance_qty))
			# A missing or zero rate on a discrepancy is not evidence of zero cost.
			if row.variance_qty and (row.valuation_rate is None or row.valuation_rate <= 0):
				cost_available = False
			elif row.valuation_rate is not None:
				row.variance_value = flt(row.variance_qty * row.valuation_rate, amount_precision)
				shortage += max(0, -row.variance_value)
				excess += max(0, row.variance_value)

	doc.items_counted = counted_items
	doc.variance_items = variance_items
	doc.cost_available = int(cost_available)
	doc.shortage_value = flt(shortage, amount_precision) if cost_available else None
	doc.excess_value = flt(excess, amount_precision) if cost_available else None
	doc.net_variance_value = flt(excess - shortage, amount_precision) if cost_available else None
	doc.count_status = "Ready for Review" if rows and counted_items == len(rows) else "Counting"
