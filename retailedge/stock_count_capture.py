"""Scoped ordinary count-sheet import preview and ERPNext barcode resolution.

Neither endpoint writes a count, creates a File, posts stock, or approves a count.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.utils import cint
from frappe.utils.xlsxutils import make_xlsx

from retailedge.stock_count_access import COUNT
from retailedge.stock_count_evidence import resolve_physical_count
from retailedge.stock_count_recount import get_recount
from retailedge.stock_count_sheet_import import HEADERS, read_count_sheet
from retailedge.stock_count_workspace import _assert_revision, _load, _permission


_NO_REVISION = object()


def _editable_sheet(name, modified=_NO_REVISION):
	doc = _load(name)
	if cint(doc.docstatus) or not _permission("write", doc) or get_recount(doc.name):
		frappe.throw(_("You cannot edit this Stock Count."), frappe.PermissionError)
	if not doc.baseline_cutoff or not doc.get("items"):
		frappe.throw(_("Save the selected items before recording physical quantities."))
	if modified is not _NO_REVISION:
		_assert_revision(doc, modified)
	return doc


def _template_rows(doc):
	return [list(HEADERS)] + [
		[doc.name, row.item_code, row.item_name, row.stock_uom,
			row.physical_qty if row.counted else "", row.reason or ""]
		for row in doc.get("items")
	]


@frappe.whitelist()
def download_template(name: str, modified: str):
	doc = _editable_sheet(name, modified)
	# Pinned native make_xlsx writes formula-like strings as literal cells.
	frappe.response["filename"] = "Stock Count Sheet.xlsx"
	frappe.response["filecontent"] = make_xlsx(_template_rows(doc), "Data Import Template").getvalue()
	frappe.response["type"] = "download"


def _preview_rows(doc, content, filename):
	try:
		rows = read_count_sheet(content, filename, len(doc.get("items")))
	except ValueError as exc:
		frappe.throw(str(exc))
	items = {row.item_code: row for row in doc.get("items")}
	seen, quantities = set(), []
	for number, values in rows:
		reference, code, _label, uom, qty, reason = values
		row = items.get(code) if isinstance(code, str) else None
		if reference != doc.name or not row or uom != row.stock_uom:
			frappe.throw(_("Row {0}: count reference, item code or stock unit does not match this count sheet.").format(number))
		if code in seen:
			frappe.throw(_("Row {0}: the item occurs more than once.").format(number))
		seen.add(code)
		if qty is None or (isinstance(qty, str) and not qty.strip()):
			continue  # Blank never clears an existing quantity or means zero.
		if reason is not None and not isinstance(reason, str):
			frappe.throw(_("Row {0}: enter the reason as text.").format(number))
		try:
			_counted, physical_qty = resolve_physical_count(1, qty, row.stock_uom)
		except (frappe.ValidationError, ArithmeticError, ValueError):
			frappe.throw(_("Row {0}: enter a valid, non-negative physical quantity in the stock unit.").format(number))
		quantities.append({
			"item_code": code, "item_name": row.item_name, "stock_uom": row.stock_uom,
			"physical_qty": physical_qty, "reason": reason or "",
			"previous_qty": row.physical_qty if row.counted else None,
		})
	if not quantities:
		frappe.throw(_("Enter at least one physical quantity in the spreadsheet."))
	return {"name": doc.name, "modified": str(doc.modified), "rows": quantities}


@frappe.whitelist(methods=["POST"])
def preview_import():
	"""Called by native FileUploader with its custom method; no File is saved."""
	if frappe.form_dict.get("doctype") != COUNT:
		frappe.throw(_("Select a saved Stock Count."), frappe.PermissionError)
	doc = _editable_sheet(frappe.form_dict.get("docname"))
	content = getattr(frappe.local, "uploaded_file", None)
	filename = getattr(frappe.local, "uploaded_filename", None)
	return _preview_rows(doc, content, filename)


def _can_read_item_table(fieldname, child_doctype):
	# Native get_permitted_fields lists scalar values, not Table fields.
	# Check the effective parent field permlevel separately from child columns.
	meta = frappe.get_meta("Item")
	field = meta.get_field(fieldname)
	if not field or field.fieldtype != "Table" or field.options != child_doctype:
		return False
	user = frappe.session.user
	return user == "Administrator" or field.permlevel in meta.get_permlevel_access("read", user=user)


@frappe.whitelist(methods=["POST"])
def resolve_barcode(name: str, modified: str, barcode: str, mode: str = "find"):
	from erpnext.stock.utils import scan_barcode

	doc = _editable_sheet(name, modified)
	if mode not in {"find", "count"} or not isinstance(barcode, str) or not barcode.strip() or len(barcode) > 140:
		frappe.throw(_("Scan or enter a valid item barcode."))
	barcode = barcode.strip()
	# Native resolver recognises Item, Warehouse, Batch and Serial identifiers.
	# This ordinary count accepts only an exact registered Item Barcode.
	result = scan_barcode(barcode) or {}
	code = result.get("item_code")
	row = next((row for row in doc.get("items") if row.item_code == code), None)
	if not row or result.get("barcode") != barcode or not frappe.has_permission("Item", "read", doc=code, ignore_share_permissions=True):
		frappe.throw(_("This item barcode is not on the saved count sheet."))
	fields = set(get_permitted_fields("Item", user=frappe.session.user, permission_type="read"))
	if "stock_uom" not in fields or not _can_read_item_table("barcodes", "Item Barcode") or not {"barcode", "uom"}.issubset(
		get_permitted_fields("Item Barcode", parenttype="Item", user=frappe.session.user, permission_type="read"),
	):
		frappe.throw(_("You do not have permission to read item barcodes."), frappe.PermissionError)
	item = frappe.get_doc("Item", code)
	if item.disabled or not item.is_stock_item or item.has_batch_no or item.has_serial_no or item.stock_uom != row.stock_uom:
		frappe.throw(_("This item requires a different count or stock unit."))
	# Confirm the current exact barcode mapping rather than trusting the native scan cache.
	matches = [entry for entry in item.get("barcodes") or [] if entry.barcode == barcode]
	if len(matches) != 1:
		frappe.throw(_("The item barcode has changed. Scan a current barcode."))
	scan_uom = matches[0].uom or item.stock_uom
	increment = None
	if mode == "count":
		if scan_uom == item.stock_uom:
			factor = 1
		else:
			if not _can_read_item_table("uoms", "UOM Conversion Detail") or not {"uom", "conversion_factor"}.issubset(
				get_permitted_fields("UOM Conversion Detail", parenttype="Item", user=frappe.session.user, permission_type="read"),
			):
				frappe.throw(_("You do not have permission to read item unit conversions."), frappe.PermissionError)
			factors = [entry.conversion_factor for entry in item.get("uoms") or [] if entry.uom == scan_uom]
			if len(factors) != 1 or not factors[0]:
				frappe.throw(_("No exact stock-unit conversion is configured for this barcode. Find the item and enter the physical quantity."))
			factor = factors[0]
		_counted, increment = resolve_physical_count(1, factor, row.stock_uom)
		if increment <= 0:
			frappe.throw(_("The barcode unit conversion must be positive."))
	return {"item_code": code, "scan_uom": scan_uom, "stock_uom": row.stock_uom, "increment": increment}
