"""Frozen serial identity evidence; internal, non-posting guard."""
from __future__ import annotations

import hashlib
import hmac

from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from frappe.utils.password import get_encryption_key

from retailedge.reporting_batches import batched_names
from retailedge.stock_count_batch_guard import _add, _rows, read_batch_ledger_guard

_SERIAL_FIELDS = ("name", "item_code", "company", "warehouse", "batch_no", "status")


def read_serial_ledger_guard(snapshot):
	# Reuse the already qualified native ledger, bundle and batch master
	# digest. The serial domain additionally binds the historical identity
	# map and all linked serial masters, including later/cancelled movements.
	# Neither hash authorizes a stock posting transaction.
	tracked = read_batch_ledger_guard(snapshot)
	digest = hmac.new(get_encryption_key().encode(), digestmod=hashlib.sha256)
	_add(digest, "serial-count-v1", tracked["fingerprint"])
	serials, bundles = set(), set()
	for item in sorted(snapshot["items"], key=lambda row: row["item_code"]):
		_add(digest, "serial-baseline", [item["item_code"], item["has_batch_no"],
			item["serials"], item["historical_identities"]])
		serials.update(row["serial_no"] for row in item["historical_identities"])
	for codes in batched_names(sorted(item["item_code"] for item in snapshot["items"])):
		for row in _rows("Stock Ledger Entry", {"company": snapshot["company"],
			"warehouse": snapshot["warehouse"], "item_code": ["in", codes]},
			("name", "serial_no", "serial_and_batch_bundle")):
			serials.update(get_serial_nos(row.serial_no))
			if row.serial_and_batch_bundle:
				bundles.add(row.serial_and_batch_bundle)
	for names in batched_names(sorted(bundles)):
		for row in _rows("Serial and Batch Entry", {"parent": ["in", names],
			"parenttype": "Serial and Batch Bundle", "parentfield": "entries"},
			("name", "serial_no")):
			if row.serial_no:
				serials.add(row.serial_no)
	for names in batched_names(sorted(serials)):
		# Hash the complete expected name set, so absence or deletion
		# of a native serial master changes the fingerprint.
		_add(digest, "serial-master-scope", names)
		for row in _rows("Serial No", {"name": ["in", names]}, _SERIAL_FIELDS):
			_add(digest, "serial-master", [row.get(field) for field in _SERIAL_FIELDS])
	return {"fingerprint": digest.hexdigest(), "later_movements": tracked["later_movements"]}
