"""Independent, default-off serial count quantity access."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe.model import get_permitted_fields
from frappe.utils import cint

from retailedge.stock_count_access import COUNT, COUNT_ITEM, SERIAL_BASIS, can_access, can_view_valuation, count_basis
from retailedge.stock_count_batch_access import _has_items_table_access
from retailedge.stock_count_serial_baseline import has_serial_scope_permissions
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
	if not has_serial_scope_permissions(user, mixed=False):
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


def serial_review_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_serial_review_enabled", 0)))


def can_review_serial_counts(user):
	if not serial_review_enabled() or not can_read_serial_counts(user) or not can_view_valuation(user):
		return False
	if not frappe.has_permission(COUNT, "submit", user=user, ignore_share_permissions=True):
		return False
	# The serial baseline predicate already requires native bundle table
	# read permission and the complete historical identity fields.
	return (
		{"use_serial_no_wise_valuation"}.issubset(
			get_permitted_fields("Item", user=user, permission_type="read"))
		and {"valuation_rate", "stock_value_difference"}.issubset(
			get_permitted_fields("Stock Ledger Entry", user=user, permission_type="read"))
		and {"avg_rate", "total_amount"}.issubset(
			get_permitted_fields("Serial and Batch Bundle", user=user, permission_type="read"))
		and {"incoming_rate", "stock_value_difference"}.issubset(get_permitted_fields(
			"Serial and Batch Entry", parenttype="Serial and Batch Bundle", user=user, permission_type="read"))
	)


_SERIAL_REVIEW = ContextVar("retailedge_serial_review", default=None)


@contextmanager
def serial_review_context(name):
	token = _SERIAL_REVIEW.set((frappe.session.user, name))
	try:
		yield
	finally:
		_SERIAL_REVIEW.reset(token)


def review_context_matches(doc, user, ptype):
	return bool(
		count_basis(doc) == SERIAL_BASIS and ptype in ("write", "submit")
		and user == frappe.session.user and doc.get("name")
		and _SERIAL_REVIEW.get() == (user, doc.name)
		and can_review_serial_counts(user)
		and frappe.db.get_value(COUNT, doc.name, "docstatus") == 0
	)


def can_submit_serial_count(doc):
	if cint(doc.docstatus) or not can_review_serial_counts(frappe.session.user):
		return False
	with serial_review_context(doc.name):
		return all(frappe.has_permission(COUNT, action, doc=doc, ignore_share_permissions=True)
			for action in ("write", "submit"))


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
			sn.`item_code` AS serial_item, sn.`company` AS serial_company,
			batch.`item` AS batch_item
		FROM {table}
		LEFT JOIN `tab{COUNT_ITEM}` child ON child.`parent` = {table}.`name`
			AND child.`parenttype` = %(count)s AND child.`parentfield` = 'items'
		LEFT JOIN `tabSerial No` sn ON sn.`name` = child.`serial_no`
		LEFT JOIN `tabBatch` batch ON batch.`name` = child.`batch_no`
		WHERE ({scope_condition}) AND {table}.`count_basis` = 'Serial'
			AND {table}.`quantity_only` = 1 AND {table}.`docstatus` IN (0, 1)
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
