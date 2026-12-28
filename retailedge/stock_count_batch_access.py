"""Read-only access to saved batch quantity evidence; no permission grants."""

from __future__ import annotations

import frappe
from frappe.model import get_permitted_fields
from frappe.permissions import get_user_permissions
from frappe.utils import cint

from retailedge.stock_count_access import COUNT, COUNT_ITEM, can_access
from retailedge.stock_count_versions import _PRIVATE_FIELDS

# Until link-restricted identity and historical voucher parity is qualified,
# accept only the existing operational location restrictions.
_LOCATION_RESTRICTIONS = frozenset({"Company", "Branch", "Warehouse"})


def batch_read_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_batch_read_enabled", 0)))


def can_read_batch_counts(user):
	from retailedge.stock_count_batch_capture import batch_capture_enabled

	if not batch_capture_enabled():
		return False
	if user == "Administrator":
		return True
	if not batch_read_enabled() or not can_access(user):
		return False
	if any(rows for key, rows in get_user_permissions(user).items() if key not in _LOCATION_RESTRICTIONS):
		return False
	if not frappe.has_permission(COUNT, "read", user=user, ignore_share_permissions=True):
		return False
	# Native role and field access, not merely Batch Link select permission.
	for doctype, fields in (
		("Item", {"item_name", "stock_uom"}),
		("Batch", {"item", "disabled"}),
		("Stock Ledger Entry", {"item_code", "warehouse", "actual_qty", "qty_after_transaction"}),
		("Serial and Batch Bundle", {"item_code", "warehouse", "company"}),
	):
		if not frappe.has_permission(doctype, "read", user=user, ignore_share_permissions=True):
			return False
		if not fields.issubset(get_permitted_fields(doctype, user=user, permission_type="read")):
			return False
	if not {"batch_no", "qty", "warehouse"}.issubset(get_permitted_fields(
		"Serial and Batch Entry", parenttype="Serial and Batch Bundle", user=user, permission_type="read",
	)):
		return False
	if not {"item_code", "batch_no", "item_name", "stock_uom", "system_qty", "counted",
		"physical_qty", "variance_qty", "reason", "counted_by", "counted_on"}.issubset(
			get_permitted_fields(COUNT_ITEM, parenttype=COUNT, user=user, permission_type="read")
	):
		return False
	# A legacy explicit share may bypass a native controller's denial. Never
	# widen access on a site carrying such shares; no legacy share is deleted.
	return not frappe.db.exists("DocShare", {"share_doctype": ["in", [COUNT, COUNT_ITEM]]})


def readable_batch_names(user, scope_condition):
	"""Return exact persisted eligible parents within a server-generated scope.

	One complete distinct-identity scan, not a capped or permission-blind
	list. Check actual native Item/Batch documents once per distinct identity.
	Use the same predicate for list and exact document access. The initial
	read-only gate is deliberately off pending large-register qualification.
	"""
	table = f"`tab{COUNT}`"
	# Native Desk history reads Version.data without field-level filtering.
	# Conservatively exclude legacy or malformed history instead of rewriting it.
	unsafe_history = " OR ".join(
		"LOCATE(" + frappe.db.escape('"' + field + '"') + ", audit.`data`) > 0"
		for field in sorted(_PRIVATE_FIELDS)
	)
	rows = frappe.db.sql(
		f"""
		SELECT DISTINCT {table}.`name` AS count_name,
			child.`item_code`, child.`batch_no`, batch.`item` AS batch_item
		FROM {table}
		LEFT JOIN `tab{COUNT_ITEM}` child ON child.`parent` = {table}.`name`
			AND child.`parenttype` = %(count)s AND child.`parentfield` = 'items'
		LEFT JOIN `tabBatch` batch ON batch.`name` = child.`batch_no`
		WHERE ({scope_condition}) AND {table}.`count_basis` = 'Batch'
			AND {table}.`quantity_only` = 1 AND {table}.`docstatus` = 0
			AND NOT EXISTS (
				SELECT 1 FROM `tabVersion` audit
				WHERE audit.`ref_doctype` = %(count)s AND audit.`docname` = {table}.`name`
					AND (COALESCE(JSON_VALID(audit.`data`), 0) = 0 OR {unsafe_history})
			)
		""",
		{"count": COUNT}, as_dict=True,
	)
	allowed, denied = set(), set()
	checked = {}

	def permitted(doctype, name):
		key = (doctype, name)
		if key not in checked:
			checked[key] = bool(
				name and frappe.db.exists(doctype, name)
				and frappe.has_permission(doctype, "read", doc=name, user=user, ignore_share_permissions=True)
			)
		return checked[key]

	for row in rows:
		if (not row.item_code or not row.batch_no or row.batch_item != row.item_code
			or not permitted("Item", row.item_code) or not permitted("Batch", row.batch_no)):
			denied.add(row.count_name)
		else:
			allowed.add(row.count_name)
	return sorted(allowed - denied)
