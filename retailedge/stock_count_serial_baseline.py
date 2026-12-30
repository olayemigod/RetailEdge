"""Internal historical serial and serial/batch count baseline.

Native historical stock is authoritative. The independent movement manifest
verifies completeness and historical serial-to-batch identity, not valuation.
No RPC, role grant, persisted count, or stock mutation.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation

import frappe
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
	get_serial_nos_based_on_posting_date,
)
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.utils import get_stock_balance
from frappe import _
from frappe.model import get_permitted_fields
from frappe.permissions import get_user_permissions
from frappe.utils import cint, get_datetime

from retailedge.reporting_batches import batched_names
from retailedge.stock_count_access import _scope_locations, can_access
from retailedge.stock_count_baseline import _prepare_scope, _read_items
from retailedge.stock_count_batch_guard import _rows

_SLE = ("name", "company", "item_code", "warehouse", "posting_datetime", "creation",
	"actual_qty", "serial_no", "batch_no", "serial_and_batch_bundle",
	"voucher_type", "voucher_no", "voucher_detail_no")
_BUNDLE = ("name", "company", "item_code", "warehouse", "docstatus", "is_cancelled",
	"has_serial_no", "has_batch_no", "total_qty", "voucher_type", "voucher_no", "voucher_detail_no")
_ENTRY = ("name", "parent", "parenttype", "parentfield", "docstatus", "is_cancelled",
	"serial_no", "batch_no", "qty", "item_code", "warehouse", "voucher_type", "voucher_no",
	"voucher_detail_no")
_SCOPE = ("company", "item_code", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no")


def _deny():
	frappe.throw(_("You do not have permission to read complete serial count evidence."), frappe.PermissionError)


def _incomplete():
	frappe.throw(_("Complete historical serial quantities could not be verified. Do not use this balance for Stock Count."))


def _number(value):
	try:
		result = Decimal(str(value))
	except (InvalidOperation, TypeError, ValueError):
		_incomplete()
	if not result.is_finite() or result != result.to_integral_value():
		_incomplete()
	return int(result)


def _require_read(doctype, name=None):
	if not frappe.has_permission(doctype, "read", doc=name, ignore_share_permissions=True):
		_deny()


def has_serial_scope_permissions(user, *, mixed):
	if not can_access(user):
		return False
	if user != "Administrator" and any(
		rows for dt, rows in get_user_permissions(user).items()
		if dt not in ("Company", "Branch", "Warehouse")
	):
		return False
	for dt, fields in (
		("Stock Ledger Entry", ("item_code", "warehouse", "actual_qty", "qty_after_transaction",
			"serial_no", "batch_no", "serial_and_batch_bundle")),
		("Serial No", ("item_code", "company", "batch_no")),
		("Serial and Batch Bundle", ("item_code", "warehouse", "company")),
	):
		if not frappe.has_permission(dt, "read", user=user, ignore_share_permissions=True):
			return False
		if not set(fields).issubset(get_permitted_fields(dt, user=user, permission_type="read")):
			return False
	meta = frappe.get_meta("Serial and Batch Bundle")
	table = meta.get_field("entries")
	if not (
		table and table.fieldtype == "Table" and table.options == "Serial and Batch Entry"
		and cint(table.permlevel) in meta.get_permlevel_access("read", user=user)
	):
		return False
	if not {"serial_no", "batch_no", "qty", "warehouse"}.issubset(get_permitted_fields(
		"Serial and Batch Entry", user=user, permission_type="read", parenttype="Serial and Batch Bundle",
	)):
		return False
	if mixed and (
		not frappe.has_permission("Batch", "read", user=user, ignore_share_permissions=True)
		or not {"item", "disabled"}.issubset(get_permitted_fields("Batch", user=user, permission_type="read"))
	):
		return False
	return True


def _check_scope_permissions(user, *, mixed):
	if not has_serial_scope_permissions(user, mixed=mixed):
		_deny()


def _manifest(company, warehouse, item, cutoff, *, mixed):
	"""Strict independent native movement replay, including historical zero lots.

	Do not trust current Serial No.warehouse or Serial No.batch_no for a
	historical balance. Validate every signed movement and native parent.
	"""
	ledger = list(_rows("Stock Ledger Entry", {
		"item_code": item, "warehouse": warehouse, "is_cancelled": 0,
		"posting_datetime": ["<=", cutoff],
	}, _SLE))
	bundles = sorted({r.serial_and_batch_bundle for r in ledger if r.serial_and_batch_bundle})
	parents, children = {}, defaultdict(list)
	for names in batched_names(bundles):
		for parent in _rows("Serial and Batch Bundle", {"name": ["in", names]}, _BUNDLE):
			_require_read("Serial and Batch Bundle", parent.name)
			parents[parent.name] = parent
		for row in _rows("Serial and Batch Entry", {"parent": ["in", names]}, _ENTRY):
			children[row.parent].append(row)
	if set(parents) != set(bundles) or set(children) != set(bundles):
		_incomplete()
	active, history, used, last_movement = {}, set(), set(), {}
	for sle in sorted(ledger, key=lambda r: (get_datetime(r.posting_datetime), get_datetime(r.creation), r.name)):
		qty = _number(sle.actual_qty)
		if sle.company != company or not qty:
			_incomplete()
		sign = 1 if qty > 0 else -1
		bundle = sle.serial_and_batch_bundle
		if bundle:
			parent = parents[bundle]
			if (
				bundle in used or sle.serial_no or sle.batch_no
				or cint(parent.docstatus) != 1 or cint(parent.is_cancelled)
				or not cint(parent.has_serial_no) or bool(cint(parent.has_batch_no)) != mixed
				or any(parent.get(k) != sle.get(k) for k in _SCOPE)
				or _number(parent.total_qty) != qty
			):
				_incomplete()
			used.add(bundle)
			movements = []
			for row in children[bundle]:
				if (
					row.parenttype != "Serial and Batch Bundle" or row.parentfield != "entries"
					or cint(row.docstatus) != 1 or cint(row.is_cancelled)
					or _number(row.qty) != sign
					or any(row.get(k) != sle.get(k) for k in _SCOPE if k != "company")
				):
					_incomplete()
				movements.append((row.serial_no, row.batch_no or ""))
		else:
			movements = [(serial, sle.batch_no or "") for serial in get_serial_nos(sle.serial_no)]
		if len(movements) != abs(qty) or len({serial for serial, _batch in movements}) != len(movements):
			_incomplete()
		for serial, batch in movements:
			if not isinstance(serial, str) or not serial.strip() or bool(batch) != mixed:
				_incomplete()
			stamp = (sle.posting_datetime, sle.creation)
			if last_movement.get(serial) == stamp:
				_incomplete()
			last_movement[serial] = stamp
			history.add((serial, batch))
			if sign == 1:
				if serial in active:
					_incomplete()
				active[serial] = batch
			else:
				if serial not in active or active[serial] != batch:
					_incomplete()
				del active[serial]
	return active, history


def _verify_masters(company, item, history, *, mixed):
	for serial in sorted({serial for serial, _batch in history}):
		_require_read("Serial No", serial)
		master = frappe.db.get_value("Serial No", serial, ["item_code", "company"], as_dict=True)
		if not master or master.item_code != item or master.company != company:
			_incomplete()
	if mixed:
		for batch in sorted({batch for _serial, batch in history}):
			_require_read("Batch", batch)
			master = frappe.db.get_value("Batch", batch, ["item", "disabled"], as_dict=True)
			if not master or master.item != item or cint(master.disabled):
				_incomplete()


def _verify_native(company, warehouse, item, cutoff, active, history, *, mixed):
	native = get_serial_nos_based_on_posting_date(frappe._dict(
		item_code=item, warehouse=warehouse, posting_datetime=cutoff,
	), [])
	if not isinstance(native, list) or len(set(native)) != len(native) or set(native) != set(active):
		_incomplete()
	total = _number(get_stock_balance(item, warehouse, cutoff.date().isoformat(),
		cutoff.time().isoformat(), with_valuation_rate=False))
	if total != len(active):
		_incomplete()
	batch_counts = {}
	if mixed:
		batch_counts = {batch: 0 for _serial, batch in history}
		for batch in active.values():
			batch_counts[batch] += 1
		native_batches = get_batch_qty(item_code=item, warehouse=warehouse, posting_datetime=cutoff,
			for_stock_levels=True, ignore_reserved_stock=True, do_not_check_future_batches=True,
			consider_negative_batches=True)
		if not isinstance(native_batches, list):
			_incomplete()
		actual = {}
		for row in native_batches:
			if row.get("warehouse") != warehouse or row.get("batch_no") in actual:
				_incomplete()
			actual[row.get("batch_no")] = _number(row.get("qty"))
		if actual != batch_counts:
			_incomplete()
	return total, batch_counts


def read_serial_count_baseline(*, company, branch, warehouse, as_at_date, item_codes, frozen_cutoff=None):
	"""Count selected serial-only and combined serial/batch items at one date.

	Expected serials are those physically in the selected warehouse at the
	cutoff. Historical absent serials are retained internally for the evidence
	guard; they are not offered as expected stock or approved gains.
	"""
	user = frappe.session.user
	if not can_access(user):
		_deny()
	company, branch, warehouse, cutoff, codes, _ = _prepare_scope(
		company, branch, warehouse, as_at_date, item_codes, frozen_cutoff,
	)
	if user != "Administrator" and warehouse not in _scope_locations(company, user).get(branch, set()):
		_deny()
	items = _read_items(codes, serial_only=True)
	for item in items:
		code = item["item_code"]
		_require_read("Item", code)
		mixed = bool(cint(frappe.db.get_value("Item", code, "has_batch_no")))
		_check_scope_permissions(user, mixed=mixed)
		active, history = _manifest(company, warehouse, code, cutoff, mixed=mixed)
		_verify_masters(company, code, history, mixed=mixed)
		total, batches = _verify_native(company, warehouse, code, cutoff, active, history, mixed=mixed)
		item.update({
			"has_batch_no": int(mixed), "system_qty": total,
			"serials": [{"serial_no": serial, "batch_no": batch, "system_qty": 1}
				for serial, batch in sorted(active.items())],
			"historical_identities": [{"serial_no": serial, "batch_no": batch}
				for serial, batch in sorted(history)],
			"batches": [{"batch_no": batch, "system_qty": qty} for batch, qty in sorted(batches.items())],
		})
	return {"company": company, "branch": branch, "warehouse": warehouse,
		"as_at_date": cutoff.date().isoformat(), "cutoff": cutoff.isoformat(), "items": items}
