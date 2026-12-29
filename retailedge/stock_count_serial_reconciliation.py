"""Native reconciliation draft for a strictly supported serial shortage.

The native legacy Stock Reconciliation row has one rate and replaces its
current serial set with its target set. Only partial, serial-only shortages
with homogeneous verified historical costs are eligible in this candidate.
Posting and cancellation require a separate native transaction gate.
"""
from __future__ import annotations

import math
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from frappe import _
from frappe.utils import cint, flt

from retailedge.stock_count_access import COUNT, SERIAL_BASIS, count_basis
from retailedge.stock_count_serial_access import can_review_serial_counts
from retailedge.stock_count_serial_capture import identity
from retailedge.stock_count_serial_valuation import calculate_serial_valuation, read_frozen_serial_snapshot

_SERIAL_HANDOFF = ContextVar("retailedge_serial_handoff", default=None)


def serial_handoff_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_serial_handoff_enabled", 0)))


def can_prepare_serial_handoff(user):
	return serial_handoff_enabled() and can_review_serial_counts(user)


@contextmanager
def serial_handoff_context(count_name, native_name):
	token = _SERIAL_HANDOFF.set((frappe.session.user, count_name, native_name))
	try:
		yield
	finally:
		_SERIAL_HANDOFF.reset(token)


def validate_new_serial_handoff(link):
	if (
		_SERIAL_HANDOFF.get() != (frappe.session.user, link.stock_count, link.stock_reconciliation)
		or link.created_by != frappe.session.user or not can_prepare_serial_handoff(frappe.session.user)
	):
		frappe.throw(_("Prepare the reconciliation through the Stock Count workspace."), frappe.PermissionError)


def serial_draft_targets(count, valuation):
	"""Return exact native row targets, or None for unsupported adjustments.

	Reject the whole adjustment if one affected item cannot be represented
	without replacing unrelated stock or altering retained serial costs.
	"""
	if (
		count_basis(count) != SERIAL_BASIS or cint(count.docstatus) != 1
		or count.count_status != "Awaiting Reconciliation" or not valuation
		or not valuation.get("cost_available") or cint(count.later_movements)
	):
		return None
	rows = count.get("items") or []
	cost_rows = valuation.get("items") or []
	keys = [identity(row) for row in rows]
	costs = {identity(row): row for row in cost_rows}
	if not keys or len(set(keys)) != len(keys) or len(costs) != len(cost_rows) or set(costs) != set(keys):
		return None
	groups = defaultdict(list)
	for row in rows:
		if (
			not row.serial_no or not cint(row.counted) or row.system_qty != 1
			or row.physical_qty not in (0, 1) or row.variance_qty != row.physical_qty - 1
		):
			return None
		groups[row.item_code].append(row)
	# Verify aggregate approved difference exactly rather than trusting the
	# caller to supply an average cost or partial identity set.
	precision_doc = frappe.new_doc("RetailEdge Stock Count Valuation")
	precision_doc.currency = count.currency
	precision = precision_doc.precision("net_variance_value")
	total = 0.0
	targets = []
	for code, group in sorted(groups.items()):
		if not any(row.variance_qty for row in group):
			continue
		if any(row.batch_no for row in group):
			return None
		retained = sorted(row.serial_no for row in group if row.physical_qty == 1)
		# Native legacy validation requires a nonempty target serial list;
		# a full depletion needs a separately verified native representation.
		if not retained:
			return None
		rates = [costs[identity(row)].get("valuation_rate") for row in group]
		if any(not isinstance(rate, (int, float)) or isinstance(rate, bool)
			or not math.isfinite(rate) or rate <= 0 for rate in rates):
			return None
		if len(set(rates)) != 1:
			return None
		rate = rates[0]
		for row in group:
			value = costs[identity(row)].get("variance_value")
			expected = flt(row.variance_qty * rate, precision)
			if value is None or flt(value, precision) != expected:
				return None
			total += expected
		targets.append({
			"item_code": code, "warehouse": count.warehouse,
			"qty": len(retained), "system_qty": len(group), "valuation_rate": rate,
			"serial_no": "\n".join(retained), "current_serials": sorted(row.serial_no for row in group),
			"use_serial_batch_fields": 1,
		})
	if not targets or valuation.get("net_variance_value") is None or flt(total, precision) != flt(valuation["net_variance_value"], precision):
		return None
	return targets


def approved_serial_rows(count, valuation):
	targets = serial_draft_targets(count, valuation)
	if not targets:
		frappe.throw(_("This serial count requires reconciliation review before an adjustment can be prepared."))
	return targets


def verify_current_serial_evidence(count, valuation):
	_snapshot, guard = read_frozen_serial_snapshot(count)
	if guard["later_movements"]:
		frappe.throw(_("Stock moved after the count. Record a new count before reconciling."))
	actual = calculate_serial_valuation(count)
	for key in ("cost_available", "shortage_value", "excess_value", "net_variance_value", "items"):
		if actual[key] != valuation[key]:
			frappe.throw(_("Serial valuation changed. Record a new count before reconciling."))


def assert_native_serial_payload(doc, count, expected, valuation, *, posted=False):
	if (
		doc.company != count.company or doc.purpose != "Stock Reconciliation"
		or doc.get("retailedge_branch") != count.branch or doc.get("amended_from")
		or doc.get("set_warehouse") != count.warehouse
	):
		frappe.throw(_("The reconciliation must retain the approved count's company and branch."))
	rows = doc.get("items") or []
	by_item = {row.item_code: row for row in rows}
	if len(rows) != len(expected) or set(by_item) != {row["item_code"] for row in expected}:
		frappe.throw(_("Reconciliation items must match the approved serial differences."))
	for source in expected:
		row = by_item[source["item_code"]]
		precision = row.precision("valuation_rate")
		if (
			row.warehouse != source["warehouse"] or row.qty != source["qty"]
			or row.current_qty != source["system_qty"]
			or (not posted and (
				sorted(get_serial_nos(row.serial_no)) != get_serial_nos(source["serial_no"])
				or sorted(get_serial_nos(row.current_serial_no)) != source["current_serials"]
			))
			or (posted and (
				(row.serial_no and sorted(get_serial_nos(row.serial_no)) != get_serial_nos(source["serial_no"]))
				or (row.current_serial_no and sorted(get_serial_nos(row.current_serial_no)) != source["current_serials"])
				or not row.serial_and_batch_bundle or not row.current_serial_and_batch_bundle
			))
			or row.valuation_rate is None or row.current_valuation_rate is None
			or flt(row.valuation_rate, precision) != flt(source["valuation_rate"], precision)
			or flt(row.current_valuation_rate, precision) != flt(source["valuation_rate"], precision)
			or not cint(row.use_serial_batch_fields)
			or any(row.get(field) for field in ("batch_no", "reconcile_all_serial_batch", "allow_zero_valuation_rate"))
			or (not posted and (row.serial_and_batch_bundle or row.current_serial_and_batch_bundle))
		):
			frappe.throw(_("Reconciliation serial identities, quantities and costs must match the approved count."))
	precision = doc.precision("difference_amount")
	if flt(doc.difference_amount, precision) != flt(valuation["net_variance_value"], precision):
		frappe.throw(_("The reconciliation value does not match the approved Stock Count."))
