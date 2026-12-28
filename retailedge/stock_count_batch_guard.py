"""Internal batch evidence guard; no stock mutation or posting authorization."""

from __future__ import annotations

import hashlib
import hmac
import json

import frappe
from frappe import _
from frappe.utils import cint
from frappe.utils.password import get_encryption_key

from retailedge.reporting_batches import batched_names, iter_named_rows
from retailedge.stock_count_movement_guard import lock_ledger_ranges, read_ledger_guard

_TRACKING_FIELDS = (
	"name", "item_code", "warehouse", "company", "is_cancelled",
	"batch_no", "serial_no", "serial_and_batch_bundle", "has_batch_no", "has_serial_no",
)
_BUNDLE_FIELDS = (
	"name", "company", "item_code", "warehouse", "has_batch_no", "has_serial_no",
	"docstatus", "is_cancelled", "voucher_type", "voucher_no", "voucher_detail_no",
	"posting_datetime", "type_of_transaction", "total_qty", "avg_rate", "total_amount", "modified",
)
_ENTRY_FIELDS = (
	"name", "parent", "parenttype", "parentfield", "idx", "item_code", "warehouse",
	"batch_no", "serial_no", "qty", "is_cancelled", "posting_datetime", "type_of_transaction",
	"voucher_type", "voucher_no", "voucher_detail_no", "incoming_rate", "outgoing_rate",
	"stock_value_difference", "stock_queue", "delivered_qty", "fg_batch_no", "fg_serial_no",
)
_BATCH_FIELDS = (
	"name", "item", "disabled", "expiry_date", "stock_uom",
	"use_batchwise_valuation", "allow_negative_stock_for_batch",
)


def _rows(doctype, filters, fields):
	return iter_named_rows(lambda **kwargs: frappe.get_all(doctype, **kwargs),
		filters=filters, fields=list(fields))


def _add(digest, category, value):
	digest.update(json.dumps([category, value], default=str, ensure_ascii=True,
		separators=(",", ":")).encode())
	digest.update(b"\n")


def _locked_rows(doctype, filters, fields):
	# Native keyset pagination; current reads see changes committed after the
	# request established its repeatable-read snapshot.
	return iter_named_rows(
		lambda **kw: frappe.db.get_values(doctype, kw["filters"], kw["fields"],
			order_by=kw["order_by"], limit=kw["limit_page_length"], as_dict=True, for_update=True),
		filters=filters, fields=list(fields),
	)


def read_batch_ledger_guard(snapshot, *, locked=False):
	"""Extend native SLE evidence with linked tracking records at all dates.

	Only call with the internally authorized batch baseline. Read complete
	linked rows without permission-based omissions; return only a keyed digest.
	The locked mode is valid only after lock_batch_posting_scope has acquired
	the native item/warehouse, batch and linked parent/child ranges.
	"""
	ordinary = read_ledger_guard(snapshot, locked=True) if locked else read_ledger_guard(snapshot)
	read_rows = _locked_rows if locked else _rows
	digest = hmac.new(get_encryption_key().encode(), digestmod=hashlib.sha256)
	_add(digest, "batch-count-v1", [snapshot["branch"], ordinary["fingerprint"]])
	items = sorted(snapshot["items"], key=lambda row: row["item_code"])
	batch_names = set()
	for item in items:
		batches = sorted(item["batches"], key=lambda row: row["batch_no"])
		_add(digest, "baseline", [item["item_code"], item["stock_uom"], item["system_qty"],
			[[batch["batch_no"], batch["system_qty"]] for batch in batches]])
		batch_names.update(batch["batch_no"] for batch in batches)

	bundles = set()
	active_bundles = set()
	for codes in batched_names([row["item_code"] for row in items]):
		for row in read_rows("Stock Ledger Entry", {
			"company": snapshot["company"], "warehouse": snapshot["warehouse"],
			"item_code": ["in", codes],
		}, _TRACKING_FIELDS):
			_add(digest, "sle-tracking", [row.get(field) for field in _TRACKING_FIELDS])
			if row.get("batch_no"):
				batch_names.add(row["batch_no"])
			if row.get("serial_and_batch_bundle"):
				bundles.add(row["serial_and_batch_bundle"])
				if not cint(row.get("is_cancelled")):
					active_bundles.add(row["serial_and_batch_bundle"])

	found_bundles = set()
	entry_parents = set()
	for names in batched_names(sorted(bundles)):
		for row in read_rows("Serial and Batch Bundle", {"name": ["in", names]}, _BUNDLE_FIELDS):
			found_bundles.add(row["name"])
			_add(digest, "bundle", [row.get(field) for field in _BUNDLE_FIELDS])
		for row in read_rows("Serial and Batch Entry", {
			"parent": ["in", names], "parenttype": "Serial and Batch Bundle", "parentfield": "entries",
		}, _ENTRY_FIELDS):
			entry_parents.add(row["parent"])
			_add(digest, "bundle-entry", [row.get(field) for field in _ENTRY_FIELDS])
			if row.get("batch_no"):
				batch_names.add(row["batch_no"])
	if not active_bundles.issubset(found_bundles & entry_parents):
		frappe.throw(_("Complete stock batch movement evidence could not be verified."))

	# Missing historical/cancelled masters are represented by absence, so
	# deletion or replacement of any linked master changes the digest.
	for names in batched_names(sorted(batch_names)):
		_add(digest, "batch-scope", names)
		for row in read_rows("Batch", {"name": ["in", names]}, _BATCH_FIELDS):
			_add(digest, "batch", [row.get(field) for field in _BATCH_FIELDS])
	return {"fingerprint": digest.hexdigest(), "later_movements": ordinary["later_movements"]}


# Select a verified native index by its leading columns, never by caller data.
# A missing native index is a qualification failure, not permission to scan
# and lock an entire stock table.
def _range_index(doctype, prefix):
	import re

	indexes = {}
	for row in frappe.db.sql(f"SHOW INDEX FROM `tab{doctype}`", as_dict=True):
		indexes.setdefault(row.Key_name, []).append(row)
	for name, rows in sorted(indexes.items(), key=lambda pair: (len(pair[1]), pair[0])):
		ordered = sorted(rows, key=lambda row: row.Seq_in_index)
		if (
			[entry.Column_name for entry in ordered][:len(prefix)] == list(prefix)
			and all(not entry.get("Sub_part") for entry in ordered[:len(prefix)])
			and re.fullmatch(r"[A-Za-z0-9_]+", name)
		):
			return name
	frappe.throw(_("Stock transaction indexes must be reviewed before posting."))


def _lock_range(doctype, key_fields, values, fields=("name",)):
	index = _range_index(doctype, key_fields)
	conditions = " AND ".join(f"`{field}` = %s" for field in key_fields)
	columns = ", ".join(f"`{field}`" for field in fields)
	return frappe.db.sql(
		f"SELECT {columns} FROM `tab{doctype}` FORCE INDEX (`{index}`) "
		f"WHERE {conditions} FOR UPDATE",
		tuple(values), as_dict=True,
	)


def lock_batch_posting_scope(snapshot):
	"""Acquire current native row/range locks, and prove tracking consistency.

	Call only inside a native transaction after an authorized saved snapshot.
	No commits, session changes, new stock tables or direct stock writes.
	Reservations use the native item index (all warehouses for that item),
	which also protects an empty reservation range against concurrent inserts.
	"""
	lock_ledger_ranges(snapshot)
	items = {row["item_code"]: row for row in snapshot["items"]}
	warehouse, company = snapshot["warehouse"], snapshot["company"]
	batch_items = {batch["batch_no"]: row["item_code"] for row in items.values() for batch in row["batches"]}
	batch_names = set(batch_items)
	active = {}
	bundles = set()
	for codes in batched_names(sorted(items)):
		for row in _locked_rows("Stock Ledger Entry", {
			"item_code": ["in", codes], "warehouse": warehouse,
		}, _TRACKING_FIELDS + ("actual_qty", "voucher_type", "voucher_no", "voucher_detail_no")):
			if row.company != company:
				frappe.throw(_("Stock movement company does not match this count."))
			bundle = row.serial_and_batch_bundle
			if bundle:
				bundles.add(bundle)
			if row.batch_no:
				batch_names.add(row.batch_no)
			if cint(row.is_cancelled):
				continue
			if row.serial_no or cint(row.has_serial_no) or (bundle and row.batch_no):
				frappe.throw(_("Stock batch movement identities could not be verified."))
			if bundle:
				if bundle in active:
					frappe.throw(_("A stock batch bundle is linked to more than one active movement."))
				active[bundle] = row
			elif not row.batch_no or batch_items.get(row.batch_no) != row.item_code:
				frappe.throw(_("Stock batch movement identities could not be verified."))

	# Lock parent rows and child parent-index ranges, including empty ranges.
	for name in sorted(bundles):
		parent = _lock_range("Serial and Batch Bundle", ("name",), (name,), _BUNDLE_FIELDS)
		entries = _lock_range("Serial and Batch Entry", ("parent",), (name,), _ENTRY_FIELDS + ("docstatus",))
		batch_names.update(row.batch_no for row in entries if row.batch_no)
		if name in active:
			_assert_bundle_movement(active[name], parent, entries)
			for entry in entries:
				if batch_items.get(entry.batch_no) != entry.item_code:
					frappe.throw(_("Stock batch movement does not match the saved count identities."))

	# Native valuation reads by warehouse/batch directly, not only by SLE
	# parent. Protect these ranges too and reject unexplained active entries.
	for name in sorted(batch_names):
		masters = _lock_range("Batch", ("name",), (name,), _BATCH_FIELDS)
		if len(masters) != 1 or masters[0].item not in items or (
			name in batch_items and masters[0].item != batch_items[name]
		):
			frappe.throw(_("Stock batch master could not be verified."))
		entries = _lock_range("Serial and Batch Entry", ("warehouse", "batch_no"),
			(warehouse, name), ("parent", "parenttype", "item_code", "docstatus",
				"is_cancelled", "voucher_type", "type_of_transaction"))
		for entry in entries:
			if (
				entry.docstatus == 1 and not cint(entry.is_cancelled) and entry.item_code in items
				and entry.voucher_type != "Pick List" and entry.type_of_transaction in ("Inward", "Outward")
				and (entry.parenttype != "Serial and Batch Bundle" or entry.parent not in active)
			):
				frappe.throw(_("A batch valuation movement has no matching stock ledger entry."))

	lock_tracked_reservations_and_closings(snapshot)


def lock_tracked_reservations_and_closings(snapshot):
	# Shared tracked-stock range contract. Call only after locking the
	# authorized item/warehouse movement ranges.
	items = {item["item_code"] for item in snapshot["items"]}
	warehouse, company = snapshot["warehouse"], snapshot["company"]
	for code in sorted(items):
		reservations = _lock_range("Stock Reservation Entry", ("item_code",), (code,),
			("warehouse", "docstatus", "status", "reserved_qty", "delivered_qty", "transferred_qty", "consumed_qty"))
		# Match native reservation eligibility conservatively: an active
		# reservation blocks the count even if aggregate quantities net to zero.
		for row in reservations:
			if (
				row.warehouse == warehouse and row.docstatus == 1
				and row.status not in ("Closed", "Delivered")
				and (row.reserved_qty or 0) > (row.delivered_qty or 0)
			):
				frappe.throw(_("Release stock reservations before reconciling this count."))

	# Initial posting qualification deliberately excludes stock closing seeds.
	# The native company range prevents a new closing from appearing while
	# the transaction uses native tracked-stock valuation. Extend this only after
	# closing-balance regeneration and cancellation tests are qualified.
	closings = _lock_range("Stock Closing Entry", ("company",), (company,), ("name", "docstatus"))
	if any(row.docstatus == 1 for row in closings):
		frappe.throw(_("Stock Count posting is not available with stock closing balances."))


def _assert_bundle_movement(sle, parents, entries):
	from frappe.utils import flt

	if len(parents) != 1 or not entries:
		frappe.throw(_("Complete stock batch movement evidence could not be verified."))
	bundle = parents[0]
	if (
		bundle.docstatus != 1 or cint(bundle.is_cancelled) or not cint(bundle.has_batch_no)
		or cint(bundle.has_serial_no)
		or any(bundle.get(field) != sle.get(field) for field in (
			"company", "item_code", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no",
		))
	):
		frappe.throw(_("Stock batch bundle does not match its stock ledger entry."))
	precision = min(9, frappe.get_precision("Stock Ledger Entry", "actual_qty"))
	total = 0
	for row in entries:
		if (
			row.parenttype != "Serial and Batch Bundle" or row.parentfield != "entries"
			or row.docstatus != 1 or cint(row.is_cancelled) or row.serial_no or not row.batch_no
			or row.item_code != sle.item_code or row.warehouse != sle.warehouse
			or any(row.get(field) != sle.get(field) for field in ("voucher_type", "voucher_no", "voucher_detail_no"))
			or not row.qty or (row.qty > 0) != (sle.actual_qty > 0)
		):
			frappe.throw(_("Stock batch bundle entry does not match its stock ledger movement."))
		total += row.qty
	if flt(total, precision) != flt(sle.actual_qty, precision) or flt(bundle.total_qty, precision) != flt(total, precision):
		frappe.throw(_("Stock batch bundle quantity does not match its stock ledger movement."))

