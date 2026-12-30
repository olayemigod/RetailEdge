"""Native reconciliation draft for a strictly supported serial shortage.

Native Stock Reconciliation replaces the current serial set with its target.
Partial shortages use native legacy fields; a completely missing item uses the
native reconcile-all outward bundle, with no incoming bundle. Both require
verified individual historical costs. Retained serials must share one rate
because the native inward row applies one rate. Combined serial/batch stock
uses native full-scope outward and exact retained-identity inward bundles.
Posting and cancellation require a separate native transaction gate.
"""
from __future__ import annotations

import math
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.utils import get_combine_datetime
from frappe import _
from frappe.utils import cint, flt, get_datetime

from retailedge.stock_count_access import COUNT, SERIAL_BASIS, count_basis
from retailedge.stock_count_batch_guard import _BUNDLE_FIELDS, _ENTRY_FIELDS, _lock_range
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
	rate_precision = frappe.get_precision("Stock Reconciliation Item", "valuation_rate", currency=count.currency)
	total = 0.0
	targets = []
	for code, group in sorted(groups.items()):
		if not any(row.variance_qty for row in group):
			continue
		retained = sorted(row.serial_no for row in group if row.physical_qty == 1)
		mixed = any(row.batch_no for row in group)
		if mixed and not all(row.batch_no for row in group):
			return None
		rates = [costs[identity(row)].get("valuation_rate") for row in group]
		if any(not isinstance(rate, (int, float)) or isinstance(rate, bool)
			or not math.isfinite(rate) or rate <= 0 for rate in rates):
			return None
		serial_rates = {row.serial_no: rate for row, rate in zip(group, rates)}
		if len(serial_rates) != len(group):
			return None
		retained_rates = {serial_rates[serial] for serial in retained}
		if len(retained_rates) > 1:
			return None
		current_rate = flt(math.fsum(rates) / len(group), rate_precision)
		# The native row represents current value by quantity times average.
		# Reject an average that cannot reproduce the individual approved costs
		# at currency precision; it is not an alternative valuation source.
		if flt(current_rate * len(group), precision) != flt(math.fsum(rates), precision):
			return None
		rate = next(iter(retained_rates)) if retained else current_rate
		item_difference = 0.0
		for row in group:
			value = costs[identity(row)].get("variance_value")
			expected = flt(row.variance_qty * serial_rates[row.serial_no], precision)
			if value is None or flt(value, precision) != expected:
				return None
			item_difference += expected
		if flt(len(retained) * rate - len(group) * current_rate, precision) != flt(item_difference, precision):
			return None
		total += item_difference
		targets.append({
			"item_code": code, "warehouse": count.warehouse,
			"qty": len(retained), "system_qty": len(group), "valuation_rate": rate,
			"current_valuation_rate": current_rate, "serial_rates": serial_rates,
			**({"serial_batches": {row.serial_no: row.batch_no for row in group}} if mixed else {}),
			"serial_no": "\n".join(retained), "current_serials": sorted(row.serial_no for row in group),
			# Native supports zeroing an entire tracked item only in bundle
			# mode. The approved evidence covers every identity in this scope.
			"use_serial_batch_fields": int(bool(retained) and not mixed),
			"reconcile_all_serial_batch": int(not retained or mixed),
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


def can_create_retained_serial_bundles(targets, user=None):
	"""Match the action to native bundle create/write authority before insertion."""
	if not any(source.get("serial_batches") and source["qty"] for source in targets):
		return True
	return all(frappe.has_permission("Serial and Batch Bundle", action,
		user=user or frappe.session.user, ignore_share_permissions=True)
		for action in ("create", "write"))


def create_retained_serial_bundle(doc, source):
	"""Native draft only, with ordinary Bundle create permission and exact identities."""
	if not source.get("serial_batches") or not source["qty"]:
		return None
	if not can_create_retained_serial_bundles([source]):
		frappe.throw(_("You do not have permission to prepare the retained serial stock."), frappe.PermissionError)
	bundle = frappe.get_doc({
		"doctype": "Serial and Batch Bundle", "company": doc.company,
		"item_code": source["item_code"], "warehouse": source["warehouse"],
		"posting_datetime": get_combine_datetime(doc.posting_date, doc.posting_time),
		"voucher_type": doc.doctype, "type_of_transaction": "Inward",
		"has_serial_no": 1, "has_batch_no": 1,
		"entries": [{"serial_no": serial, "batch_no": source["serial_batches"][serial],
			"qty": 1, "warehouse": source["warehouse"]}
			for serial in get_serial_nos(source["serial_no"])],
	})
	bundle.insert()
	return bundle.name


def _assert_draft_bundle(doc, row, source, *, locked, inward=False):
	"""Verify exact native draft movement scope, identities, rates and direction."""
	name = row.serial_and_batch_bundle if inward else row.current_serial_and_batch_bundle
	direction = "Inward" if inward else "Outward"
	sign = 1 if inward else -1
	expected_serials = get_serial_nos(source["serial_no"]) if inward else source["current_serials"]
	expected_rate = source["valuation_rate"] if inward else source["current_valuation_rate"]
	if not name:
		frappe.throw(_("The reconciliation is missing the expected serial stock."))
	if locked:
		parents = _lock_range("Serial and Batch Bundle", ("name",), (name,), _BUNDLE_FIELDS)
		entries = _lock_range("Serial and Batch Entry", ("parent",), (name,), _ENTRY_FIELDS + ("docstatus",))
	else:
		bundle = frappe.get_doc("Serial and Batch Bundle", name)
		parents, entries = [bundle], bundle.get("entries")
	stamp = get_combine_datetime(doc.posting_date, doc.posting_time)
	if len(parents) != 1:
		frappe.throw(_("The reconciliation is missing the expected serial stock."))
	bundle = parents[0]
	scope = {"company": doc.company, "item_code": row.item_code, "warehouse": row.warehouse,
		"voucher_type": doc.doctype, "voucher_no": doc.name, "voucher_detail_no": row.name}
	precision = row.precision("valuation_rate")
	if (
		bundle.name != name or cint(bundle.docstatus) != 0 or cint(bundle.is_cancelled)
		or not cint(bundle.has_serial_no) or bool(cint(bundle.has_batch_no)) != bool(source.get("serial_batches"))
		or bundle.type_of_transaction != direction or bundle.total_qty != sign * len(expected_serials)
		or not bundle.posting_datetime or get_datetime(bundle.posting_datetime) != stamp
		or any(bundle.get(field) != value for field, value in scope.items())
		or bundle.avg_rate is None or flt(bundle.avg_rate, precision) != flt(expected_rate, precision)
	):
		frappe.throw(_("The reconciliation bundles must match the approved serial stock."))
	serials = set()
	for entry in entries:
		if (
			entry.parent != name or entry.parenttype != "Serial and Batch Bundle" or entry.parentfield != "entries"
			or cint(entry.docstatus) != 0 or cint(entry.is_cancelled)
			or not entry.serial_no or entry.serial_no in serials
			or (entry.batch_no or "") != source.get("serial_batches", {}).get(entry.serial_no, "")
			or entry.qty != sign or entry.type_of_transaction != direction
			or not entry.posting_datetime or get_datetime(entry.posting_datetime) != stamp
			or any(entry.get(field) != scope[field] for field in ("item_code", "warehouse", "voucher_type"))
			or any((locked or entry.get(field)) and entry.get(field) != scope[field]
				for field in ("voucher_no", "voucher_detail_no"))
			or entry.serial_no not in source["serial_rates"]
			or entry.incoming_rate is None
			or flt(entry.incoming_rate, precision) != flt(source["serial_rates"][entry.serial_no], precision)
		):
			frappe.throw(_("The reconciliation bundles must match the approved serial stock."))
		serials.add(entry.serial_no)
	if serials != set(expected_serials):
		frappe.throw(_("The reconciliation bundles must match the approved serial stock."))


def assert_native_serial_payload(doc, count, expected, valuation, *, posted=False, locked=False):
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
		zero = source["qty"] == 0
		bundle_mode = bool(source["reconcile_all_serial_batch"])
		if (
			row.warehouse != source["warehouse"] or row.qty != source["qty"]
			or row.current_qty != source["system_qty"]
			or row.valuation_rate is None or row.current_valuation_rate is None
			or flt(row.valuation_rate, precision) != flt(source["valuation_rate"], precision)
			or flt(row.current_valuation_rate, precision) != flt(source["current_valuation_rate"], precision)
			or cint(row.use_serial_batch_fields) != source["use_serial_batch_fields"]
			or cint(row.reconcile_all_serial_batch) != source["reconcile_all_serial_batch"]
			or any(row.get(field) for field in ("batch_no", "allow_zero_valuation_rate"))
			or (row.serial_no and sorted(get_serial_nos(row.serial_no)) != get_serial_nos(source["serial_no"]))
			or (row.current_serial_no and sorted(get_serial_nos(row.current_serial_no)) != source["current_serials"])
			or (zero and (row.serial_no or row.serial_and_batch_bundle or not row.current_serial_and_batch_bundle))
			or (not zero and (
				((posted or bundle_mode) and (not row.serial_and_batch_bundle or not row.current_serial_and_batch_bundle))
				or (not posted and not bundle_mode and (
					sorted(get_serial_nos(row.serial_no)) != get_serial_nos(source["serial_no"])
					or sorted(get_serial_nos(row.current_serial_no)) != source["current_serials"]
					or row.serial_and_batch_bundle or row.current_serial_and_batch_bundle
				))
				or (not posted and bundle_mode and (row.serial_no or row.current_serial_no))
				or (row.serial_and_batch_bundle and row.serial_and_batch_bundle == row.current_serial_and_batch_bundle)
			))
		):
			frappe.throw(_("Reconciliation serial identities, quantities and costs must match the approved count."))
		if bundle_mode and not posted:
			_assert_draft_bundle(doc, row, source, locked=locked)
			if not zero:
				_assert_draft_bundle(doc, row, source, locked=locked, inward=True)
	precision = doc.precision("difference_amount")
	if flt(doc.difference_amount, precision) != flt(valuation["net_variance_value"], precision):
		frappe.throw(_("The reconciliation value does not match the approved Stock Count."))
