"""Frozen serial identity evidence and internal transaction lock qualification."""
from __future__ import annotations

import hashlib
import hmac
from collections import defaultdict

import frappe
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from frappe import _
from frappe.utils import cint, get_datetime
from frappe.utils.password import get_encryption_key

from retailedge.reporting_batches import batched_names
from retailedge.stock_count_batch_guard import (
	_add, _rows, _locked_rows, _lock_range, _TRACKING_FIELDS, _BUNDLE_FIELDS, _ENTRY_FIELDS, _BATCH_FIELDS,
	lock_tracked_reservations_and_closings, read_batch_ledger_guard,
)
from retailedge.stock_count_movement_guard import lock_ledger_ranges

_SERIAL_FIELDS = ("name", "item_code", "company", "warehouse", "batch_no", "status")


def read_serial_ledger_guard(snapshot, *, locked=False):
	# Reuse the already qualified native ledger, bundle and batch master
	# digest. The serial domain additionally binds the historical identity
	# map and all linked serial masters, including later/cancelled movements.
	# Neither hash authorizes a stock posting transaction.
	tracked = read_batch_ledger_guard(snapshot, locked=True) if locked else read_batch_ledger_guard(snapshot)
	read_rows = _locked_rows if locked else _rows
	digest = hmac.new(get_encryption_key().encode(), digestmod=hashlib.sha256)
	_add(digest, "serial-count-v1", tracked["fingerprint"])
	serials, bundles = set(), set()
	for item in sorted(snapshot["items"], key=lambda row: row["item_code"]):
		_add(digest, "serial-baseline", [item["item_code"], item["has_batch_no"],
			item["serials"], item["historical_identities"]])
		serials.update(row["serial_no"] for row in item["historical_identities"])
	for codes in batched_names(sorted(item["item_code"] for item in snapshot["items"])):
		for row in read_rows("Stock Ledger Entry", {"company": snapshot["company"],
			"warehouse": snapshot["warehouse"], "item_code": ["in", codes]},
			("name", "serial_no", "serial_and_batch_bundle")):
			serials.update(get_serial_nos(row.serial_no))
			if row.serial_and_batch_bundle:
				bundles.add(row.serial_and_batch_bundle)
	for names in batched_names(sorted(bundles)):
		for row in read_rows("Serial and Batch Entry", {"parent": ["in", names],
			"parenttype": "Serial and Batch Bundle", "parentfield": "entries"},
			("name", "serial_no")):
			if row.serial_no:
				serials.add(row.serial_no)
	for names in batched_names(sorted(serials)):
		# Hash the complete expected name set, so absence or deletion
		# of a native serial master changes the fingerprint.
		_add(digest, "serial-master-scope", names)
		for row in read_rows("Serial No", {"name": ["in", names]}, _SERIAL_FIELDS):
			_add(digest, "serial-master", [row.get(field) for field in _SERIAL_FIELDS])
	return {"fingerprint": digest.hexdigest(), "later_movements": tracked["later_movements"]}


def _invalid_movement():
	frappe.throw(_("Complete serial stock movement evidence could not be verified."))


def assert_serial_bundle_movement(sle, parents, entries, *, serial_batches=None):
	"""Prove exact submitted signed serial identities for a native SLE.

	Combined tracking requires the exact independently verified serial-to-batch
	map. Absence of a map means serial-only, never an unverified mixed bundle.
	"""
	if len(parents) != 1 or not entries:
		_invalid_movement()
	bundle = parents[0]
	serial_batches = serial_batches or {}
	direction = "Inward" if sle.actual_qty > 0 else "Outward"
	if (
		not sle.actual_qty or bundle.name != sle.serial_and_batch_bundle
		or bundle.docstatus != 1 or cint(bundle.is_cancelled)
		or not cint(bundle.has_serial_no) or bool(cint(bundle.has_batch_no)) != bool(serial_batches)
		or bundle.type_of_transaction != direction
		or bundle.total_qty != sle.actual_qty
		or not bundle.posting_datetime or not sle.posting_datetime
		or get_datetime(bundle.posting_datetime) != get_datetime(sle.posting_datetime)
		or any(bundle.get(field) != sle.get(field) for field in (
			"company", "item_code", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no",
		))
	):
		_invalid_movement()
	serials = set()
	for entry in entries:
		if (
			entry.parent != bundle.name or entry.parenttype != "Serial and Batch Bundle"
			or entry.parentfield != "entries" or entry.docstatus != 1 or cint(entry.is_cancelled)
			or not entry.serial_no or entry.serial_no in serials
			or (entry.batch_no or "") != serial_batches.get(entry.serial_no, "")
			or (serial_batches and entry.serial_no not in serial_batches)
			or entry.qty != (1 if sle.actual_qty > 0 else -1)
			or entry.type_of_transaction != direction
			or not entry.posting_datetime
			or get_datetime(entry.posting_datetime) != get_datetime(sle.posting_datetime)
			or any(entry.get(field) != sle.get(field) for field in (
				"item_code", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no",
			))
		):
			_invalid_movement()
		serials.add(entry.serial_no)
	if len(serials) != abs(sle.actual_qty):
		_invalid_movement()
	return serials


def lock_serial_posting_scope(snapshot):
	"""Acquire native current-read ranges; no posting is authorized here.

	The native per-serial cost engine reads submitted child entries by
	warehouse and serial independently of SLE. Lock that indexed range,
	the linked parent and child ranges, and all known Serial No masters.
	Require a complete bundle-native manifest, with additional native batch
	master and indexed child ranges for combined tracking. Never create a
	missing index or broaden to table locks.
	"""
	items = {item["item_code"]: item for item in snapshot["items"]}
	if not items:
		_invalid_movement()
	warehouse, company = snapshot["warehouse"], snapshot["company"]
	serial_items, serial_batches, batch_items = {}, {}, {}
	batch_maps = defaultdict(dict)
	present = set()
	for code, item in sorted(items.items()):
		mixed = bool(cint(item.get("has_batch_no")))
		for batch in item["batches"]:
			name = batch["batch_no"]
			if not mixed or not name or batch_items.setdefault(name, code) != code:
				_invalid_movement()
		for row in item["historical_identities"]:
			serial, batch = row["serial_no"], row["batch_no"] or ""
			if not serial or bool(batch) != mixed or serial in serial_items:
				_invalid_movement()
			if batch and batch_items.get(batch) != code:
				_invalid_movement()
			serial_items[serial] = code
			serial_batches[serial] = batch
			if batch:
				batch_maps[code][serial] = batch
		for row in item["serials"]:
			serial = row["serial_no"]
			if (serial_items.get(serial) != code or (row["batch_no"] or "") != serial_batches.get(serial)
				or serial in present or row["system_qty"] != 1):
				_invalid_movement()
			present.add(serial)
	lock_ledger_ranges(snapshot)
	active, bundles = {}, set()
	all_serials = dict(serial_items)
	for codes in batched_names(sorted(items)):
		for row in _locked_rows("Stock Ledger Entry", {
			"item_code": ["in", codes], "warehouse": warehouse,
		}, _TRACKING_FIELDS + ("actual_qty", "posting_datetime", "voucher_type", "voucher_no", "voucher_detail_no")):
			if row.company != company:
				_invalid_movement()
			bundle = row.serial_and_batch_bundle
			if bundle:
				bundles.add(bundle)
			mixed = bool(cint(items[row.item_code].get("has_batch_no")))
			if cint(row.is_cancelled):
				for serial in get_serial_nos(row.serial_no):
					if (all_serials.setdefault(serial, row.item_code) != row.item_code
						or bool(row.batch_no) != mixed
						or serial_batches.setdefault(serial, row.batch_no or "") != (row.batch_no or "")):
						_invalid_movement()
				if row.batch_no and batch_items.setdefault(row.batch_no, row.item_code) != row.item_code:
					_invalid_movement()
				continue
			if (not bundle or row.serial_no or row.batch_no or not cint(row.has_serial_no)
				or bool(cint(row.has_batch_no)) != mixed):
				_invalid_movement()
			if bundle in active:
				_invalid_movement()
			active[bundle] = row

	# Include cancelled bundle parents/children in the locks and digest.
	# Their serials still require master/range protection if they exist.
	active_entries = set()
	for name in sorted(bundles):
		parents = _lock_range("Serial and Batch Bundle", ("name",), (name,), _BUNDLE_FIELDS)
		entries = _lock_range("Serial and Batch Entry", ("parent",), (name,), _ENTRY_FIELDS + ("docstatus",))
		if name in active:
			sle = active[name]
			if any(serial_items.get(serial) != sle.item_code for serial in
				assert_serial_bundle_movement(sle, parents, entries, serial_batches=batch_maps.get(sle.item_code))):
				_invalid_movement()
			active_entries.update(row.name for row in entries)
		for entry in entries:
			if entry.batch_no and not entry.serial_no:
				_invalid_movement()
			if entry.serial_no:
				batch = entry.batch_no or ""
				if (entry.item_code not in items or all_serials.setdefault(entry.serial_no, entry.item_code) != entry.item_code
					or bool(batch) != bool(cint(items[entry.item_code].get("has_batch_no")))
					or serial_batches.setdefault(entry.serial_no, batch) != batch
					or (batch and batch_items.setdefault(batch, entry.item_code) != entry.item_code)):
					_invalid_movement()

	for serial, code in sorted(all_serials.items()):
		masters = _lock_range("Serial No", ("name",), (serial,), _SERIAL_FIELDS)
		if (
			len(masters) != 1 or masters[0].item_code != code or masters[0].company != company
			or (masters[0].batch_no or "") != serial_batches.get(serial, "")
			or (serial in present and (masters[0].warehouse != warehouse or masters[0].status != "Active"))
			or (serial not in present and masters[0].warehouse == warehouse)
		):
			_invalid_movement()
		entries = _lock_range("Serial and Batch Entry", ("warehouse", "serial_no"), (warehouse, serial),
			("name", "parent", "parenttype", "item_code", "docstatus", "is_cancelled",
				"voucher_type", "type_of_transaction", "qty"))
		for entry in entries:
			# Native valuation does not filter voucher_type. Reject
			# any unlinked submitted active movement, even a pick
			# bundle, until its reservation lifecycle is qualified.
			if (
				entry.docstatus == 1 and not cint(entry.is_cancelled)
				and entry.type_of_transaction in ("Inward", "Outward")
				and (entry.item_code != code or entry.parenttype != "Serial and Batch Bundle"
					or entry.name not in active_entries)
			):
				_invalid_movement()
	# Native mixed quantity parity reads batches as well as serials. Lock
	# every historical/cancelled batch, including zero-balance identities,
	# and the same indexed batch ranges used by native batch valuation.
	for batch, code in sorted(batch_items.items()):
		masters = _lock_range("Batch", ("name",), (batch,), _BATCH_FIELDS)
		if len(masters) != 1 or masters[0].item != code or cint(masters[0].disabled):
			_invalid_movement()
		entries = _lock_range("Serial and Batch Entry", ("warehouse", "batch_no"), (warehouse, batch),
			("name", "parent", "parenttype", "item_code", "serial_no", "docstatus", "is_cancelled", "type_of_transaction"))
		for entry in entries:
			if (entry.docstatus == 1 and not cint(entry.is_cancelled)
				and entry.type_of_transaction in ("Inward", "Outward")
				and (entry.item_code != code or entry.parenttype != "Serial and Batch Bundle"
					or entry.name not in active_entries or serial_batches.get(entry.serial_no) != batch)):
				_invalid_movement()
	lock_tracked_reservations_and_closings(snapshot)
