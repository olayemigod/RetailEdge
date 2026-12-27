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
from retailedge.stock_count_movement_guard import read_ledger_guard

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


def read_batch_ledger_guard(snapshot):
	"""Extend native SLE evidence with linked tracking records at all dates.

	Only call with the internally authorized batch baseline. Read complete
	linked rows without permission-based omissions; return only a keyed digest.
	This is a detection guard, NOT a native bundle/range posting lock.
	"""
	ordinary = read_ledger_guard(snapshot)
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
		for row in _rows("Stock Ledger Entry", {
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
		for row in _rows("Serial and Batch Bundle", {"name": ["in", names]}, _BUNDLE_FIELDS):
			found_bundles.add(row["name"])
			_add(digest, "bundle", [row.get(field) for field in _BUNDLE_FIELDS])
		for row in _rows("Serial and Batch Entry", {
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
		for row in _rows("Batch", {"name": ["in", names]}, _BATCH_FIELDS):
			_add(digest, "batch", [row.get(field) for field in _BATCH_FIELDS])
	return {"fingerprint": digest.hexdigest(), "later_movements": ordinary["later_movements"]}
