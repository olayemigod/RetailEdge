"""Historical native serial-specific valuation for independent count review."""
from __future__ import annotations

import math
from collections import defaultdict

import frappe
from erpnext.stock.serial_batch_bundle import SerialNoValuation
from frappe import _
from frappe.utils import cint, flt, get_datetime

from retailedge.stock_count_access import COUNT, COUNT_VALUATION, SERIAL_BASIS, count_basis
from retailedge.stock_count_movement_guard import assert_unchanged
from retailedge.stock_count_serial_access import can_review_serial_counts
from retailedge.stock_count_serial_baseline import read_serial_count_baseline
from retailedge.stock_count_serial_capture import identity
from retailedge.stock_count_serial_guard import read_serial_ledger_guard


def read_frozen_serial_snapshot(doc):
	snapshot = read_serial_count_baseline(
		company=doc.company, branch=doc.branch, warehouse=doc.warehouse,
		as_at_date=doc.as_at_date, frozen_cutoff=doc.baseline_cutoff,
		item_codes=sorted({row.item_code for row in doc.get("items") or []}),
	)
	guard = read_serial_ledger_guard(snapshot)
	assert_unchanged(doc.ledger_fingerprint, guard)
	return snapshot, guard


def _native_serial_rates(doc, item, cutoff, serials):
	# Never mislabel a pooled item-level rate as the cost of a serial.
	if not cint(frappe.db.get_value("Item", item, "use_serial_no_wise_valuation")):
		return {}
	sle = frappe._dict(item_code=item, warehouse=doc.warehouse, company=doc.company,
		posting_date=cutoff.date(), posting_time=cutoff.time(), posting_datetime=cutoff,
		actual_qty=-len(serials), qty=-len(serials), serial_nos=serials)
	engine = SerialNoValuation(sle=sle, warehouse=doc.warehouse, item_code=item)
	# The native legacy fallback may use today's Serial No.purchase_rate.
	# It is not a proven historical cost for this frozen count.
	legacy = set(engine.old_serial_nos)
	precision = frappe.get_precision("Stock Reconciliation Item", "valuation_rate", currency=doc.currency)
	rates = {}
	for serial in serials:
		rate = engine.serial_no_incoming_rate.get(serial)
		if serial not in legacy and rate is not None and math.isfinite(rate) and rate > 0:
			rounded = flt(rate, precision)
			if rounded > 0:
				rates[serial] = rounded
	return rates


def calculate_serial_valuation(doc):
	if count_basis(doc) != SERIAL_BASIS or not can_review_serial_counts(frappe.session.user):
		frappe.throw(_("You do not have permission to review serial valuation."), frappe.PermissionError)
	if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	snapshot, guard = read_frozen_serial_snapshot(doc)
	sources = {(item["item_code"], row["serial_no"], row["batch_no"]): row["system_qty"]
		for item in snapshot["items"] for row in item["serials"]}
	rows = doc.get("items") or []
	keys = [identity(row) for row in rows]
	if not rows or len(keys) != len(set(keys)) or set(keys) != set(sources):
		frappe.throw(_("The saved serial identities no longer match the stock balance."))
	precision_doc = frappe.new_doc(COUNT_VALUATION)
	precision_doc.currency = doc.currency
	precision = precision_doc.precision("net_variance_value")
	cutoff = get_datetime(snapshot["cutoff"])
	groups = defaultdict(list)
	for row in rows:
		if (
			not cint(row.counted) or row.system_qty != 1 or sources[identity(row)] != 1
			or row.physical_qty not in (0, 1) or row.variance_qty != row.physical_qty - 1
		):
			frappe.throw(_("Complete the saved serial presence before reviewing valuation."))
		groups[row.item_code].append(row.serial_no)
	# The cost of retained serials is needed for a native draft's rate
	# parity. Balanced item groups need no native monetary lookup at all.
	affected = {row.item_code for row in rows if row.variance_qty}
	rates = {item: _native_serial_rates(doc, item, cutoff, serials) if item in affected else {}
		for item, serials in sorted(groups.items())}
	available = True
	shortage = 0.0
	items = []
	for row in rows:
		rate = rates[row.item_code].get(row.serial_no)
		value = 0.0
		if row.variance_qty:
			if rate is None:
				available = False
				value = None
			else:
				value = flt(-rate, precision)
				shortage -= value
		items.append({"item_code": row.item_code, "serial_no": row.serial_no,
			"batch_no": row.batch_no or "", "valuation_rate": rate, "variance_value": value})
	confirmed, current = read_frozen_serial_snapshot(doc)
	if confirmed != snapshot:
		frappe.throw(_("Stock changed while reviewing this count."))
	assert_unchanged(guard["fingerprint"], current)
	return {
		"cost_available": int(available), "items": items,
		"shortage_value": flt(shortage, precision) if available else None,
		"excess_value": 0.0 if available else None,
		"net_variance_value": flt(-shortage, precision) if available else None,
	}
