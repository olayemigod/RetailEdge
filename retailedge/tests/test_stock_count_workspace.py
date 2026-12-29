from __future__ import annotations

import unittest
from unittest.mock import patch
from pathlib import Path

import frappe

from retailedge import stock_count_workspace as workspace


class TestStockCountWorkspace(unittest.TestCase):
	def test_native_permission_required_before_register_query(self):
		with (
			patch.object(workspace, "can_access", return_value=False),
			patch.object(workspace.frappe, "get_list") as query,
			self.assertRaises(frappe.PermissionError),
		):
			workspace.get_register()
		query.assert_not_called()

	def test_register_rejects_client_filter_operators(self):
		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace.frappe, "get_list") as query,
			self.assertRaises(frappe.ValidationError),
		):
			workspace.get_register({"company": ["!=", "A"]})
		query.assert_not_called()

	def test_quantity_reader_cannot_access_draft_cost(self):
		with (
			patch.object(workspace, "_load", return_value=frappe._dict(docstatus=0)),
			patch.object(workspace, "can_view_valuation", return_value=False),
			patch.object(workspace, "read_count_baseline") as baseline,
			self.assertRaises(frappe.PermissionError),
		):
			workspace.preview_valuation("SC-1")
		baseline.assert_not_called()

	def test_attachment_must_be_private_and_exactly_attached(self):
		doc = frappe._dict(name="SC-1", modified="saved", docstatus=0)
		with (
			patch.object(workspace, "_load", return_value=doc),
			patch.object(workspace, "_permission", return_value=True),
			patch.object(workspace.frappe.db, "get_value", return_value=None) as file_query,
		):
			with self.assertRaises(frappe.PermissionError):
				workspace.attach_evidence(doc.name, "saved", "/files/public.pdf")
			file_query.assert_not_called()
			with self.assertRaises(frappe.PermissionError):
				workspace.attach_evidence(doc.name, "saved", "/private/files/other.pdf")
			self.assertEqual(file_query.call_args.args[1]["attached_to_name"], "SC-1")
			self.assertEqual(file_query.call_args.args[1]["is_private"], 1)

	def test_quantity_summary_separates_units_directions_and_uncounted_items(self):
		doc = frappe._dict(items=[
			frappe._dict(counted=1, stock_uom="Nos", variance_qty=-2),
			frappe._dict(counted=1, stock_uom="Nos", variance_qty=3),
			frappe._dict(counted=1, stock_uom="Kg", variance_qty=-0.1),
			frappe._dict(counted=1, stock_uom="Kg", variance_qty=-0.2),
			frappe._dict(counted=0, stock_uom="Nos", variance_qty=-50),
			frappe._dict(counted=0, stock_uom="Litre", variance_qty=0),
		])
		self.assertEqual(workspace._quantity_summary(doc), [
			{"stock_uom": "Kg", "shortage_qty": 0.3, "excess_qty": 0.0},
			{"stock_uom": "Nos", "shortage_qty": 2.0, "excess_qty": 3.0},
		])
		self.assertEqual(workspace._quantity_summary(frappe._dict(items=[])), [])

	def test_ordinary_workspace_rejects_explicit_batch_input(self):
		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace.frappe, "new_doc") as native,
			self.assertRaises(frappe.PermissionError),
		):
			workspace.save_count({"count_basis": "Batch"})
		native.assert_not_called()

	def test_batch_workspace_permission_checked_before_queries(self):
		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace, "_batch_workspace_available", return_value=False),
			patch.object(workspace.frappe, "get_doc") as doc,
			patch.object(workspace.frappe, "get_list") as query,
			patch.object(workspace.frappe, "new_doc") as native,
		):
			for operation in (
				lambda: workspace.get_batch_count("SC-NO-ACCESS"),
				lambda: workspace.get_register(basis="Batch"),
				lambda: workspace.save_batch_count({"items": []}),
				lambda: workspace.search_options("item", count_basis="Batch"),
				lambda: workspace.start_batch_recount("SC-NO-ACCESS", "saved", "No"),
				lambda: workspace.abandon_batch_count("SC-NO-ACCESS", "saved", "No"),
			):
				with self.assertRaises(frappe.PermissionError):
					operation()
			doc.assert_not_called()
			query.assert_not_called()
			native.assert_not_called()

	def test_warehouse_loader_checks_permissions_before_query(self):
		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace, "_permission", return_value=False),
			patch.object(workspace.frappe, "get_list") as query,
			self.assertRaises(frappe.PermissionError),
		):
			workspace.get_warehouse_items("Company", "Branch", "Warehouse", "2026-12-25")
		query.assert_not_called()

	def test_warehouse_loader_returns_all_pages_and_only_item_identities(self):
		codes = [f"ITEM-{index:04}" for index in range(501)]
		calls = []

		def get_list(doctype, **kwargs):
			calls.append((doctype, kwargs))
			if doctype == "Stock Ledger Entry":
				self.assertTrue(kwargs["distinct"])
				self.assertEqual(kwargs["filters"]["warehouse"], "Warehouse")
				self.assertEqual(kwargs["filters"]["company"], "Company")
				self.assertEqual(kwargs["filters"]["is_cancelled"], 0)
				self.assertEqual(kwargs["filters"]["posting_datetime"], ["<=", "cutoff"])
				return [
					{"item_code": code} for code in codes
					if code > kwargs["filters"]["item_code"][1]
				][:kwargs["limit"]]
			self.assertEqual(kwargs["filters"]["item_group"], "Group")
			self.assertEqual(kwargs["filters"]["has_serial_no"], 0)
			self.assertEqual(kwargs["filters"]["has_batch_no"], 0)
			return [frappe._dict(name=code, item_name=code, stock_uom="Nos") for code in kwargs["filters"]["name"][1]]

		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace, "_permission", return_value=True),
			patch.object(workspace, "resolve_count_cutoff", return_value="cutoff"),
			patch.object(workspace, "_validate_location", return_value={"item_code", "qty_after_transaction"}),
			patch.object(workspace, "_scope_locations", return_value={"Branch": {"Warehouse"}}),
			patch.object(workspace, "get_permitted_fields", return_value=["item_name", "stock_uom"]),
			patch.object(workspace.frappe, "has_permission", side_effect=lambda dt, *a, **kw: kw.get("doc") != codes[250]),
			patch.object(workspace.frappe, "get_list", side_effect=get_list),
		):
			rows = workspace.get_warehouse_items("Company", "Branch", "Warehouse", "2026-12-25", "Group")
		self.assertEqual([row["item_code"] for row in rows], [code for code in codes if code != codes[250]])
		self.assertTrue(all(set(row) == {"item_code", "item_name", "stock_uom"} for row in rows))
		self.assertEqual(len([call for call in calls if call[0] == "Stock Ledger Entry"]), 3)

	def test_warehouse_loader_does_not_change_saved_counts(self):
		doc = frappe._dict(name="SC-1", docstatus=0, items=[frappe._dict(counted=1)])
		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace, "_load", return_value=doc),
			patch.object(workspace, "_permission", return_value=True),
			patch.object(workspace, "get_recount", return_value=None),
			patch.object(workspace, "is_replacement", return_value=False),
			patch.object(workspace.frappe, "get_list") as query,
			self.assertRaises(frappe.ValidationError),
		):
			workspace.get_warehouse_items("Company", "Branch", "Warehouse", "2026-12-25", name=doc.name)
		query.assert_not_called()


	def test_workspace_uses_shared_form_and_table(self):
		source = (Path(__file__).resolve().parents[1] / "public/js/stock_count/StockCount.vue").read_text()
		for token in ("EdgeAppShell", "EdgeDocumentForm", "EdgeDataTable", "EdgeLinkField", "EdgeCheckbox", "EdgeInput",
			'field("as_at_date", "As at Date", "Date"', "needsBaseline", "can_approve", "canUseNativeDesk"):
			self.assertIn(token, source)
		self.assertNotIn('type="datetime-local"', source)
		self.assertIn("unitDifferences(row.quantity_differences", source)
		for token in ("context.can_capture_batch", "get_batch_count", "save_batch_count", "Batch Count Register",
			"rowKey(item)", "wasCounted(item)", "Batches with Differences", "draft.name && !isTracked",
			"start_batch_recount", "abandon_batch_count", "Count history"):
			self.assertIn(token, source)


	def test_serial_workspace_uses_explicit_presence_and_separate_review(self):
		source = (Path(__file__).resolve().parents[1] / "public/js/stock_count/StockCount.vue").read_text()
		for token in ("context.can_capture_serial", "Serial Count Register", "save_serial_count",
			"get_serial_count", "start_serial_recount", "abandon_serial_count",
			"setPresence(item,1)", "setPresence(item,0)", "aria-pressed",
			"approve_serial_count", "preview_serial_valuation"):
			self.assertIn(token, source)

	def test_batch_closure_gate_checked_before_loading_parent(self):
		with (
			patch.object(workspace, "_require_access"),
			patch.object(workspace, "_require_basis"),
			patch.object(workspace, "batch_closure_available", return_value=False),
			patch.object(workspace, "_load") as load,
		):
			for operation in (workspace.start_batch_recount, workspace.abandon_batch_count):
				with self.assertRaises(frappe.PermissionError):
					operation("SC-1", "saved", "Denied")
			load.assert_not_called()
