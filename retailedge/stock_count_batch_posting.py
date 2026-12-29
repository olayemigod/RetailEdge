"""Default-off native batch posting and reversal transaction checks.

Only called from the native Stock Reconciliation lifecycle. No stock/GL
writes, permission bypass, manual commits, or separate valuation engine.
"""
from __future__ import annotations

from collections import defaultdict

import erpnext
import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime

from retailedge.stock_count_batch_baseline import read_batch_count_baseline
from retailedge.stock_count_batch_guard import (
	_assert_bundle_movement, _lock_range, _range_index, lock_batch_posting_scope, read_batch_ledger_guard,
	_BUNDLE_FIELDS, _ENTRY_FIELDS,
)
from retailedge.stock_count_batch_reconciliation import assert_native_batch_payload, verify_current_batch_evidence
from retailedge.stock_count_batch_valuation import read_frozen_batch_snapshot
from retailedge.stock_count_movement_guard import assert_unchanged

HANDOFF = "RetailEdge Stock Count Handoff"


def batch_posting_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_batch_posting_enabled", 0)))


def _lock_valuation_configuration(count, *, serial=False):
	# Verify current native configuration against the transaction snapshot.
	# The locks are intentionally conservative for this initial, off-by-default
	# qualification. Do not use a global advisory lock or change isolation.
	for doctype, name, fields in [
		("Company", count.company, ("name", "valuation_method", "default_currency", "enable_perpetual_inventory",
			"stock_adjustment_account", "cost_center")),
		("Warehouse", count.warehouse, ("name", "company", "disabled", "is_group", "account")),
		*[("Item", code, ("name", "valuation_method", "stock_uom", "disabled", "has_batch_no", "has_serial_no")
			+ (("use_serial_no_wise_valuation",) if serial else ()))
			for code in sorted({row.item_code for row in count.items})],
	]:
		old = frappe.db.get_value(doctype, name, list(fields), as_dict=True)
		current = _lock_range(doctype, ("name",), (name,), fields)
		if not old or len(current) != 1 or dict(old) != dict(current[0]):
			frappe.throw(_("Stock configuration changed. Review this count again."))
	# Stock Settings is a native Single; protect its existing and missing
	# field values until native posting/cancellation has finished.
	index = _range_index("Singles", ("doctype",))
	old = frappe.db.sql("SELECT field, value FROM tabSingles WHERE doctype = %s ORDER BY field", ("Stock Settings",))
	current = frappe.db.sql(
		f"SELECT field, value FROM tabSingles FORCE INDEX (`{index}`) WHERE doctype = %s ORDER BY field FOR UPDATE",
		("Stock Settings",),
	)
	if old != current:
		frappe.throw(_("Stock settings changed. Review this count again."))


def _assert_adjustment_account(doc):
	# Native default Stock Reconciliation account, not a user-supplied
	# substitute after approval. Native ERPNext still validates the account.
	if cint(erpnext.is_perpetual_inventory_enabled(doc.company)):
		account = frappe.db.get_value("Company", doc.company, "stock_adjustment_account")
		if not account or doc.expense_account != account:
			frappe.throw(_("Use the Company's stock adjustment account for this Stock Count."))


def before_post(doc, count, expected, valuation):
	# Same-day native posting only in the first qualification; never turn a
	# historical physical count into a backdated accounting adjustment.
	if get_datetime(doc.posting_date).date() != now_datetime().date():
		frappe.throw(_("Prepare a new reconciliation for today's stock posting date."))
	snapshot, _guard = read_frozen_batch_snapshot(count)
	_lock_valuation_configuration(count)
	_assert_adjustment_account(doc)
	lock_batch_posting_scope(snapshot)
	current = read_batch_ledger_guard(snapshot, locked=True)
	assert_unchanged(count.ledger_fingerprint, current)
	if current["later_movements"]:
		frappe.throw(_("Stock moved after the count. Record a new count before reconciling."))
	verify_current_batch_evidence(count, valuation)
	assert_native_batch_payload(doc, count, expected, valuation)


def _current_snapshot(count, *, cutoff=None):
	cutoff = get_datetime(cutoff) if cutoff else now_datetime()
	return read_batch_count_baseline(
		company=count.company, branch=count.branch, warehouse=count.warehouse,
		as_at_date=cutoff.date().isoformat(), frozen_cutoff=cutoff,
		item_codes=sorted({row.item_code for row in count.items}),
	)


def _assert_quantities(count, snapshot, *, posted):
	actual = {(item["item_code"], row["batch_no"]): row["system_qty"]
		for item in snapshot["items"] for row in item["batches"]}
	expected = {(row.item_code, row.batch_no): row.physical_qty if posted else row.system_qty
		for row in count.items}
	precision = min(9, frappe.get_precision("Stock Ledger Entry", "actual_qty"))
	if set(actual) != set(expected) or any(
		flt(actual[key], precision) != flt(expected[key], precision) for key in expected
	):
		frappe.throw(_("Native stock quantities do not match the approved batch count."))


def _voucher_rows(doctype, doc, fields, *, cancelled=False):
	filters = {"voucher_type": doc.doctype, "voucher_no": doc.name}
	if not cancelled:
		filters["is_cancelled"] = 0
	# Native voucher rows are read in the same transaction, never from a
	# report cache or cost-visible subset.
	return frappe.db.get_values(doctype, filters, fields, as_dict=True, for_update=True)


def _assert_posted_movements(doc, expected, valuation):
	rows = {(row.item_code, row.batch_no): row for row in doc.items}
	ledger = _voucher_rows("Stock Ledger Entry", doc, [
		"name", "company", "warehouse", "item_code", "voucher_type", "voucher_no",
		"voucher_detail_no", "serial_and_batch_bundle", "actual_qty", "stock_value_difference",
	])
	by_bundle = {row.serial_and_batch_bundle: row for row in ledger}
	seen = set()
	precision = doc.precision("difference_amount")
	costs = {(row["item_code"], row["batch_no"]): row["variance_value"] for row in valuation["items"]}
	for source in expected:
		key = (source["item_code"], source["batch_no"])
		row = rows[key]
		total = 0
		for name, qty in [(row.current_serial_and_batch_bundle, -source["system_qty"]),
			(row.serial_and_batch_bundle, source["qty"])]:
			if not qty:
				if name:
					frappe.throw(_("An unexpected batch bundle was created for this reconciliation."))
				continue
			sle = by_bundle.get(name)
			if (
				not sle or name in seen or sle.voucher_detail_no != row.name
				or sle.company != doc.company or sle.warehouse != row.warehouse or sle.item_code != row.item_code
				or flt(sle.actual_qty, 9) != flt(qty, 9)
			):
				frappe.throw(_("Native stock movements do not match the approved batch count."))
			parents = _lock_range("Serial and Batch Bundle", ("name",), (name,), _BUNDLE_FIELDS)
			entries = _lock_range("Serial and Batch Entry", ("parent",), (name,), _ENTRY_FIELDS + ("docstatus",))
			_assert_bundle_movement(sle, parents, entries)
			if any(entry.batch_no != row.batch_no for entry in entries):
				frappe.throw(_("Native stock movement used an unexpected batch."))
			total += sle.stock_value_difference
			seen.add(name)
		if flt(total, precision) != flt(costs[key], precision):
			frappe.throw(_("Native batch stock value does not match the approved difference."))
	if len(seen) != len(ledger):
		frappe.throw(_("Unexpected native stock movements were created."))


def _assert_gl(doc, valuation, *, cancelled=False, serial=False):
	# Native accounting is authoritative; verify the net stock adjustment
	# and balanced counter-entry, including native immutable-ledger reversal.
	rows = _voucher_rows("GL Entry", doc, ["company", "account", "debit", "credit"], cancelled=cancelled)
	precision = doc.precision("difference_amount")
	by_account = defaultdict(float)
	for row in rows:
		if row.company != doc.company:
			frappe.throw(_("Native accounting company does not match the Stock Count."))
		by_account[row.account] += flt(row.debit) - flt(row.credit)
	if cancelled:
		if any(flt(value, precision) for value in by_account.values()):
			frappe.throw(_("Native cancellation did not reverse the Stock Count accounting entries."))
		return
	net = valuation["net_variance_value"]
	if not cint(erpnext.is_perpetual_inventory_enabled(doc.company)):
		if rows:
			frappe.throw(_("Unexpected accounting entries were created for this Stock Count."))
		return
	_assert_adjustment_account(doc)
	expected = defaultdict(float)
	costs = defaultdict(float)
	for source in valuation["items"]:
		key = (source["item_code"], "" if serial else source["batch_no"])
		costs[key] += flt(source["variance_value"])
	account_map = doc.get_inventory_account_map()
	for row in doc.items:
		account = doc.get_inventory_account_dict(row, account_map).get("account")
		if not account or account == doc.expense_account:
			frappe.throw(_("Native inventory and stock adjustment accounts must be distinct."))
		expected[account] += flt(costs[(row.item_code, "" if serial else row.batch_no)])
	expected[doc.expense_account] = -net
	if (
		flt(sum(by_account.values()), precision)
		or any(flt(by_account.get(account, 0), precision) != flt(expected.get(account, 0), precision)
			for account in set(by_account) | set(expected))
	):
		frappe.throw(_("Native accounting entries do not match the approved Stock Count value."))


def _handoff_record(count):
	record = frappe.db.get_value(HANDOFF, {"stock_count": count.name},
		["name", "batch_posted_cutoff", "batch_posted_fingerprint"], as_dict=True, for_update=True)
	if not record:
		frappe.throw(_("Stock Count reconciliation reference is missing."))
	return record


def after_post(doc, count, expected, valuation):
	if cint(doc.docstatus) != 1:
		frappe.throw(_("Stock Count posting evidence requires a submitted reconciliation."))
	# Runs after native on_submit; any discrepancy raises inside the native
	# request transaction so the entire stock/GL posting is rolled back.
	assert_native_batch_payload(doc, count, expected, valuation, posted=True)
	_assert_posted_movements(doc, expected, valuation)
	_assert_gl(doc, valuation)
	snapshot = _current_snapshot(count)
	_assert_quantities(count, snapshot, posted=True)
	lock_batch_posting_scope(snapshot)
	guard = read_batch_ledger_guard(snapshot, locked=True)
	if guard["later_movements"]:
		frappe.throw(_("Unexpected later stock movement during reconciliation."))
	record = _handoff_record(count)
	if record.batch_posted_cutoff or record.batch_posted_fingerprint:
		frappe.throw(_("Stock Count posting evidence already exists."))
	# This is private audit metadata, written once after native posting.
	# No stock or GL entry is changed by RetailEdge.
	frappe.db.set_value(HANDOFF, record.name, {
		"batch_posted_cutoff": get_datetime(snapshot["cutoff"]),
		"batch_posted_fingerprint": guard["fingerprint"],
	}, update_modified=False)


def before_reverse(doc, count, expected, valuation):
	record = _handoff_record(count)
	if not record.batch_posted_cutoff or not record.batch_posted_fingerprint:
		frappe.throw(_("Verified batch posting evidence is unavailable."))
	snapshot = _current_snapshot(count, cutoff=record.batch_posted_cutoff)
	_lock_valuation_configuration(count)
	lock_batch_posting_scope(snapshot)
	guard = read_batch_ledger_guard(snapshot, locked=True)
	assert_unchanged(record.batch_posted_fingerprint, guard)
	if guard["later_movements"]:
		frappe.throw(_("Later stock movements require review before cancelling this reconciliation."))
	_assert_quantities(count, snapshot, posted=True)
	assert_native_batch_payload(doc, count, expected, valuation, posted=True)
	_assert_posted_movements(doc, expected, valuation)
	_assert_gl(doc, valuation)


def after_reverse(doc, count, valuation):
	if cint(doc.docstatus) != 2:
		frappe.throw(_("Stock Count reversal requires a cancelled reconciliation."))
	snapshot = _current_snapshot(count)
	_assert_quantities(count, snapshot, posted=False)
	if _voucher_rows("Stock Ledger Entry", doc, ["name"]):
		frappe.throw(_("Native cancellation left active stock reconciliation entries."))
	_assert_gl(doc, valuation, cancelled=True)
