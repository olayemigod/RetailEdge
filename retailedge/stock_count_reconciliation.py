"""Native reconciliation draft handoff for exact approved count evidence."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, get_time, now_datetime

from retailedge.stock_count_access import BATCH_BASIS, COUNT, SERIAL_BASIS, can_view_valuation, count_basis, is_item_count
from retailedge.stock_count_batch_reconciliation import (
	approved_batch_rows, assert_native_batch_payload, batch_handoff_context,
	can_prepare_batch_handoff, verify_current_batch_evidence,
)
from retailedge.stock_count_batch_posting import (
	after_post, after_reverse, batch_posting_enabled, before_post, before_reverse,
)
from retailedge.stock_count_baseline import read_count_baseline
from retailedge.stock_count_serial_reconciliation import (
	approved_serial_rows, assert_native_serial_payload, can_prepare_serial_handoff, create_retained_serial_bundle,
	can_create_retained_serial_bundles,
	serial_handoff_context, verify_current_serial_evidence,
)
from retailedge.stock_count_serial_posting import (
	serial_posting_enabled, before_post as before_serial_post, after_post as after_serial_post,
	before_reverse as before_serial_reverse, after_reverse as after_serial_reverse,
)
from retailedge.stock_count_movement_guard import assert_unchanged, lock_ledger_ranges, read_ledger_guard
from retailedge.stock_count_valuation import get_approved_valuation
from retailedge.stock_count_recount import assert_not_superseded

NATIVE = "Stock Reconciliation"
HANDOFF = "RetailEdge Stock Count Handoff"


def _require_native(ptype, doc=None):
	if not frappe.has_permission(NATIVE, ptype, doc=doc, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to {0} Stock Reconciliation.").format(ptype), frappe.PermissionError)


def _load_count(name, *, lock=False):
	if not can_view_valuation(frappe.session.user):
		frappe.throw(_("You do not have permission to reconcile this Stock Count."), frappe.PermissionError)
	if not isinstance(name, str) or not name.strip():
		frappe.throw(_("Select a Stock Count."))
	doc = frappe.get_doc(COUNT, name)
	if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	if lock:
		doc = frappe.get_doc(COUNT, name, for_update=True)
		if not frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True):
			frappe.throw(_("You do not have permission to view this Stock Count."), frappe.PermissionError)
	if count_basis(doc) == SERIAL_BASIS:
		if not can_prepare_serial_handoff(frappe.session.user):
			frappe.throw(_("Serial Count reconciliation is not available."), frappe.PermissionError)
	elif not is_item_count(doc):
		if count_basis(doc) != BATCH_BASIS or not can_prepare_batch_handoff(frappe.session.user):
			frappe.throw(_("Batch Stock Count reconciliation is not enabled."), frappe.PermissionError)
	assert_not_superseded(doc.name, lock=lock)
	return doc


def _approved_rows(count, valuation):
	if count_basis(count) == SERIAL_BASIS:
		return approved_serial_rows(count, valuation)
	if count_basis(count) == BATCH_BASIS:
		return approved_batch_rows(count, valuation)
	if cint(count.docstatus) != 1 or count.count_status != "Awaiting Reconciliation":
		frappe.throw(_("Only approved counts awaiting reconciliation can create an adjustment."))
	if not valuation.get("cost_available") or cint(count.later_movements):
		frappe.throw(_("Review stock movements and valuation before reconciling."))
	rates = {row["item_code"]: row["valuation_rate"] for row in valuation["items"]}
	rows = []
	for row in count.get("items") or []:
		if not cint(row.counted):
			frappe.throw(_("Complete the physical count before reconciling."))
		if not flt(row.variance_qty, 9):
			continue
		rate = rates.get(row.item_code)
		if rate is None or rate <= 0:
			frappe.throw(_("Review the stock valuation before reconciling."))
		rows.append({
			"item_code": row.item_code, "warehouse": count.warehouse,
			"qty": row.physical_qty, "valuation_rate": rate,
			"system_qty": row.system_qty,
		})
	if not rows or len({row["item_code"] for row in rows}) != len(rows):
		frappe.throw(_("The approved count has no valid stock differences."))
	return rows


def _verify_current_evidence(count, *, lock=False):
	snapshot = read_count_baseline(
		company=count.company, branch=count.branch, warehouse=count.warehouse,
		as_at_date=count.as_at_date, frozen_cutoff=count.baseline_cutoff,
		item_codes=[row.item_code for row in count.get("items")],
		include_costs=False,
	)
	if lock:
		lock_ledger_ranges(snapshot)
		guard = read_ledger_guard(snapshot, locked=True)
	else:
		guard = read_ledger_guard(snapshot)
	assert_unchanged(count.ledger_fingerprint, guard)
	if guard["later_movements"]:
		frappe.throw(_("Stock moved after the count. Record a new count before reconciling."))


def _assert_native_payload(doc, count, expected):
	if (
		doc.company != count.company or doc.purpose != NATIVE
		or doc.get("retailedge_branch") != count.branch or doc.get("amended_from")
	):
		frappe.throw(_("The reconciliation must retain the approved count's company and branch."))
	rows = doc.get("items") or []
	by_item = {row.item_code: row for row in rows}
	if len(rows) != len(expected) or set(by_item) != {row["item_code"] for row in expected}:
		frappe.throw(_("Reconciliation items must match the approved stock differences."))
	for source in expected:
		row = by_item[source["item_code"]]
		rate_precision = row.precision("valuation_rate")
		if (
			row.warehouse != source["warehouse"]
			or row.qty is None or flt(row.qty, 9) != flt(source["qty"], 9)
			or row.valuation_rate is None
			or flt(row.valuation_rate, rate_precision) != flt(source["valuation_rate"], rate_precision)
			or flt(row.current_qty, 9) != flt(source["system_qty"], 9)
			or cint(row.get("allow_zero_valuation_rate"))
			or any(row.get(field) for field in (
				"serial_no", "batch_no", "serial_and_batch_bundle", "current_serial_and_batch_bundle",
				"use_serial_batch_fields", "reconcile_all_serial_batch",
			))
		):
			frappe.throw(_("Reconciliation quantities and valuation must match the approved Stock Count."))


def _existing_handoff(count_name):
	return frappe.db.get_value(HANDOFF, {"stock_count": count_name}, "stock_reconciliation", for_update=True)


def _response(name, *, existing):
	_require_native("read", name)
	doc = frappe.get_doc(NATIVE, name)
	return {"name": doc.name, "doctype": NATIVE, "docstatus": cint(doc.docstatus), "existing": existing}


@frappe.whitelist(methods=["POST"])
def create_reconciliation_draft(stock_count: str) -> dict:
	"""Idempotent, native draft only, under the approved parent row lock."""
	count = _load_count(stock_count, lock=True)
	existing = _existing_handoff(count.name)
	if existing:
		return _response(existing, existing=True)
	_require_native("create")
	valuation = get_approved_valuation(count.name)
	expected = _approved_rows(count, valuation)
	batch = count_basis(count) == BATCH_BASIS
	serial = count_basis(count) == SERIAL_BASIS
	if serial:
		if not can_create_retained_serial_bundles(expected):
			frappe.throw(_("You do not have permission to prepare the retained serial stock."), frappe.PermissionError)
		verify_current_serial_evidence(count, valuation)
	elif batch:
		verify_current_batch_evidence(count, valuation)
	else:
		_verify_current_evidence(count)
	doc = frappe.new_doc(NATIVE)
	if not doc.meta.has_field("retailedge_branch"):
		frappe.throw(_("Stock Reconciliation branch configuration is unavailable."))
	now = now_datetime()
	doc.company = count.company
	doc.retailedge_branch = count.branch
	doc.set_warehouse = count.warehouse
	doc.purpose = NATIVE
	doc.set_posting_time = 1
	doc.posting_date = now.date()
	doc.posting_time = now.time()
	retained_bundles = {}
	for row in expected:
		fields = ("item_code", "warehouse", "qty", "valuation_rate")
		if serial:
			fields += ("serial_no", "use_serial_batch_fields", "reconcile_all_serial_batch")
		elif batch:
			fields += ("batch_no", "use_serial_batch_fields")
		values = {key: row[key] for key in fields}
		if serial and row.get("serial_batches") and row["qty"]:
			values["serial_no"] = ""
			values["serial_and_batch_bundle"] = create_retained_serial_bundle(doc, row)
			retained_bundles[row["item_code"]] = values["serial_and_batch_bundle"]
		doc.append("items", values)
	# Native permissions, stock validation, account defaults and reservation
	# governance are not overridden. Both inserts share the request transaction.
	doc.insert()
	if serial:
		assert_native_serial_payload(doc, count, expected, valuation)
		# Native on_update binds the draft bundle parent and row valuation.
		# Save only the exact newly created bundles, not a substituted reference.
		for row in doc.get("items"):
			if row.item_code in retained_bundles:
				name = retained_bundles[row.item_code]
				if row.serial_and_batch_bundle != name:
					frappe.throw(_("The retained serial stock reference changed."))
				bundle = frappe.get_doc("Serial and Batch Bundle", name)
				if not frappe.has_permission(bundle.doctype, "write", doc=bundle, ignore_share_permissions=True):
					frappe.throw(_("You do not have permission to prepare the retained serial stock."), frappe.PermissionError)
				bundle.save()
		if retained_bundles:
			assert_native_serial_payload(doc, count, expected, valuation)
		verify_current_serial_evidence(count, valuation)
	elif batch:
		assert_native_batch_payload(doc, count, expected, valuation)
		verify_current_batch_evidence(count, valuation)
	else:
		_assert_native_payload(doc, count, expected)
		_verify_current_evidence(count)
	_require_native("read", doc)
	link = frappe.get_doc({
		"doctype": HANDOFF, "stock_count": count.name, "stock_reconciliation": doc.name,
		"posting_date": doc.posting_date, "posting_time": doc.posting_time,
		"created_by": frappe.session.user,
	})
	if serial:
		with serial_handoff_context(count.name, doc.name):
			link.insert(ignore_permissions=True)
	elif batch:
		with batch_handoff_context(count.name, doc.name):
			link.insert(ignore_permissions=True)
	else:
		link.insert(ignore_permissions=True)
	return _response(doc.name, existing=False)


def _linked_count(doc):
	if not doc.get("name") or not frappe.db.table_exists(HANDOFF):
		return None
	return frappe.db.get_value(HANDOFF, {"stock_reconciliation": doc.name},
		["stock_count", "posting_date", "posting_time"], as_dict=True)


def validate_linked_reconciliation(doc, method=None, *, lock=False):
	if doc.get("amended_from") and frappe.db.table_exists(HANDOFF) and frappe.db.exists(
		HANDOFF, {"stock_reconciliation": doc.amended_from},
	):
		frappe.throw(_("Record a new Stock Count instead of amending a count-linked reconciliation."))
	link = _linked_count(doc)
	if not link:
		return
	count = _load_count(link.stock_count, lock=lock)
	valuation = get_approved_valuation(count.name)
	expected = _approved_rows(count, valuation)
	if (
		not cint(doc.set_posting_time) or getdate(doc.posting_date) != getdate(link.posting_date)
		or get_time(doc.posting_time) != get_time(link.posting_time)
	):
		frappe.throw(_("The reconciliation posting date and time must remain as recorded."))
	if count_basis(count) == SERIAL_BASIS:
		if lock:
			if not posting_enabled() or not serial_posting_enabled():
				frappe.throw(_("Serial Count reconciliation is awaiting posting authorization."))
			before_serial_post(doc, count, expected, valuation)
		else:
			assert_native_serial_payload(doc, count, expected, valuation)
			verify_current_serial_evidence(count, valuation)
		return
	if count_basis(count) == BATCH_BASIS:
		if lock:
			if not posting_enabled() or not batch_posting_enabled():
				frappe.throw(_("Batch Stock Count reconciliation is pending posting authorization."))
			before_post(doc, count, expected, valuation)
		else:
			assert_native_batch_payload(doc, count, expected, valuation)
			verify_current_batch_evidence(count, valuation)
		return
	_assert_native_payload(doc, count, expected)
	if lock:
		_verify_current_evidence(count, lock=True)
	else:
		_verify_current_evidence(count)


def before_submit_linked_reconciliation(doc, method=None):
	link = _linked_count(doc)
	if not link:
		return
	if frappe.db.get_value(COUNT, link.stock_count, "count_basis") == SERIAL_BASIS and not serial_posting_enabled():
		frappe.throw(_("Serial Count reconciliation is awaiting posting authorization."))
	if frappe.db.get_value(COUNT, link.stock_count, "count_basis") == BATCH_BASIS and not batch_posting_enabled():
		frappe.throw(_("Batch Stock Count reconciliation is pending posting authorization."))
	if not posting_enabled():
		validate_linked_reconciliation(doc)
		frappe.throw(_("Stock Count reconciliation is pending posting authorization."))
	_require_native("submit", doc)
	validate_linked_reconciliation(doc, lock=True)


def posting_enabled() -> bool:
	# Explicit operational release gate. CI tests may patch this function but
	# the site default stays disabled pending six-app qualification.
	return bool(cint(frappe.conf.get("retailedge_stock_count_posting_enabled")))


def before_cancel_linked_reconciliation(doc, method=None):
	link = _linked_count(doc)
	if not link:
		return
	if frappe.db.get_value(COUNT, link.stock_count, "count_basis") == SERIAL_BASIS and not serial_posting_enabled():
		frappe.throw(_("Serial Count reconciliation is awaiting posting authorization."))
	if frappe.db.get_value(COUNT, link.stock_count, "count_basis") == BATCH_BASIS and not batch_posting_enabled():
		frappe.throw(_("Batch Stock Count reconciliation is pending posting authorization."))
	if not posting_enabled():
		frappe.throw(_("Stock Count reconciliation is pending posting authorization."))
	_require_native("cancel", doc)
	count = _load_count(link.stock_count, lock=True)
	if count_basis(count) == SERIAL_BASIS:
		valuation = get_approved_valuation(count.name)
		before_serial_reverse(doc, count, _approved_rows(count, valuation), valuation)
		return
	if count_basis(count) == BATCH_BASIS:
		valuation = get_approved_valuation(count.name)
		before_reverse(doc, count, _approved_rows(count, valuation), valuation)
		return
	# Reversal uses native cancellation, not the old pre-posting fingerprint.
	# Scope and all approved row identities still have to match.
	_assert_native_payload(doc, count, _approved_rows(count, get_approved_valuation(count.name)))
	snapshot = read_count_baseline(
		company=count.company, branch=count.branch, warehouse=count.warehouse,
		as_at_date=count.as_at_date, frozen_cutoff=count.baseline_cutoff,
		item_codes=[row.item_code for row in count.get("items")], include_costs=False,
	)
	lock_ledger_ranges(snapshot)
	# Also fail closed for pending valuation work; do not compare the original
	# digest after the reconciliation itself has changed the ledger.
	read_ledger_guard(snapshot, locked=True)


def after_submit_linked_reconciliation(doc, method=None):
	link = _linked_count(doc)
	if not link or frappe.db.get_value(COUNT, link.stock_count, "count_basis") not in (BATCH_BASIS, SERIAL_BASIS):
		return
	count = _load_count(link.stock_count, lock=True)
	valuation = get_approved_valuation(count.name)
	if count_basis(count) == SERIAL_BASIS:
		after_serial_post(doc, count, _approved_rows(count, valuation), valuation)
	else:
		after_post(doc, count, _approved_rows(count, valuation), valuation)


def after_cancel_linked_reconciliation(doc, method=None):
	link = _linked_count(doc)
	if not link or frappe.db.get_value(COUNT, link.stock_count, "count_basis") not in (BATCH_BASIS, SERIAL_BASIS):
		return
	count = _load_count(link.stock_count, lock=True)
	valuation = get_approved_valuation(count.name)
	if count_basis(count) == SERIAL_BASIS:
		after_serial_reverse(doc, count, _approved_rows(count, valuation), valuation)
	else:
		after_reverse(doc, count, valuation)


def prevent_linked_removal(doc, method=None, *args, **kwargs):
	if _linked_count(doc):
		frappe.throw(_("This reconciliation is linked to approved Stock Count evidence and cannot be removed."))
