"""Independent, default-off serial count quantity access."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe.model import get_permitted_fields
from frappe.utils import cint

from retailedge.stock_count_access import COUNT, COUNT_ITEM, SERIAL_BASIS, can_access, count_basis
from retailedge.stock_count_batch_access import _has_items_table_access
from retailedge.stock_count_serial_baseline import _check_scope_permissions
from retailedge.stock_count_versions import _PRIVATE_FIELDS


def serial_capture_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_serial_capture_enabled", 0)))


def serial_read_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_serial_read_enabled", 0)))


def serial_write_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_serial_write_enabled", 0)))


def can_read_serial_counts(user):
	if not serial_capture_enabled():
		return False
	if user == "Administrator":
		return True
	if not serial_read_enabled() or not can_access(user) or user != frappe.session.user:
		return False
	if not frappe.has_permission(COUNT, "read", user=user, ignore_share_permissions=True):
		return False
	try:
		_check_scope_permissions(user, mixed=False)
	except frappe.PermissionError:
		return False
	if not _has_items_table_access(user, "read"):
		return False
	if not {"item_code", "serial_no", "batch_no", "item_name", "stock_uom", "system_qty",
		"counted", "physical_qty", "variance_qty", "reason", "counted_by", "counted_on"}.issubset(
			get_permitted_fields(COUNT_ITEM, parenttype=COUNT, user=user, permission_type="read")
	):
		return False
	return not frappe.db.exists("DocShare", {"share_doctype": ["in", [COUNT, COUNT_ITEM]]})


def can_read_mixed_serials(user):
	if user == "Administrator":
		return True
	return bool(frappe.has_permission("Batch", "read", user=user, ignore_share_permissions=True)
		and {"item", "disabled"}.issubset(get_permitted_fields("Batch", user=user, permission_type="read")))


def can_capture_serial_counts(user):
	if not can_read_serial_counts(user):
		return False
	if user == "Administrator":
		return True
	return (
		serial_write_enabled()
		and any(frappe.has_permission(COUNT, action, user=user, ignore_share_permissions=True)
			for action in ("create", "write"))
		and _has_items_table_access(user, "write")
		and {"company", "branch", "warehouse", "as_at_date", "notes"}.issubset(
			get_permitted_fields(COUNT, user=user, permission_type="write")
		)
		and {"item_code", "counted", "physical_qty", "reason"}.issubset(
			get_permitted_fields(COUNT_ITEM, parenttype=COUNT, user=user, permission_type="write")
		)
	)


_SERIAL_CAPTURE = ContextVar("retailedge_serial_capture", default=None)


@contextmanager
def serial_capture_context(name=""):
	token = _SERIAL_CAPTURE.set((frappe.session.user, name or ""))
	try:
		yield
	finally:
		_SERIAL_CAPTURE.reset(token)


def capture_context_matches(doc, user, ptype):
	if count_basis(doc) != SERIAL_BASIS or user != frappe.session.user or not can_capture_serial_counts(user):
		return False
	if ptype == "create":
		return (_SERIAL_CAPTURE.get() == (user, "") and doc.is_new()
			and not (doc.get("name") and frappe.db.exists(COUNT, doc.name)))
	return ptype == "write" and bool(doc.get("name")) and _SERIAL_CAPTURE.get() == (user, doc.name)


def can_edit_serial_count(doc):
	if cint(doc.docstatus) or not can_capture_serial_counts(frappe.session.user):
		return False
	with serial_capture_context(doc.name):
		return bool(frappe.has_permission(COUNT, "write", doc=doc, ignore_share_permissions=True))


def readable_serial_names(user, scope_condition):
	"""One complete scoped identity scan; any inaccessible row denies the sheet.

	Current Serial No warehouse/batch are not historical evidence. Validate
	the native master item/company and the historical row's Batch master.
	"""
	table = f"`tab{COUNT}`"
	unsafe = " OR ".join(
		"LOCATE(" + frappe.db.escape('"' + field + '"') + ", audit.`data`) > 0"
		for field in sorted(_PRIVATE_FIELDS)
	)
	rows = frappe.db.sql(
		f"""
		SELECT DISTINCT {table}.`name` AS count_name, {table}.`company`,
			child.`item_code`, child.`serial_no`, child.`batch_no`,
			serial.`item_code` AS serial_item, serial.`company` AS serial_company,
			batch.`item` AS batch_item
		FROM {table}
		LEFT JOIN `tab{COUNT_ITEM}` child ON child.`parent` = {table}.`name`
			AND child.`parenttype` = %(count)s AND child.`parentfield` = 'items'
		LEFT JOIN `tabSerial No` serial ON serial.`name` = child.`serial_no`
		LEFT JOIN `tabBatch` batch ON batch.`name` = child.`batch_no`
		WHERE ({scope_condition}) AND {table}.`count_basis` = 'Serial'
			AND {table}.`quantity_only` = 1 AND {table}.`docstatus` = 0
			AND NOT EXISTS (
				SELECT 1 FROM `tabVersion` audit
				WHERE audit.`ref_doctype` = %(count)s AND audit.`docname` = {table}.`name`
					AND (COALESCE(JSON_VALID(audit.`data`), 0) = 0 OR {unsafe})
			)
		""", {"count": COUNT}, as_dict=True,
	)
	allowed, denied = set(), set()
	checked = {}
	mixed = can_read_mixed_serials(user)

	def permitted(doctype, name):
		key = (doctype, name)
		if key not in checked:
			checked[key] = bool(name and frappe.db.exists(doctype, name)
				and frappe.has_permission(doctype, "read", doc=name, user=user, ignore_share_permissions=True))
		return checked[key]

	for row in rows:
		if (
			not row.item_code or not row.serial_no or row.serial_item != row.item_code
			or row.serial_company != row.company
			or not permitted("Item", row.item_code) or not permitted("Serial No", row.serial_no)
			or (row.batch_no and (not mixed or row.batch_item != row.item_code
				or not permitted("Batch", row.batch_no)))
		):
			denied.add(row.count_name)
		else:
			allowed.add(row.count_name)
	return sorted(allowed - denied)
