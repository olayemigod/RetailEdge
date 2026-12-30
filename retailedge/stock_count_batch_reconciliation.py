"""Exact batch-level approved targets for native reconciliation drafts.

Native ERPNext is the sole stock/GL authority. Posting uses a separately
disabled transaction gate and native lifecycle postcondition checks.
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.utils import cint, flt

from retailedge.stock_count_access import COUNT, BATCH_BASIS, SERIAL_BASIS, count_basis
from retailedge.stock_count_batch_access import can_review_batch_counts
from retailedge.stock_count_batch_valuation import calculate_batch_valuation, read_frozen_batch_snapshot

_HANDOFF = ContextVar("retailedge_batch_handoff", default=None)


def batch_handoff_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_batch_handoff_enabled", 0)))


def can_prepare_batch_handoff(user):
	return batch_handoff_enabled() and can_review_batch_counts(user)


@contextmanager
def batch_handoff_context(count_name, native_name):
	token = _HANDOFF.set((frappe.session.user, count_name, native_name))
	try:
		yield
	finally:
		_HANDOFF.reset(token)


def validate_new_batch_handoff(link):
	basis = frappe.db.get_value(COUNT, link.stock_count, "count_basis")
	if basis == SERIAL_BASIS:
		from retailedge.stock_count_serial_reconciliation import validate_new_serial_handoff

		validate_new_serial_handoff(link)
		return
	if basis != BATCH_BASIS:
		return
	if (
		_HANDOFF.get() != (frappe.session.user, link.stock_count, link.stock_reconciliation)
		or link.created_by != frappe.session.user or not can_prepare_batch_handoff(frappe.session.user)
	):
		frappe.throw(_("Prepare the reconciliation through the Stock Count workspace."), frappe.PermissionError)


def approved_batch_rows(count, valuation):
	if count_basis(count) != BATCH_BASIS or cint(count.docstatus) != 1 or count.count_status != "Awaiting Reconciliation":
		frappe.throw(_("Only approved counts awaiting reconciliation can create an adjustment."))
	if not valuation.get("cost_available") or cint(count.later_movements):
		frappe.throw(_("Review stock movements and valuation before reconciling."))
	rows = count.get("items") or []
	cost_rows = valuation.get("items") or []
	keys = [(row.item_code, row.batch_no) for row in rows]
	rates = {(row.get("item_code"), row.get("batch_no")): row for row in cost_rows}
	if not rows or len(set(keys)) != len(keys) or len(rates) != len(cost_rows) or set(keys) != set(rates):
		frappe.throw(_("Approved batch identities could not be verified."))
	targets = []
	for row in rows:
		if not cint(row.counted) or not row.batch_no:
			frappe.throw(_("Complete the physical count before reconciling."))
		if not flt(row.variance_qty, 9):
			continue
		rate = rates[(row.item_code, row.batch_no)].get("valuation_rate")
		if not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0 or row.system_qty <= 0:
			frappe.throw(_("Review the batch valuation before reconciling."))
		targets.append({
			"item_code": row.item_code, "batch_no": row.batch_no, "warehouse": count.warehouse,
			"qty": row.physical_qty, "system_qty": row.system_qty, "valuation_rate": rate,
			"use_serial_batch_fields": 1,
		})
	if not targets:
		frappe.throw(_("The approved count has no valid batch differences."))
	return targets


def verify_current_batch_evidence(count, valuation):
	# Recalculate using the native valuation engine, not a stored rate alone.
	# The historical guard includes all later/cancelled movement and bundle
	# changes. This is still a read-snapshot check, not a posting lock.
	_snapshot, guard = read_frozen_batch_snapshot(count)
	if guard["later_movements"]:
		frappe.throw(_("Stock moved after the count. Record a new count before reconciling."))
	actual = calculate_batch_valuation(count)
	for key in ("cost_available", "shortage_value", "excess_value", "net_variance_value", "items"):
		if actual[key] != valuation[key]:
			frappe.throw(_("Batch valuation changed. Record a new count before reconciling."))


def assert_native_batch_payload(doc, count, expected, valuation, *, posted=False):
	if (
		doc.company != count.company or doc.purpose != "Stock Reconciliation"
		or doc.get("retailedge_branch") != count.branch or doc.get("amended_from")
		or doc.get("set_warehouse") != count.warehouse
	):
		frappe.throw(_("The reconciliation must retain the approved count's company and branch."))
	rows = doc.get("items") or []
	by_key = {(row.item_code, row.batch_no): row for row in rows}
	if len(rows) != len(expected) or set(by_key) != {(row["item_code"], row["batch_no"]) for row in expected}:
		frappe.throw(_("Reconciliation batches must match the approved stock differences."))
	for source in expected:
		row = by_key[(source["item_code"], source["batch_no"])]
		precision = row.precision("valuation_rate")
		if (
			row.warehouse != source["warehouse"] or row.qty is None
			or flt(row.qty, 9) != flt(source["qty"], 9)
			or row.current_qty is None or flt(row.current_qty, 9) != flt(source["system_qty"], 9)
			or row.valuation_rate is None or row.current_valuation_rate is None
			or flt(row.valuation_rate, precision) != flt(source["valuation_rate"], precision)
			or flt(row.current_valuation_rate, precision) != flt(source["valuation_rate"], precision)
			or not cint(row.use_serial_batch_fields)
			or any(row.get(field) for field in (
				"serial_no", "current_serial_no", "reconcile_all_serial_batch", "allow_zero_valuation_rate",
			))
			or (not posted and (row.serial_and_batch_bundle or row.current_serial_and_batch_bundle))
			or (posted and (not row.current_serial_and_batch_bundle
				or bool(row.serial_and_batch_bundle) != bool(source["qty"])))
		):
			frappe.throw(_("Reconciliation batch quantities and valuation must match the approved Stock Count."))
	precision = doc.precision("difference_amount")
	if flt(doc.difference_amount, precision) != flt(valuation["net_variance_value"], precision):
		frappe.throw(_("The reconciliation value does not match the approved Stock Count."))
