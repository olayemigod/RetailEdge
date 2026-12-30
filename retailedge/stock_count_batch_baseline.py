"""Internal batch-only historical quantity evidence. Not an RPC or posting API."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import frappe
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.stock.utils import get_stock_balance
from frappe import _
from frappe.model import get_permitted_fields
from frappe.permissions import get_user_permissions
from frappe.utils import cint, flt

from retailedge.stock_count_access import _scope_locations, can_access
from retailedge.stock_count_baseline import _prepare_scope, _read_items


def _deny():
	frappe.throw(_("You do not have permission to read complete batch count evidence."), frappe.PermissionError)


def _incomplete():
	frappe.throw(_("Complete historical batch quantities could not be verified. Do not use this balance for Stock Count."))


def _quantity(value):
	try:
		number = Decimal(str(value))
	except (InvalidOperation, TypeError, ValueError):
		_incomplete()
	if not number.is_finite() or number < 0:
		_incomplete()
	return number


def _require_unshared_read(doctype, name=None):
	if not frappe.has_permission(doctype, "read", doc=name, ignore_share_permissions=True):
		_deny()


def _historical_identities(company, warehouse, item_code, cutoff):
	"""Identity coverage check only: quantities come from ERPNext's native APIs.

	Do not join Batch here: a missing/disabled master must not disappear from
	the identity universe, including when its net quantity is zero. Do not
	count both representations of the same ledger row.
	"""
	rows = frappe.db.sql(
		"""
		SELECT DISTINCT sle.company, sle.batch_no AS legacy_batch,
			COALESCE(sle.serial_and_batch_bundle, '') != '' AS has_bundle,
			sle.serial_no AS legacy_serial, entry.batch_no,
			entry.serial_no, entry.warehouse
		FROM `tabStock Ledger Entry` sle
		LEFT JOIN `tabSerial and Batch Entry` entry
			ON entry.parent = sle.serial_and_batch_bundle
			AND entry.parenttype = 'Serial and Batch Bundle'
		WHERE sle.item_code = %(item_code)s AND sle.warehouse = %(warehouse)s
			AND sle.is_cancelled = 0 AND sle.posting_datetime <= %(cutoff)s
		""",
		{"item_code": item_code, "warehouse": warehouse, "cutoff": cutoff},
		as_dict=True,
	)
	identities = set()
	for row in rows:
		if row.company != company or row.legacy_serial or row.serial_no:
			_incomplete()
		if row.has_bundle:
			if row.legacy_batch or not row.batch_no or row.warehouse != warehouse:
				_incomplete()
			identities.add(row.batch_no)
		else:
			if not row.legacy_batch or row.batch_no:
				_incomplete()
			identities.add(row.legacy_batch)
	return identities


def _verify_master(batch_no, item_code):
	_require_unshared_read("Batch", batch_no)
	master = frappe.db.get_value("Batch", batch_no, ["item", "disabled"], as_dict=True)
	if not master or master.get("item") != item_code or cint(master.get("disabled")):
		_incomplete()


def read_batch_count_baseline(*, company, branch, warehouse, as_at_date, item_codes, frozen_cutoff=None):
	"""Read the complete historical identity set for selected batch-only items.

	Existing ledger identities only; this is neither a count document nor a
	warehouse-wide inventory certification. No cost, physical count, stock
	movement, permission grant, or tracked posting is implemented here.
	"""
	user = frappe.session.user
	if not can_access(user):
		_deny()
	if user != "Administrator":
		restrictions = get_user_permissions(user)
		if any(restrictions.get(dt) for dt in (
			"Batch", "Stock Ledger Entry", "Serial and Batch Bundle", "Serial and Batch Entry",
		)):
			_deny()
	company, branch, warehouse, cutoff, codes, _ledger_fields = _prepare_scope(
		company, branch, warehouse, as_at_date, item_codes, frozen_cutoff,
	)
	if user != "Administrator" and warehouse not in _scope_locations(company, user).get(branch, set()):
		_deny()
	for doctype in ("Stock Ledger Entry", "Batch"):
		_require_unshared_read(doctype)
	if not {"item", "disabled"}.issubset(get_permitted_fields("Batch", user=user, permission_type="read")):
		_deny()
	items = _read_items(codes, batch_only=True)
	for row in items:
		_require_unshared_read("Item", row["item_code"])

	precision = frappe.get_precision("Stock Ledger Entry", "actual_qty")
	posting_date, posting_time = cutoff.date().isoformat(), cutoff.time().isoformat()
	for row in items:
		code = row["item_code"]
		expected = _historical_identities(company, warehouse, code, cutoff)
		for batch_no in sorted(expected):
			_verify_master(batch_no, code)
		native = get_batch_qty(
			item_code=code, warehouse=warehouse, posting_datetime=cutoff,
			for_stock_levels=True, ignore_reserved_stock=True,
			do_not_check_future_batches=True, consider_negative_batches=True,
		)
		if not isinstance(native, list):
			_incomplete()
		batches = {}
		for entry in native:
			if not isinstance(entry, dict):
				_incomplete()
			batch_no = entry.get("batch_no")
			if (
				not isinstance(batch_no, str) or batch_no not in expected
				or batch_no in batches or entry.get("warehouse") != warehouse
			):
				_incomplete()
			batches[batch_no] = _quantity(entry.get("qty"))
		if set(batches) != expected:
			_incomplete()
		total = _quantity(get_stock_balance(
			code, warehouse, posting_date, posting_time, with_valuation_rate=False,
		))
		if flt(sum(batches.values(), Decimal(0)), precision) != flt(total, precision):
			_incomplete()
		row["system_qty"] = float(total)
		row["batches"] = [
			{"batch_no": batch_no, "system_qty": float(qty)}
			for batch_no, qty in sorted(batches.items())
		]
	return {
		"company": company, "branch": branch, "warehouse": warehouse,
		"as_at_date": posting_date, "cutoff": cutoff.isoformat(), "items": items,
	}
