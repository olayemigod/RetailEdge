"""Native batch-wise cost review at the exact frozen count cutoff.

No item-average fallback, stock posting, or public rate endpoint.
"""
from __future__ import annotations

import math

import frappe
from erpnext.stock.serial_batch_bundle import BatchNoValuation
from frappe import _
from frappe.utils import cint, flt, get_datetime

from retailedge.stock_count_access import BATCH_BASIS, COUNT, COUNT_VALUATION, count_basis
from retailedge.stock_count_batch_baseline import read_batch_count_baseline
from retailedge.stock_count_batch_guard import read_batch_ledger_guard
from retailedge.stock_count_batch_access import can_review_batch_counts
from retailedge.stock_count_movement_guard import assert_unchanged


def read_frozen_batch_snapshot(doc):
	snapshot = read_batch_count_baseline(
		company=doc.company, branch=doc.branch, warehouse=doc.warehouse,
		as_at_date=doc.as_at_date, frozen_cutoff=doc.baseline_cutoff,
		item_codes=sorted({row.item_code for row in doc.get("items") or []}),
	)
	guard = read_batch_ledger_guard(snapshot)
	assert_unchanged(doc.ledger_fingerprint, guard)
	return snapshot, guard


def _native_batch_rate(doc, row, cutoff, quantity):
	# Native ERPNext can intentionally use item-level valuation for some
	# batches. Do not represent that as a verified lot-specific cost.
	if not quantity or not cint(frappe.db.get_value("Batch", row.batch_no, "use_batchwise_valuation")):
		return None
	if cint(frappe.get_single_value("Stock Settings", "do_not_use_batchwise_valuation")):
		return None
	sle = frappe._dict(
		item_code=row.item_code, warehouse=doc.warehouse, company=doc.company,
		posting_date=cutoff.date(), posting_time=cutoff.time(), posting_datetime=cutoff,
		actual_qty=-quantity, qty=-quantity, batch_no=row.batch_no,
	)
	sle.batch_nos = {row.batch_no: frappe._dict(qty=-quantity)}
	# Same native engine used by ERPNext _get_incoming_rate for a batch
	# withdrawal; inspect the engine's quantity and rate, not its abs() rate.
	engine = BatchNoValuation(sle=sle, warehouse=doc.warehouse, item_code=row.item_code)
	if row.batch_no not in engine.batchwise_valuation_batches:
		return None
	precision = min(9, frappe.get_precision("Stock Ledger Entry", "actual_qty"))
	if flt(engine.available_qty.get(row.batch_no), precision) != flt(quantity, precision):
		frappe.throw(_("Batch valuation quantity does not match the saved stock balance."))
	rate = engine.batch_avg_rate.get(row.batch_no)
	if rate is None or not math.isfinite(rate) or rate <= 0:
		return None
	# Use the native reconciliation rate precision, so the approved cost
	# and the later native target use exactly the same monetary basis.
	precision = frappe.get_precision("Stock Reconciliation Item", "valuation_rate", currency=doc.currency)
	return flt(rate, precision) or None


def calculate_batch_valuation(doc):
	if count_basis(doc) != BATCH_BASIS or not can_review_batch_counts(frappe.session.user):
		frappe.throw(_("You do not have permission to review batch valuation."), frappe.PermissionError)
	if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	snapshot, guard = read_frozen_batch_snapshot(doc)
	sources = {(item["item_code"], batch["batch_no"]): batch["system_qty"]
		for item in snapshot["items"] for batch in item["batches"]}
	rows = doc.get("items") or []
	keys = [(row.item_code, row.batch_no) for row in rows]
	if not rows or len(keys) != len(set(keys)) or set(keys) != set(sources):
		frappe.throw(_("The saved batch identities no longer match the stock balance."))
	precision_doc = frappe.new_doc(COUNT_VALUATION)
	precision_doc.currency = doc.currency
	precision = precision_doc.precision("net_variance_value")
	cutoff = get_datetime(snapshot["cutoff"])
	shortage = excess = 0.0
	available = True
	items = []
	for row in rows:
		quantity = sources[(row.item_code, row.batch_no)]
		if not cint(row.counted) or flt(row.system_qty, 9) != flt(quantity, 9):
			frappe.throw(_("Complete the saved batch quantities before reviewing valuation."))
		if flt(row.physical_qty - quantity, 9) != flt(row.variance_qty, 9):
			frappe.throw(_("The saved batch difference does not match the physical quantity."))
		rate = _native_batch_rate(doc, row, cutoff, quantity) if row.variance_qty else None
		value = 0.0
		if row.variance_qty:
			if rate is None:
				available = False
				value = None
			else:
				# Mirror native Stock Reconciliation target minus current amount.
				value = flt(flt(row.physical_qty * rate, precision) - flt(quantity * rate, precision), precision)
				shortage += max(0, -value)
				excess += max(0, value)
		items.append({"item_code": row.item_code, "batch_no": row.batch_no,
			"valuation_rate": rate, "variance_value": value})
	confirmed, new_guard = read_frozen_batch_snapshot(doc)
	if confirmed != snapshot:
		frappe.throw(_("Stock changed while reviewing this count."))
	assert_unchanged(guard["fingerprint"], new_guard)
	return {
		"cost_available": int(available), "items": items,
		"shortage_value": flt(shortage, precision) if available else None,
		"excess_value": flt(excess, precision) if available else None,
		"net_variance_value": flt(excess - shortage, precision) if available else None,
	}
