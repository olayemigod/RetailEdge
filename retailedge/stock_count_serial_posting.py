"""Native serial shortage posting and verified reversal.

No RetailEdge stock or accounting writes. The exact native document lifecycle
and qualified serial locks are mandatory, and the gate is disabled by default.
"""
from __future__ import annotations

import frappe
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime

from retailedge.stock_count_batch_guard import _lock_range, _BUNDLE_FIELDS, _ENTRY_FIELDS
from retailedge.stock_count_batch_posting import _assert_adjustment_account, _assert_gl, _lock_valuation_configuration, _voucher_rows
from retailedge.stock_count_movement_guard import assert_unchanged
from retailedge.stock_count_serial_baseline import read_serial_count_baseline
from retailedge.stock_count_serial_guard import assert_serial_bundle_movement, lock_serial_posting_scope, read_serial_ledger_guard
from retailedge.stock_count_serial_reconciliation import assert_native_serial_payload, verify_current_serial_evidence
from retailedge.stock_count_serial_valuation import _native_serial_rates, read_frozen_serial_snapshot

HANDOFF = "RetailEdge Stock Count Handoff"


def serial_posting_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_serial_posting_enabled", 0)))


def before_post(doc, count, expected, valuation):
	if get_datetime(doc.posting_date).date() != now_datetime().date():
		frappe.throw(_("Prepare a new reconciliation for today's stock posting date."))
	snapshot, _guard = read_frozen_serial_snapshot(count)
	_lock_valuation_configuration(count, serial=True)
	_assert_adjustment_account(doc)
	lock_serial_posting_scope(snapshot)
	guard = read_serial_ledger_guard(snapshot, locked=True)
	assert_unchanged(count.ledger_fingerprint, guard)
	if guard["later_movements"]:
		frappe.throw(_("Stock moved after the count. Record a new count before reconciling."))
	verify_current_serial_evidence(count, valuation)
	assert_native_serial_payload(doc, count, expected, valuation, locked=True)


def _current_snapshot(count, *, cutoff=None):
	cutoff = get_datetime(cutoff) if cutoff else now_datetime()
	return read_serial_count_baseline(company=count.company, branch=count.branch,
		warehouse=count.warehouse, as_at_date=cutoff.date().isoformat(), frozen_cutoff=cutoff,
		item_codes=sorted({row.item_code for row in count.get("items")}))


def _assert_identities(count, snapshot, *, posted):
	actual = {(item["item_code"], row["serial_no"], row["batch_no"])
		for item in snapshot["items"] for row in item["serials"]}
	expected = {(row.item_code, row.serial_no, row.batch_no or "")
		for row in count.get("items") if not posted or row.physical_qty == 1}
	if actual != expected:
		frappe.throw(_("Native stock identities do not match the approved serial count."))


def _assert_costs(count, expected, snapshot, *, posted):
	cutoff = get_datetime(snapshot["cutoff"])
	for source in expected:
		serials = get_serial_nos(source["serial_no"]) if posted else source["current_serials"]
		# A verified zero target has no retained serial costs to query.
		if posted and source["qty"] == 0:
			continue
		actual = _native_serial_rates(count, source["item_code"], cutoff, serials)
		if actual != {serial: source["serial_rates"][serial] for serial in serials}:
			frappe.throw(_("Native serial costs do not match the approved Stock Count."))


def _assert_posted_movements(doc, expected):
	rows = {row.item_code: row for row in doc.items}
	ledger = _voucher_rows("Stock Ledger Entry", doc, [
		"name", "company", "warehouse", "item_code", "voucher_type", "voucher_no",
		"voucher_detail_no", "serial_and_batch_bundle", "posting_datetime", "actual_qty", "stock_value_difference",
	])
	by_bundle = {row.serial_and_batch_bundle: row for row in ledger}
	seen = set()
	precision = doc.precision("difference_amount")
	for source in expected:
		row = rows[source["item_code"]]
		movements = [(row.current_serial_and_batch_bundle, source["current_serials"], -1)]
		if source["qty"]:
			movements.append((row.serial_and_batch_bundle, get_serial_nos(source["serial_no"]), 1))
		for name, serials, direction in movements:
			sle = by_bundle.get(name)
			qty = direction * len(serials)
			if (
				not sle or name in seen or sle.voucher_detail_no != row.name
				or sle.company != doc.company or sle.warehouse != row.warehouse or sle.item_code != row.item_code
				or sle.actual_qty != qty
			):
				frappe.throw(_("Native serial movements do not match the approved count."))
			parents = _lock_range("Serial and Batch Bundle", ("name",), (name,), _BUNDLE_FIELDS)
			entries = _lock_range("Serial and Batch Entry", ("parent",), (name,), _ENTRY_FIELDS + ("docstatus",))
			if assert_serial_bundle_movement(sle, parents, entries,
				serial_batches=source.get("serial_batches")) != set(serials):
				frappe.throw(_("Native stock movement used an unexpected serial number."))
			rate_precision = row.precision("valuation_rate")
			rates = source["serial_rates"]
			if (
				flt(sle.stock_value_difference, precision) != flt(direction * sum(rates[serial] for serial in serials), precision)
				or any(entry.incoming_rate is None
					or flt(entry.incoming_rate, rate_precision) != flt(rates[entry.serial_no], rate_precision)
					or entry.stock_value_difference is None
					or flt(entry.stock_value_difference, precision) != flt(direction * rates[entry.serial_no], precision)
					for entry in entries)
			):
				frappe.throw(_("Native serial stock value does not match the approved difference."))
			seen.add(name)
	if len(seen) != len(ledger):
		frappe.throw(_("Unexpected native stock movements were created."))


def _record(count):
	record = frappe.db.get_value(HANDOFF, {"stock_count": count.name},
		["name", "serial_posted_cutoff", "serial_posted_fingerprint"], as_dict=True, for_update=True)
	if not record:
		frappe.throw(_("Stock Count reconciliation reference is missing."))
	return record


def after_post(doc, count, expected, valuation):
	if cint(doc.docstatus) != 1:
		frappe.throw(_("Stock Count posting evidence requires a submitted reconciliation."))
	assert_native_serial_payload(doc, count, expected, valuation, posted=True)
	_assert_posted_movements(doc, expected)
	_assert_gl(doc, valuation, serial=True)
	snapshot = _current_snapshot(count)
	_assert_identities(count, snapshot, posted=True)
	lock_serial_posting_scope(snapshot)
	_assert_costs(count, expected, snapshot, posted=True)
	guard = read_serial_ledger_guard(snapshot, locked=True)
	if guard["later_movements"]:
		frappe.throw(_("Unexpected later stock movement during reconciliation."))
	record = _record(count)
	if record.serial_posted_cutoff or record.serial_posted_fingerprint:
		frappe.throw(_("Stock Count posting evidence already exists."))
	frappe.db.set_value(HANDOFF, record.name, {
		"serial_posted_cutoff": get_datetime(snapshot["cutoff"]),
		"serial_posted_fingerprint": guard["fingerprint"],
	}, update_modified=False)


def before_reverse(doc, count, expected, valuation):
	record = _record(count)
	if not record.serial_posted_cutoff or not record.serial_posted_fingerprint:
		frappe.throw(_("Verified serial posting evidence is unavailable."))
	snapshot = _current_snapshot(count, cutoff=record.serial_posted_cutoff)
	_lock_valuation_configuration(count, serial=True)
	lock_serial_posting_scope(snapshot)
	guard = read_serial_ledger_guard(snapshot, locked=True)
	assert_unchanged(record.serial_posted_fingerprint, guard)
	if guard["later_movements"]:
		frappe.throw(_("Later stock movements require review before cancelling this reconciliation."))
	_assert_identities(count, snapshot, posted=True)
	_assert_costs(count, expected, snapshot, posted=True)
	assert_native_serial_payload(doc, count, expected, valuation, posted=True)
	_assert_posted_movements(doc, expected)
	_assert_gl(doc, valuation, serial=True)


def after_reverse(doc, count, expected, valuation):
	if cint(doc.docstatus) != 2:
		frappe.throw(_("Stock Count reversal requires a cancelled reconciliation."))
	snapshot = _current_snapshot(count)
	_assert_identities(count, snapshot, posted=False)
	lock_serial_posting_scope(snapshot)
	_assert_costs(count, expected, snapshot, posted=False)
	if _voucher_rows("Stock Ledger Entry", doc, ["name"]):
		frappe.throw(_("Native cancellation left active stock reconciliation entries."))
	_assert_gl(doc, valuation, cancelled=True, serial=True)
