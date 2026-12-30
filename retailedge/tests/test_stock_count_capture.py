from __future__ import annotations

import csv
import unittest
from io import BytesIO, StringIO
from unittest.mock import Mock, patch

import frappe
from openpyxl import Workbook

from retailedge import stock_count_capture as capture
from retailedge.stock_count_sheet_import import HEADERS, read_count_sheet


def _csv(rows):
	buffer = StringIO(newline="")
	csv.writer(buffer).writerows(rows)
	return buffer.getvalue().encode("utf-8")


def _xlsx(rows):
	workbook = Workbook()
	for row in rows:
		workbook.active.append(row)
	buffer = BytesIO()
	workbook.save(buffer)
	return buffer.getvalue()


class TestStockCountSheetCapture(unittest.TestCase):
	def setUp(self):
		self.doc = frappe._dict(name="SC-1", modified="2026-12-30 10:00:00", docstatus=0,
			baseline_cutoff="2026-12-29 23:59:59", items=[
				frappe._dict(item_code="001", item_name="Widget", stock_uom="Nos", counted=1, physical_qty=4),
				frappe._dict(item_code="002", item_name="Gadget", stock_uom="Nos", counted=0, physical_qty=0),
			])
		self.zero = ["SC-1", "001", "Widget", "Nos", 0, "No stock"]
		self.blank = ["SC-1", "002", "Gadget", "Nos", "", ""]

	def test_csv_and_excel_preserve_text_identity_and_explicit_zero(self):
		for content, filename in ((_csv([HEADERS, self.zero, self.blank]), "count.csv"),
			(_xlsx([HEADERS, self.zero, self.blank]), "count.xlsx")):
			with (
				self.subTest(filename=filename),
				patch.object(capture, "resolve_physical_count", return_value=(1, 0)) as resolve,
			):
				result = capture._preview_rows(self.doc, content, filename)
				self.assertEqual(result["rows"], [{"item_code": "001", "item_name": "Widget", "stock_uom": "Nos",
					"physical_qty": 0, "reason": "No stock", "previous_qty": 4}])
				self.assertEqual(result["modified"], self.doc.modified)
				resolve.assert_called_once()

	def test_reject_invalid_sheet_before_partial_apply(self):
		for rows in (
			[HEADERS, self.zero, self.zero],
			[HEADERS, ["OTHER", "001", "Widget", "Nos", 5, ""]],
			[HEADERS, ["SC-1", "007", "Unknown", "Nos", 5, ""]],
			[HEADERS, ["SC-1", "001", "Widget", "Box", 5, ""]],
			[HEADERS, self.blank],
			[["Wrong headers"], self.zero],
		):
			with (
				self.subTest(rows=rows),
				patch.object(capture, "resolve_physical_count", return_value=(1, 0)),
				self.assertRaises(frappe.ValidationError),
			):
				capture._preview_rows(self.doc, _csv(rows), "count.csv")
		self.assertEqual(self.doc.get("items")[0].physical_qty, 4)

	def test_xlsx_formula_and_overflow_rejected(self):
		for rows in (
			[HEADERS, ["SC-1", "001", "Widget", "Nos", "=1+1", ""]],
			[HEADERS, self.zero, self.blank, self.blank],
		):
			with self.assertRaises(ValueError):
				read_count_sheet(_xlsx(rows), "count.xlsx", 2)
		with self.assertRaises(ValueError):
			read_count_sheet(b"bad", "count.xlsx", 2)

	def test_template_preview_accepts_500_quantities_without_truncating(self):
		items = [frappe._dict(item_code=f"ITEM-{i:04}", item_name=f"Item {i}", stock_uom="Nos",
			counted=0, physical_qty=0) for i in range(500)]
		sheet = frappe._dict(self.doc)
		sheet["items"] = items
		data = [HEADERS] + [[sheet.name, row.item_code, row.item_name, row.stock_uom, 0, "No stock"] for row in items]
		with patch.object(capture, "resolve_physical_count", return_value=(1, 0)):
			for content, filename in ((_csv(data), "count.csv"), (_xlsx(data), "count.xlsx")):
				with self.subTest(filename=filename):
					preview = capture._preview_rows(sheet, content, filename)
					self.assertEqual(len(preview["rows"]), 500)
					self.assertEqual(preview["rows"][-1]["item_code"], "ITEM-0499")

	def test_write_permission_required_for_capture(self):
		with (
			patch.object(capture, "_load", return_value=self.doc),
			patch.object(capture, "_permission", return_value=False),
			self.assertRaises(frappe.PermissionError),
		):
			capture._editable_sheet(self.doc.name, self.doc.modified)

	def test_barcode_pack_conversion_requires_exact_current_item_and_factor(self):
		item = frappe._dict(name="001", disabled=0, is_stock_item=1, has_batch_no=0, has_serial_no=0,
			stock_uom="Nos", barcodes=[frappe._dict(barcode="01234567", uom="Box")],
			uoms=[frappe._dict(uom="Box", conversion_factor=12)])
		# Native field lists contain scalar columns only, never parent Table fields.
		fields = ["stock_uom", "barcode", "uom", "conversion_factor"]
		with (
			patch.object(capture, "_editable_sheet", return_value=self.doc),
			patch("erpnext.stock.utils.scan_barcode", return_value={"barcode": "01234567", "item_code": "001"}),
			patch.object(capture.frappe, "has_permission", return_value=True),
			patch.object(capture, "get_permitted_fields", return_value=fields),
			patch.object(capture, "_can_read_item_table", return_value=True) as table,
			patch.object(capture.frappe, "get_doc", return_value=item),
			patch.object(capture, "resolve_physical_count", return_value=(1, 12)) as resolve,
		):
			result = capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567", "count")
			self.assertEqual(result["increment"], 12)
			resolve.assert_called_once_with(1, 12, "Nos")
			self.assertIsNone(capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567")["increment"])
			table.side_effect = lambda fieldname, _doctype: fieldname == "barcodes"
			with self.assertRaises(frappe.PermissionError):
				capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567", "count")
			table.side_effect = None
			item.uoms = []
			with self.assertRaises(frappe.ValidationError):
				capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567", "count")
			item.barcodes = []
			with self.assertRaises(frappe.ValidationError):
				capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567")

	def test_item_table_permlevel_is_checked_separately_from_scalar_fields(self):
		meta = Mock()
		meta.get_field.return_value = frappe._dict(fieldtype="Table", options="Item Barcode", permlevel=2)
		user = "count-user@example.invalid"
		with (
			patch.object(capture.frappe, "get_meta", return_value=meta),
			patch.object(capture.frappe, "session", frappe._dict(user=user)),
		):
			meta.get_permlevel_access.return_value = [0]
			self.assertFalse(capture._can_read_item_table("barcodes", "Item Barcode"))
			meta.get_permlevel_access.assert_called_once_with("read", user=user)
			meta.get_permlevel_access.return_value = [0, 2]
			self.assertTrue(capture._can_read_item_table("barcodes", "Item Barcode"))
			self.assertFalse(capture._can_read_item_table("barcodes", "UOM Conversion Detail"))
			meta.get_field.return_value = None
			self.assertFalse(capture._can_read_item_table("barcodes", "Item Barcode"))

	def test_barcode_requires_both_parent_table_and_child_fields(self):
		with (
			patch.object(capture, "_editable_sheet", return_value=self.doc),
			patch("erpnext.stock.utils.scan_barcode", return_value={"barcode": "01234567", "item_code": "001"}),
			patch.object(capture.frappe, "has_permission", return_value=True),
			patch.object(capture, "get_permitted_fields", return_value=["stock_uom", "barcode", "uom"]) as fields,
			patch.object(capture, "_can_read_item_table", return_value=False) as table,
			patch.object(capture.frappe, "get_doc") as native,
		):
			with self.assertRaises(frappe.PermissionError):
				capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567")
			table.return_value = True
			fields.return_value = ["stock_uom", "barcode"]  # No child UOM read permission.
			with self.assertRaises(frappe.PermissionError):
				capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567")
			native.assert_not_called()

	def test_barcode_rejects_non_sheet_or_non_barcode_identity(self):
		with patch.object(capture, "_editable_sheet", return_value=self.doc):
			for result in ({"item_code": "OUTSIDE", "barcode": "01234567"}, {"item_code": "001", "serial_no": "01234567"}):
				with (
					patch("erpnext.stock.utils.scan_barcode", return_value=result),
					patch.object(capture.frappe, "get_doc") as native,
					self.assertRaises(frappe.ValidationError),
				):
					capture.resolve_barcode(self.doc.name, self.doc.modified, "01234567")
				native.assert_not_called()
