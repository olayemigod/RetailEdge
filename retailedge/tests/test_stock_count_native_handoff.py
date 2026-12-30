"""Pinned-runtime integration checks for count evidence and native draft handoff."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.core.doctype.file.file import File
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate
from erpnext.stock.utils import get_stock_balance

from retailedge import stock_count_reconciliation as service
from retailedge import stock_count_workspace as workspace
from retailedge import stock_count_recount as recount
from retailedge import stock_count_posting_settings as posting
from retailedge.retailedge.page.retail_settings import retail_settings as settings_page
from retailedge.branch_context import BRANCH_FIELD_CANDIDATES, get_first_existing_field
from retailedge.stock_count_access import COUNT, COUNT_VALUATION
from retailedge.stock_count_valuation import get_approved_valuation
from retailedge.tests import test_qa_runtime_supplier_stock_acceptance as stock_fixture
from retailedge.tests.test_persona_effective_permissions import _ensure_permission_user
from retailedge.tests.upgrade_validation_fixture import (
	COMPANY,
	ITEM_GROUP,
	_ensure_company,
	_ensure_fiscal_year,
	_ensure_transaction_masters,
)


class TestStockCountNativeHandoff(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.original_user = frappe.session.user
		frappe.set_user("Administrator")
		cls.branch_cache = getattr(frappe.local, "retailedge_branch_attr_target_doctypes", None)
		_ensure_company()
		_ensure_fiscal_year(COMPANY)
		_ensure_transaction_masters()
		stock_fixture.TestQARuntimeSupplierStockAcceptance._ensure_stock_entry_type()
		suffix = uuid4().hex[:8]
		cls.branch = frappe.get_doc({"doctype": "Branch", "branch": f"Count QA {suffix}"}).insert().name
		warehouse = frappe.new_doc("Warehouse")
		warehouse.warehouse_name = f"Count QA {suffix}"
		warehouse.company = COMPANY
		warehouse.is_group = 0
		warehouse.parent_warehouse = frappe.db.get_value(
			"Warehouse", {"company": COMPANY, "is_group": 1, "parent_warehouse": ["in", ["", None]]}, "name",
		) or frappe.db.get_value("Warehouse", {"company": COMPANY, "is_group": 1}, "name")
		branch_field = get_first_existing_field("Warehouse", BRANCH_FIELD_CANDIDATES)
		if branch_field:
			warehouse.set(branch_field, cls.branch)
		warehouse.insert()
		cls.warehouse = warehouse.name
		frappe.get_doc({
			"doctype": "RetailEdge Branch Profile", "profile_name": f"Count QA {suffix}",
			"company": COMPANY, "branch": cls.branch, "enabled": 1,
			"default_warehouse": cls.warehouse,
		}).insert()
		cls.reviewer = f"stock-count-reviewer-{suffix}@example.invalid"
		_ensure_permission_user(cls.reviewer, "Stock Count Reviewer", ("System Manager", "Stock User", "Stock Manager"))
		cls.batch_reader = f"stock-count-batch-reader-{suffix}@example.invalid"
		_ensure_permission_user(cls.batch_reader, "Stock Count Batch Reader", ("System Manager", "Stock User", "Item Manager"))
		cls.batch_reviewer = f"stock-count-batch-reviewer-{suffix}@example.invalid"
		_ensure_permission_user(cls.batch_reviewer, "Stock Count Batch Reviewer",
			("System Manager", "Stock User", "Stock Manager", "Item Manager"))

	@classmethod
	def tearDownClass(cls):
		try:
			frappe.local.retailedge_branch_attr_target_doctypes = cls.branch_cache
			frappe.set_user(cls.original_user)
		finally:
			super().tearDownClass()

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.item = frappe.get_doc({
			"doctype": "Item", "item_code": f"COUNT-QA-{uuid4().hex[:10]}",
			"item_name": "Stock Count QA Item", "item_group": ITEM_GROUP,
			"stock_uom": "Nos", "is_stock_item": 1,
		}).insert().name
		make_stock_entry(
			item_code=self.item, to_warehouse=self.warehouse, qty=5,
			rate=100, company=COMPANY,
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _count_and_approve(self, qty):
		# Pin the active Company selection only; leave the native document,
		# stock ledger, branch setup, permissions and approval hooks real.
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			count = frappe.get_doc({
				"doctype": COUNT, "company": COMPANY, "branch": self.branch,
				"warehouse": self.warehouse, "as_at_date": nowdate(),
				"items": [{"item_code": self.item, "counted": 1, "physical_qty": qty,
					"reason": "Physical shortage" if qty != 5 else ""}],
			}).insert()
			self.assertEqual(count.get("items")[0].system_qty, 5)
			self.assertEqual(count.get("items")[0].counted_by, "Administrator")
			self.assertEqual(count.count_status, "Ready for Review")
			frappe.set_user(self.reviewer)
			count = frappe.get_doc(COUNT, count.name)
			count.submit()
			self.assertEqual(count.approved_by, self.reviewer)
			return count

	def _assert_register_status(self, name, status, excluded=None):
		lookup = {"company": COMPANY, "branch": self.branch, "reference": name, "count_status": status}
		rows = workspace.get_register(lookup)["rows"]
		self.assertEqual([row["name"] for row in rows], [name])
		self.assertEqual(rows[0]["action_status"], status)
		if excluded:
			lookup["count_status"] = excluded
			self.assertEqual(workspace.get_register(lookup)["rows"], [])

	def test_scoped_import_and_registered_barcode_are_read_only_capture(self):
		import csv
		from io import StringIO
		from retailedge import stock_count_capture as capture
		from retailedge.stock_count_sheet_import import HEADERS

		barcode = f"QA{uuid4().hex[:12]}"
		item = frappe.get_doc("Item", self.item)
		item.append("barcodes", {"barcode": barcode, "uom": "Nos"})
		item.save()
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			frappe.set_user(self.reviewer)
			sheet = workspace.save_count({
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 0, "physical_qty": 0}],
			})
			name, modified = sheet["name"], str(sheet["modified"])
			buffer = StringIO(newline="")
			csv.writer(buffer).writerows([HEADERS, [name, self.item, item.item_name, "Nos", 0, "No stock"]])
			with (
				patch.object(frappe.local, "uploaded_file", buffer.getvalue().encode(), create=True),
				patch.object(frappe.local, "uploaded_filename", "count.csv", create=True),
				patch.object(frappe.local, "form_dict", frappe._dict(doctype=COUNT, docname=name), create=True),
			):
				preview = capture.preview_import()
			self.assertEqual(preview["rows"][0]["physical_qty"], 0)
			self.assertEqual(preview["modified"], modified)
			self.assertEqual(capture.resolve_barcode(name, modified, barcode, "count")["increment"], 1)
			self.assertEqual(workspace.get_count(name)["items"][0]["counted"], 0)
			self.assertEqual(str(frappe.db.get_value(COUNT, name, "modified")), modified)
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 5)


	def test_warehouse_item_loader_uses_native_scope_and_saved_baseline(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			frappe.set_user(self.reviewer)
			rows = workspace.get_warehouse_items(COMPANY, self.branch, self.warehouse, nowdate(), ITEM_GROUP)
			self.assertIn(self.item, [row["item_code"] for row in rows])
			self.assertTrue(all(set(row) == {"item_code", "item_name", "stock_uom"} for row in rows))
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				workspace.get_warehouse_items(COMPANY, self.branch, "Does Not Exist", nowdate())
			sheet = workspace.save_count({
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 0, "physical_qty": 0}],
			})
			self.assertEqual(sheet["items"][0]["system_qty"], 5)
			self.assertEqual(sheet["items"][0]["counted"], 0)
			updated = workspace.save_count({
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1, "physical_qty": 0,
					"reason": "No physical stock"}],
			}, name=sheet["name"], modified=str(sheet["modified"]))
			self.assertEqual(updated["items"][0]["physical_qty"], 0)
			self.assertEqual(updated["items"][0]["counted"], 1)
			with self.assertRaises(frappe.ValidationError):
				workspace.get_warehouse_items(COMPANY, self.branch, self.warehouse, nowdate(), name=sheet["name"])


	def test_saved_ordinary_count_can_append_uncounted_item_without_rebasing_evidence(self):
		additional = frappe.get_doc({
			"doctype": "Item", "item_code": f"COUNT-QA-{uuid4().hex[:10]}",
			"item_name": "Additional count item", "item_group": ITEM_GROUP,
			"stock_uom": "Nos", "is_stock_item": 1,
		}).insert().name
		make_stock_entry(item_code=additional, to_warehouse=self.warehouse, qty=7, rate=100, company=COMPANY)
		third = frappe.get_doc({
			"doctype": "Item", "item_code": f"COUNT-QA-{uuid4().hex[:10]}",
			"item_name": "Third count item", "item_group": ITEM_GROUP,
			"stock_uom": "Nos", "is_stock_item": 1,
		}).insert().name
		scope = {"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse, "as_at_date": nowdate()}
		initial = {"item_code": self.item, "counted": 1, "physical_qty": 4, "reason": "Damaged stock"}
		new_row = {"item_code": additional, "counted": 0, "physical_qty": 0}
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			frappe.set_user(self.reviewer)
			sheet = workspace.save_count({**scope, "items": [{"item_code": self.item}]})
			sheet = workspace.save_count({**scope, "items": [initial]}, sheet["name"], str(sheet["modified"]))
			self.assertEqual(sheet["count_status"], "Ready for Review")
			name, modified = sheet["name"], str(sheet["modified"])
			old_doc = frappe.get_doc(COUNT, name)
			with self.assertRaises(frappe.ValidationError):
				workspace.save_count({**scope, "items": [initial, {**new_row, "counted": 1, "physical_qty": 7}]},
					name, modified)
			with self.assertRaises(frappe.ValidationError):
				workspace.save_count({**scope, "items": [{**new_row, "counted": 1, "physical_qty": 7}]},
					name, modified)
			with self.assertRaises(frappe.TimestampMismatchError):
				workspace.save_count({**scope, "items": [initial, new_row]}, name, "stale")
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				workspace.save_count({**scope, "warehouse": "Does Not Exist", "items": [initial, new_row]},
					name, modified)
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError)):
				workspace.save_count({**scope, "items": [initial, {"item_code": "NO-SUCH-COUNT-ITEM"}]},
					name, modified)
			saved = workspace.save_count({**scope, "items": [initial, new_row]}, name, modified)
			self.assertEqual(saved["count_status"], "Counting")
			self.assertEqual(saved["items_counted"], 1)
			self.assertEqual(saved["items"][1]["system_qty"], 7)
			self.assertFalse(saved["items"][1]["counted"])
			expanded = frappe.get_doc(COUNT, name)
			self.assertEqual(expanded.baseline_cutoff, old_doc.baseline_cutoff)
			self.assertNotEqual(expanded.ledger_fingerprint, old_doc.ledger_fingerprint)
			for field in ("name", "system_qty", "physical_qty", "variance_qty", "reason", "counted_by", "counted_on"):
				self.assertEqual(expanded.items[0].get(field), old_doc.items[0].get(field))
			complete = workspace.save_count({**scope, "items": [initial, {**new_row, "counted": 1, "physical_qty": 7}]},
				name, str(saved["modified"]))
			self.assertEqual(complete["count_status"], "Ready for Review")
			self.assertEqual(complete["items_counted"], 2)
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 5)
			self.assertEqual(get_stock_balance(additional, self.warehouse), 7)
			frappe.set_user("Administrator")
			make_stock_entry(item_code=self.item, to_warehouse=self.warehouse, qty=1, rate=100, company=COMPANY)
			with self.assertRaisesRegex(frappe.ValidationError, "Stock movements or valuation changed"):
				workspace.save_count({**scope, "items": [
					initial, {**new_row, "counted": 1, "physical_qty": 7}, {"item_code": third},
				]}, name, str(complete["modified"]))
			self.assertEqual(len(workspace.get_count(name)["items"]), 2)


	def test_http_write_responses_require_governed_count_entry_points(self):
		from frappe.client import insert as native_insert, save as native_save, set_value
		from frappe.desk.form.save import savedocs
		from werkzeug.wrappers import Request
		from retailedge.stock_count_write_guard import require_safe_item_count_write

		values = {
			"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
			"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1, "physical_qty": 5}],
		}
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}), patch(
			"retailedge.stock_count_write_guard._http_request_active", return_value=True,
		):
			frappe.set_user(self.reviewer)
			with self.assertRaises(frappe.PermissionError):
				native_insert({"doctype": COUNT, **values})
			sheet = workspace.save_count(values)
			self.assertTrue(sheet["can_edit"])
			self.assertNotIn("ledger_fingerprint", sheet)
			self.assertNotIn("evidence_sha256", sheet)
			self.assertTrue(frappe.db.get_value(COUNT, sheet["name"], "ledger_fingerprint"))
			doc = frappe.get_doc(COUNT, sheet["name"])
			doc.notes = "Unauthorized generic response"
			with self.assertRaises(frappe.PermissionError):
				native_save(doc.as_dict())
			with self.assertRaises(frappe.PermissionError):
				set_value(COUNT, sheet["name"], "notes", "Unauthorized generic update")
			self.assertNotEqual(frappe.db.get_value(COUNT, sheet["name"], "notes"), doc.notes)
			values["notes"] = "Governed quantity update"
			saved = workspace.save_count(values, name=sheet["name"], modified=str(sheet["modified"]))
			self.assertEqual(saved["notes"], values["notes"])
			self.assertNotIn("ledger_fingerprint", saved)
			# Exercise real native Desk save with the pinned dispatcher identity,
			# not a global method override or a client-supplied authorization flag.
			method = "frappe.desk.form.save.savedocs"
			native_path = f"/api/method/{method}"
			request = Request.from_values(path=native_path, method="POST")
			doc = frappe.get_doc(COUNT, saved["name"])
			doc.apply_fieldlevel_read_permissions()
			doc.notes = "Native Advanced quantity update"
			with patch.object(frappe.local, "request", request, create=True), patch.object(
				frappe.local, "form_dict", frappe._dict(cmd=method), create=True,
			), patch.object(frappe.local, "response", frappe._dict(docs=[]), create=True):
				savedocs(frappe.as_json(doc.as_dict()), "Save")
				response_doc = next(row for row in frappe.response.docs if row.get("doctype") == COUNT)
				self.assertEqual(response_doc["notes"], doc.notes)
				self.assertFalse(response_doc.get("ledger_fingerprint"))
				self.assertFalse(response_doc.get("evidence_sha256"))
				self.assertTrue(frappe.db.get_value(COUNT, doc.name, "ledger_fingerprint"))
				# A different effective command on the same route, or an app
				# or script overriding native Desk, cannot claim the safe path.
				with patch.dict(frappe.local.form_dict, {"cmd": "frappe.client.save"}):
					with self.assertRaises(frappe.PermissionError):
						require_safe_item_count_write()
				with patch("frappe.override_whitelisted_method", return_value="another_app.save"):
					with self.assertRaises(frappe.PermissionError):
						require_safe_item_count_write()
				with patch(
					"frappe.core.doctype.server_script.server_script_utils.get_server_script_map",
					return_value={"_api": {method: "Custom API Script"}},
				):
					with self.assertRaises(frappe.PermissionError):
						require_safe_item_count_write()
				with patch.object(frappe.local, "request", Request.from_values(
					path="/api/resource/RetailEdge Stock Count", method="POST",
				)):
					with self.assertRaises(frappe.PermissionError):
						require_safe_item_count_write()
			with self.assertRaises(frappe.PermissionError):
				require_safe_item_count_write()
			frappe.set_user(self.batch_reviewer)
			approved = workspace.approve_count(saved["name"], str(frappe.db.get_value(COUNT, saved["name"], "modified")))
			self.assertEqual(approved["docstatus"], 1)
			self.assertEqual(approved["count_status"], "Balanced")
			self.assertNotIn("ledger_fingerprint", approved)

	def test_legacy_count_shares_preflight_detects_existing_records_without_mutating(self):
		from retailedge.stock_count_access import check_legacy_count_shares

		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			sheet = workspace.save_count({
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 0, "physical_qty": 0}],
			})
		before = check_legacy_count_shares()
		# Simulate a legacy share created before the current validation hook.
		# No new share is permitted through the supported native API.
		share = frappe.get_doc({
			"doctype": "DocShare", "name": f"legacy-count-qa-{uuid4().hex}",
			"share_doctype": COUNT, "share_name": sheet["name"], "user": self.reviewer, "read": 1,
		})
		share.db_insert()
		try:
			result = check_legacy_count_shares()
			self.assertEqual(result["status"], "blocked")
			self.assertEqual(result["count"], before["count"] + 1)
			self.assertTrue(frappe.db.exists("DocShare", share.name))
		finally:
			frappe.db.delete("DocShare", {"name": share.name})
		self.assertEqual(check_legacy_count_shares(), before)

	def test_ordinary_count_legacy_audit_is_excluded_from_native_and_workspace_access(self):
		from frappe.client import get as native_get

		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			values = {"doctype": COUNT, "company": COMPANY, "branch": self.branch,
				"warehouse": self.warehouse, "as_at_date": nowdate(),
				"items": [{"item_code": self.item, "counted": 1, "physical_qty": 4, "reason": "Shortage"}]}
			unsafe = frappe.get_doc(values).insert()
			clean = frappe.get_doc(values).insert()
			audit = frappe.get_doc({"doctype": "Version", "ref_doctype": COUNT, "docname": unsafe.name,
				"data": '{"changed":[["notes","before","after"]]}'}).insert()
			# Reproduce old audit rows only in the disposable integration fixture.
			for payload in (
				'{"changed":[["ledger_fingerprint","old-private","new-private"]]}',
				'{"changed":[["net_variance_value",1,2]]}',
				'{invalid json',
			):
				with self.subTest(payload=payload):
					frappe.db.set_value("Version", audit.name, "data", payload)
					frappe.set_user(self.reviewer)
					try:
						for hidden in (False, True):
							with patch("retailedge.stock_count_access.should_hide_cost_price", return_value=hidden):
								self.assertTrue(frappe.has_permission(COUNT, "read", doc=clean.name, ignore_share_permissions=True))
								for action in ("read", "write", "submit"):
									self.assertFalse(frappe.has_permission(COUNT, action, doc=unsafe.name, ignore_share_permissions=True))
								self.assertEqual(frappe.get_list(COUNT, filters={"name": ["in", [unsafe.name, clean.name]]},
									pluck="name"), [clean.name])
								self.assertEqual(workspace.get_register({"reference": unsafe.name})["rows"], [])
								self.assertEqual([row["name"] for row in workspace.get_register({"reference": clean.name})["rows"]], [clean.name])
								for operation in (
									lambda: native_get(COUNT, unsafe.name),
									lambda: workspace.get_count(unsafe.name),
									lambda: workspace.save_count(values, unsafe.name, str(unsafe.modified)),
									lambda: frappe.get_doc(COUNT, unsafe.name).submit(),
								):
									with self.assertRaises(frappe.PermissionError):
										operation()
					finally:
						frappe.set_user("Administrator")
					self.assertEqual(frappe.db.get_value("Version", audit.name, "data"), payload)
					self.assertTrue(frappe.has_permission(COUNT, "read", doc=unsafe.name, ignore_share_permissions=True))
					self.assertEqual(frappe.db.get_value(COUNT, unsafe.name, "docstatus"), 0)
			frappe.db.set_value("Version", audit.name, "data", '{"changed":[["notes","before","after"]]}')
			frappe.set_user(self.reviewer)
			try:
				self.assertTrue(frappe.has_permission(COUNT, "read", doc=unsafe.name, ignore_share_permissions=True))
				self.assertEqual(workspace.get_count(unsafe.name)["name"], unsafe.name)
			finally:
				frappe.set_user("Administrator")

	def test_native_count_version_retains_business_changes_without_private_fingerprints(self):
		from frappe.desk.form.load import get_versions
		from frappe.model import get_permitted_fields

		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			count = frappe.get_doc({
				"doctype": COUNT, "company": COMPANY, "branch": self.branch,
				"warehouse": self.warehouse, "as_at_date": nowdate(),
				"items": [{"item_code": self.item}],
			}).insert()
		old = frappe.get_doc(COUNT, count.name)
		new = frappe.get_doc(COUNT, count.name)
		new.notes = "Count sheet checked"
		new.ledger_fingerprint = "private-ledger-test"
		new.evidence_sha256 = "private-file-test"
		new.items[0].reason = "Physical evidence retained"
		version = frappe.new_doc("Version")
		self.assertTrue(version.update_version_info(old, new))
		self.assertIn("private-ledger-test", version.data)
		version.insert(ignore_permissions=True)
		stored = frappe.get_doc("Version", version.name)
		data = frappe.parse_json(stored.data)
		self.assertIn("notes", [row[0] for row in data["changed"]])
		self.assertIn("Physical evidence retained", stored.data)
		self.assertNotIn("ledger_fingerprint", stored.data)
		self.assertNotIn("evidence_sha256", stored.data)
		self.assertNotIn("private-ledger-test", stored.data)
		self.assertNotIn("private-file-test", stored.data)
		self.assertEqual(frappe.db.get_value(COUNT, count.name, "ledger_fingerprint"), old.ledger_fingerprint)
		frappe.set_user(self.reviewer)
		try:
			doc = frappe.get_doc(COUNT, count.name)
			self.assertTrue(frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True))
			fields = get_permitted_fields(COUNT, user=self.reviewer, permission_type="read")
			self.assertNotIn("ledger_fingerprint", fields)
			self.assertNotIn("evidence_sha256", fields)
			doc.apply_fieldlevel_read_permissions()
			self.assertIsNone(doc.get("ledger_fingerprint"))
			self.assertIsNone(doc.get("evidence_sha256"))
			versions = get_versions(doc)
			self.assertIn(version.name, [row["name"] for row in versions])
			self.assertNotIn("private-ledger-test", frappe.as_json(versions))
			self.assertFalse(frappe.has_permission("Version", "read", doc=version.name, ignore_share_permissions=True))
			self.assertEqual(frappe.get_list("Version", filters={"name": version.name}, fields=["name"]), [])
		finally:
			frappe.set_user("Administrator")

	def test_serial_and_combined_history_uses_native_movement_identities(self):
		from datetime import datetime

		from retailedge.stock_count_serial_baseline import read_serial_count_baseline
		from retailedge.stock_count_serial_evidence import prepare_serial_draft_evidence

		field = "enable_serial_and_batch_no_for_item"
		original = frappe.db.get_single_value("Stock Settings", field, cache=False)
		try:
			frappe.db.set_single_value("Stock Settings", field, 1, update_modified=False)
			stock_fixture.TestQARuntimeSupplierStockAcceptance._ensure_stock_entry_type("Material Issue")
			day = nowdate()
			with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
				for mixed, missing_cost in ((False, 100), (False, 160), (True, 160)):
					with self.subTest(mixed=mixed, missing_cost=missing_cost):
						suffix = uuid4().hex[:10]
						item = frappe.get_doc({"doctype": "Item", "item_code": f"COUNT-SERIAL-{suffix}",
							"item_name": "Tracked Count QA", "item_group": ITEM_GROUP, "stock_uom": "Nos",
							"is_stock_item": 1, "has_serial_no": 1, "has_batch_no": int(mixed),
							"use_serial_no_wise_valuation": 1, "serial_no_series": f"SC-{suffix}-.#####",
						}).insert().name
						batches = ["", ""]
						if mixed:
							batches = [frappe.get_doc({"doctype": "Batch", "batch_id": f"SC-{suffix}-B{i}",
								"item": item}).insert().name for i in (1, 2)]
						serials = [frappe.get_doc({"doctype": "Serial No", "serial_no": f"SC-{suffix}-S{i}",
							"item_code": item, "company": COMPANY, "batch_no": batches[0] if i < 3 else batches[1],
						}).insert().name for i in (1, 2, 3)]
						for numbers, batch, time in ((serials[:2], batches[0], "00:00:01"),
							(serials[2:], batches[1], "00:00:02")):
							make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=len(numbers),
								company=COMPANY, rate=missing_cost if numbers == serials[2:] else 100,
								serial_no=numbers, batch_no=batch or None, posting_date=day, posting_time=time)
						make_stock_entry(item_code=item, from_warehouse=self.warehouse, qty=2,
							company=COMPANY, serial_no=serials[:2], batch_no=batches[0] or None,
							posting_date=day, posting_time="00:00:03")
						scope = dict(company=COMPANY, branch=self.branch, warehouse=self.warehouse,
							as_at_date=day, item_codes=[item])
						past = read_serial_count_baseline(**scope,
							frozen_cutoff=datetime.fromisoformat(f"{day}T00:00:02"))["items"][0]
						self.assertEqual(past["system_qty"], 3)
						self.assertEqual({r["serial_no"]: r["batch_no"] for r in past["serials"]},
							{serials[0]: batches[0], serials[1]: batches[0], serials[2]: batches[1]})
						# Current serial master warehouse cannot determine a past count.
						self.assertFalse(frappe.db.get_value("Serial No", serials[0], "warehouse"))
						current = read_serial_count_baseline(**scope)["items"][0]
						self.assertEqual(current["system_qty"], 1)
						self.assertEqual(current["serials"],
							[{"serial_no": serials[2], "batch_no": batches[1], "system_qty": 1}])
						self.assertEqual(len(current["historical_identities"]), 3)
						if mixed:
							self.assertEqual({r["batch_no"]: r["system_qty"] for r in current["batches"]},
								{batches[0]: 0, batches[1]: 1})
						frappe.set_user(self.batch_reader)
						try:
							authorized = read_serial_count_baseline(**scope)
							self.assertEqual(authorized["items"][0]["serials"], current["serials"])
							with patch("retailedge.stock_count_serial_baseline._scope_locations", return_value={}):
								with self.assertRaises(frappe.PermissionError):
									read_serial_count_baseline(**scope)
							initial = prepare_serial_draft_evidence(**scope)
							rows = [{**row, "counted": 1, "physical_qty": 0, "reason": "Missing serial"}
								for row in initial["items"]]
							saved = prepare_serial_draft_evidence(**scope, rows=rows, previous=initial)
							self.assertTrue(saved["complete"])
							self.assertEqual(saved["serials_with_differences"], 1)
							self.assertEqual(saved["items"][0]["counted_by"], self.batch_reader)
						finally:
							frappe.set_user("Administrator")
						make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=1, rate=100,
							company=COMPANY, serial_no=serials[:1], batch_no=batches[0] or None,
							posting_date=day, posting_time="00:00:04")
						with self.assertRaises(frappe.ValidationError):
							prepare_serial_draft_evidence(**scope, rows=rows, previous=saved)
						with self.assertRaises(frappe.ValidationError):
							workspace.save_count({**scope, "items": [{"item_code": item}]})
						self._assert_native_serial_workspace(scope, serials, batches, missing_cost)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value("Stock Settings", field, original, update_modified=False)


	def _assert_native_serial_workspace(self, scope, serials, batches, missing_cost):
		from frappe.client import get as native_get, insert as native_insert, save as native_save
		from frappe.desk.form.load import run_onload
		from retailedge import stock_count_serial_access as access

		values = {**{k: scope[k] for k in ("company", "branch", "warehouse", "as_at_date")},
			"count_basis": "Serial", "items": [{"item_code": scope["item_codes"][0]}]}
		with (
			patch.object(access, "serial_capture_enabled", return_value=True),
			patch("retailedge.stock_count_serial_capture.serial_capture_enabled", return_value=True),
			patch.object(access, "serial_read_enabled", return_value=True),
			patch.object(access, "serial_write_enabled", return_value=True),
			patch.dict(frappe.conf, {"retailedge_stock_count_serial_closure_enabled": 1}),
		):
			frappe.set_user(self.batch_reader)
			try:
				self.assertTrue(workspace.get_context()["can_view_serial"])
				self.assertTrue(workspace.get_context()["can_capture_serial"])
				self.assertIn(scope["item_codes"][0], [row["value"] for row in workspace.search_options(
					"item", txt=scope["item_codes"][0], company=COMPANY, branch=self.branch, count_basis="Serial")])
				with self.assertRaises(frappe.PermissionError):
					native_insert({"doctype": COUNT, **values})
				sheet = workspace.save_serial_count(values)
				name = sheet["name"]
				self.assertTrue(sheet["can_edit"])
				self.assertFalse(sheet["native_editable"])
				self.assertEqual({row["serial_no"]: row["batch_no"] or "" for row in sheet["items"]},
					{serials[0]: batches[0], serials[2]: batches[1]})
				self.assertTrue(all(not row["counted"] and row["system_qty"] == 1 for row in sheet["items"]))
				physical = {**values, "items": [{**row, "counted": 1,
					"physical_qty": int(row["serial_no"] == serials[0]), "reason": "Physical serial check",
					"counted_by": "Administrator", "system_qty": 999} for row in sheet["items"]]}
				with self.assertRaises(frappe.TimestampMismatchError):
					workspace.save_serial_count(physical, name, "stale")
				for bad in (physical["items"][:-1], [dict(physical["items"][0], physical_qty=2), physical["items"][1]],
					[dict(physical["items"][0], serial_no=serials[1]), physical["items"][1]],
					[dict(physical["items"][0], batch_no="Invalid"), physical["items"][1]]):
					with self.assertRaises(frappe.ValidationError):
						workspace.save_serial_count({**physical, "items": bad}, name, str(sheet["modified"]))
				saved = workspace.save_serial_count(physical, name, str(sheet["modified"]))
				self.assertEqual(saved["items_counted"], 2)
				self.assertEqual(saved["variance_items"], 1)
				self.assertEqual(saved["quantity_differences"],
					[{"stock_uom": "Nos", "shortage_qty": 1, "excess_qty": 0}])
				self.assertTrue(all(row["system_qty"] == 1 and row["counted_by"] == self.batch_reader
					for row in saved["items"]))
				self.assertNotIn("valuation", saved)
				self.assertNotIn("ledger_fingerprint", saved)
				self.assertEqual([row["name"] for row in workspace.get_register(
					{"reference": name}, basis="Serial")["rows"]], [name])
				self.assertEqual(workspace.get_register({"reference": name})["rows"], [])
				doc = frappe.get_doc(COUNT, name)
				self.assertTrue(doc.ledger_fingerprint)
				self.assertIsNone(native_get(COUNT, name).get("ledger_fingerprint"))
				run_onload(doc)
				self.assertFalse(doc.get_onload("batch_count_editable"))
				for action in (
					lambda: native_save(doc.as_dict()),
					lambda: frappe.get_doc(COUNT, name).submit(),
					lambda: workspace.approve_count(name, str(saved["modified"])),
					lambda: service.create_reconciliation_draft(name),
					lambda: get_approved_valuation(name),
				):
					with self.assertRaises(frappe.PermissionError):
						action()
				with patch.object(access, "serial_write_enabled", return_value=False):
					self.assertFalse(workspace.get_serial_count(name)["can_edit"])
					with self.assertRaises(frappe.PermissionError):
						workspace.save_serial_count(physical, name, str(saved["modified"]))
				with patch("retailedge.stock_count_access._scope_locations", return_value={}):
					self.assertEqual(workspace.get_register({"reference": name}, basis="Serial")["rows"], [])
					with self.assertRaises(frappe.PermissionError):
						workspace.get_serial_count(name)
				if batches[0]:
					with patch.object(access, "can_read_mixed_serials", return_value=False):
						self.assertEqual(workspace.get_register({"reference": name}, basis="Serial")["rows"], [])
						with self.assertRaises(frappe.PermissionError):
							workspace.get_serial_count(name)
				replacement = workspace.start_serial_recount(name, str(saved["modified"]), "Recheck serials")
				self.assertTrue(replacement["is_recount"])
				self.assertTrue(all(not row["counted"] for row in replacement["items"]))
				self.assertEqual(workspace.start_serial_recount(name, str(saved["modified"]), "Retry")["name"],
					replacement["name"])
				old = workspace.get_serial_count(name)
				self.assertEqual(old["items"], saved["items"])
				self.assertEqual(old["action_status"], "Recounted")
				self.assertFalse(old["can_edit"])
				self.assertEqual(old["recount"]["replacement_count"], replacement["name"])
				closed = workspace.abandon_serial_count(replacement["name"], str(replacement["modified"]), "Stop count")
				self.assertEqual(closed["action_status"], "Abandoned")
				self.assertFalse(closed["can_edit"])
				for count_name in (name, replacement["name"]):
					self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": count_name}))
					self.assertFalse(frappe.db.exists(COUNT_VALUATION, {"stock_count": count_name}))
				self.assertEqual(get_stock_balance(scope["item_codes"][0], self.warehouse), 2)
				self._assert_serial_review_and_draft(values, serials, batches, missing_cost)
			finally:
				frappe.set_user("Administrator")

	def _assert_serial_review_and_draft(self, values, serials, batches, expected_cost):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
		from retailedge import stock_count_serial_access as access
		from retailedge import stock_count_serial_valuation as valuation
		from retailedge.stock_count_serial_guard import lock_serial_posting_scope, read_serial_ledger_guard

		with patch.dict(frappe.conf, {"retailedge_stock_count_serial_review_enabled": 1,
			"retailedge_stock_count_serial_handoff_enabled": 1}):
			def capture(missing):
				sheet = workspace.save_serial_count(values)
				return workspace.save_serial_count({**values, "items": [
					{**row, "counted": 1, "physical_qty": int(row["serial_no"] not in missing),
						"reason": "Physical serial check"} for row in sheet["items"]
				]}, sheet["name"], str(sheet["modified"]))

			# Native cost is 100 for the retained serial; the missing serial
			# may have a different individual native cost, not an item average.
			full_cost = 100 + expected_cost
			frappe.set_user("Administrator")
			sheet = capture({serials[2]})
			balanced = capture(set())
			unvalued = capture({serials[2]})
			full = capture({serials[0], serials[2]})
			name, modified = sheet["name"], str(sheet["modified"])
			self.assertEqual(sheet["count_status"], "Ready for Review")
			self.assertFalse(sheet["can_approve"])
			with self.assertRaises(frappe.PermissionError):
				workspace.approve_serial_count(name, modified)
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(COUNT, name).submit()
			frappe.set_user(self.batch_reviewer)
			self.assertTrue(access.can_review_serial_counts(self.batch_reviewer))
			preview = workspace.preview_serial_valuation(name)
			self.assertTrue(preview["cost_available"])
			self.assertEqual({row["serial_no"]: row["valuation_rate"] for row in preview["items"]},
				{serials[0]: 100, serials[2]: expected_cost})
			self.assertEqual(preview["net_variance_value"], -expected_cost)
			with patch("retailedge.stock_count_access.should_hide_cost_price", return_value=True):
				self.assertFalse(workspace.get_serial_count(name)["can_approve"])
				with self.assertRaises(frappe.PermissionError):
					workspace.preview_serial_valuation(name)
			with self.assertRaises(frappe.TimestampMismatchError):
				workspace.approve_serial_count(name, "stale")
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(COUNT, name).submit()
			approved = workspace.approve_serial_count(name, modified)
			self.assertEqual(approved["docstatus"], 1)
			self.assertEqual(approved["approved_by"], self.batch_reviewer)
			self.assertEqual(approved["count_status"], "Awaiting Reconciliation")
			self.assertEqual(approved["valuation"]["net_variance_value"], -expected_cost)
			self.assertFalse(approved["can_edit"])
			self.assertEqual(frappe.db.count(COUNT_VALUATION, {"stock_count": name}), 1)
			with patch("retailedge.stock_count_access.should_hide_cost_price", return_value=True):
				self.assertNotIn("valuation", workspace.get_serial_count(name))
				self.assertNotIn("net_variance_value", workspace.get_register(
					{"reference": name}, basis="Serial")["rows"][0])
				with self.assertRaises(frappe.PermissionError):
					get_approved_valuation(name)
			balanced = workspace.approve_serial_count(balanced["name"], str(balanced["modified"]))
			self.assertEqual(balanced["count_status"], "Balanced")
			self.assertEqual(balanced["valuation"]["net_variance_value"], 0)
			with self.assertRaises(frappe.ValidationError):
				service.create_reconciliation_draft(balanced["name"])
			with patch.object(valuation, "_native_serial_rates", return_value={}):
				unvalued = workspace.approve_serial_count(unvalued["name"], str(unvalued["modified"]))
				self.assertEqual(unvalued["count_status"], "Valuation Review Required")
				self.assertIsNone(unvalued["valuation"]["net_variance_value"])
			full = workspace.approve_serial_count(full["name"], str(full["modified"]))
			self.assertTrue(full["can_prepare_reconciliation"])
			snapshot, frozen = valuation.read_frozen_serial_snapshot(frappe.get_doc(COUNT, name))
			if batches[0]:
				lock_serial_posting_scope(snapshot)
				self.assertEqual(read_serial_ledger_guard(snapshot, locked=True), frozen)
				self.assertTrue(approved["can_prepare_reconciliation"])
				permission = frappe.has_permission
				def deny_bundle_write(doctype, ptype="read", *args, **kwargs):
					if doctype == "Serial and Batch Bundle" and ptype == "write":
						return False
					return permission(doctype, ptype, *args, **kwargs)
				before = frappe.db.count("Serial and Batch Bundle", {"item_code": values["items"][0]["item_code"]})
				with patch.object(frappe, "has_permission", side_effect=deny_bundle_write):
					self.assertFalse(workspace.get_serial_count(name)["can_prepare_reconciliation"])
					# Full depletion does not require the additional retained-bundle permission.
					self.assertTrue(workspace.get_serial_count(full["name"])["can_prepare_reconciliation"])
					with self.assertRaises(frappe.PermissionError):
						service.create_reconciliation_draft(name)
				self.assertEqual(frappe.db.count("Serial and Batch Bundle",
					{"item_code": values["items"][0]["item_code"]}), before)
				self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": name}))
				partial = service.create_reconciliation_draft(name)
				self.assertEqual(service.create_reconciliation_draft(name)["name"], partial["name"])
				partial_doc = frappe.get_doc(service.NATIVE, partial["name"])
				row = partial_doc.items[0]
				self.assertEqual((row.qty, row.current_qty, row.valuation_rate), (1, 2, 100))
				self.assertEqual(row.current_valuation_rate, full_cost / 2)
				self.assertTrue(row.reconcile_all_serial_batch)
				self.assertFalse(row.use_serial_batch_fields)
				inward = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
				self.assertEqual([(entry.serial_no, entry.batch_no) for entry in inward.entries],
					[(serials[0], batches[0])])
				self.assertEqual(partial_doc.difference_amount, -expected_cost)
				self._assert_serial_post_and_reverse(values["items"][0]["item_code"], serials,
					partial_doc.name, name, missing_cost=expected_cost, batches=batches)
				with self.assertRaises(frappe.ValidationError):
					service.create_reconciliation_draft(full["name"])
				frappe.set_user("Administrator")
				full = capture({serials[0], serials[2]})
				frappe.set_user(self.batch_reviewer)
				full = workspace.approve_serial_count(full["name"], str(full["modified"]))
				result = service.create_reconciliation_draft(full["name"])
				self.assertEqual(result["docstatus"], 0)
				self.assertEqual(service.create_reconciliation_draft(full["name"])["name"], result["name"])
				draft = frappe.get_doc(service.NATIVE, result["name"])
				row = draft.items[0]
				self.assertEqual((row.qty, row.current_qty, row.valuation_rate), (0, 2, full_cost / 2))
				self.assertTrue(row.reconcile_all_serial_batch)
				self.assertFalse(row.serial_and_batch_bundle)
				outward = frappe.get_doc("Serial and Batch Bundle", row.current_serial_and_batch_bundle)
				self.assertEqual({entry.serial_no: entry.batch_no for entry in outward.entries},
					{serials[0]: batches[0], serials[2]: batches[1]})
				self.assertEqual(draft.difference_amount, -full_cost)
				self._assert_serial_post_and_reverse(values["items"][0]["item_code"], serials,
					draft.name, full["name"], full=True, missing_cost=expected_cost, batches=batches)
			else:
				# Real native receipt/issue/re-receipt manifest, including
				# the previously issued serial absent from this warehouse.
				lock_serial_posting_scope(snapshot)
				self.assertEqual(read_serial_ledger_guard(snapshot, locked=True), frozen)
				self.assertTrue(approved["can_prepare_reconciliation"])
				with patch.dict(frappe.conf, {"retailedge_stock_count_serial_handoff_enabled": 0}):
					with self.assertRaises(frappe.PermissionError):
						service.create_reconciliation_draft(name)
				result = service.create_reconciliation_draft(name)
				self.assertEqual(result["docstatus"], 0)
				self.assertEqual(service.create_reconciliation_draft(name)["name"], result["name"])
				draft = frappe.get_doc(service.NATIVE, result["name"])
				self.assertEqual(len(draft.items), 1)
				row = draft.items[0]
				self.assertEqual(get_serial_nos(row.serial_no), [serials[0]])
				self.assertEqual(set(get_serial_nos(row.current_serial_no)), {serials[0], serials[2]})
				self.assertEqual((row.current_qty, row.qty, row.valuation_rate), (2, 1, 100))
				self.assertEqual(row.current_valuation_rate, full_cost / 2)
				self.assertEqual(draft.difference_amount, -expected_cost)
				tampered = frappe.get_doc(service.NATIVE, draft.name)
				tampered.items[0].serial_no = serials[2]
				with self.assertRaises(frappe.ValidationError):
					tampered.save()
				with patch.object(service, "posting_enabled", return_value=True), patch.object(
					service, "batch_posting_enabled", return_value=True,
				), patch.object(service, "serial_posting_enabled", return_value=False):
					with self.assertRaises(frappe.ValidationError):
						frappe.get_doc(service.NATIVE, draft.name).submit()
				for doctype in ("Stock Ledger Entry", "GL Entry"):
					self.assertFalse(frappe.db.exists(doctype, {"voucher_type": service.NATIVE, "voucher_no": draft.name}))
				self._assert_serial_post_and_reverse(values["items"][0]["item_code"], serials,
					draft.name, name, missing_cost=expected_cost)
				# Cancellation restores quantities, not the frozen ledger history.
				# A previously approved count cannot be reused after the movement.
				with self.assertRaises(frappe.ValidationError):
					service.create_reconciliation_draft(full["name"])
				frappe.set_user("Administrator")
				fresh = capture({serials[0], serials[2]})
				frappe.set_user(self.batch_reviewer)
				fresh = workspace.approve_serial_count(fresh["name"], str(fresh["modified"]))
				self.assertTrue(fresh["can_prepare_reconciliation"])
				self.assertEqual(fresh["valuation"]["net_variance_value"], -full_cost)
				result = service.create_reconciliation_draft(fresh["name"])
				self.assertEqual(result["docstatus"], 0)
				self.assertEqual(service.create_reconciliation_draft(fresh["name"])["name"], result["name"])
				draft = frappe.get_doc(service.NATIVE, result["name"])
				row = draft.items[0]
				self.assertEqual((row.qty, row.current_qty, row.valuation_rate), (0, 2, full_cost / 2))
				self.assertTrue(row.reconcile_all_serial_batch)
				self.assertFalse(row.use_serial_batch_fields)
				self.assertFalse(row.serial_and_batch_bundle)
				self.assertFalse(row.serial_no)
				outward = frappe.get_doc("Serial and Batch Bundle", row.current_serial_and_batch_bundle)
				self.assertEqual({entry.serial_no for entry in outward.entries}, {serials[0], serials[2]})
				self.assertEqual(outward.docstatus, 0)
				self.assertEqual(draft.difference_amount, -full_cost)
				with patch.object(service, "posting_enabled", return_value=True), patch.object(
					service, "serial_posting_enabled", return_value=False,
				):
					with self.assertRaises(frappe.ValidationError):
						frappe.get_doc(service.NATIVE, draft.name).submit()
				self._assert_serial_post_and_reverse(values["items"][0]["item_code"], serials,
					draft.name, fresh["name"], full=True, missing_cost=expected_cost)
			self.assertEqual(get_stock_balance(values["items"][0]["item_code"], self.warehouse), 2)


	def _assert_serial_post_and_reverse(self, item, serials, draft_name, count_name, *, full=False, missing_cost=100, batches=None):
		from retailedge import stock_count_serial_posting as posting
		from retailedge.stock_count_serial_valuation import _native_serial_rates

		count = frappe.get_doc(COUNT, count_name)
		retained = set() if full else {serials[0]}
		shortage = 2 if full else 1
		shortage_value = missing_cost + (100 if full else 0)

		def present():
			return {row["serial_no"] for source in posting._current_snapshot(count)["items"]
				for row in source["serials"]}

		def assert_batches(qty):
			if batches:
				from erpnext.stock.doctype.batch.batch import get_batch_qty
				actual = {row.batch_no: row.qty for row in get_batch_qty(
					item_code=item, warehouse=self.warehouse, for_stock_levels=True,
					ignore_reserved_stock=True, consider_negative_batches=True, do_not_check_future_batches=True)}
				self.assertEqual(actual, dict(zip(batches, qty)))

		with (
			patch.object(service, "posting_enabled", return_value=True),
			patch.object(service, "serial_posting_enabled", return_value=True),
			stock_fixture.TestQARuntimeSupplierStockAcceptance._temporary_perpetual_inventory(self),
		):
			self.assertEqual(present(), {serials[0], serials[2]})
			assert_batches((1, 1))
			# Force failure after the real native stock/GL write and explicitly
			# roll back the test transaction to verify atomicity.
			frappe.db.savepoint("serial_count_postcondition")
			try:
				with patch.object(posting, "_assert_gl", side_effect=frappe.ValidationError("Injected serial GL failure")):
					with self.assertRaisesRegex(frappe.ValidationError, "Injected serial GL failure"):
						frappe.get_doc(service.NATIVE, draft_name).submit()
			finally:
				frappe.db.rollback(save_point="serial_count_postcondition")
				frappe.clear_document_cache(service.NATIVE, draft_name)
			self.assertEqual(frappe.db.get_value(service.NATIVE, draft_name, "docstatus"), 0)
			self.assertEqual(present(), {serials[0], serials[2]})
			for doctype in ("Stock Ledger Entry", "GL Entry"):
				self.assertFalse(frappe.db.exists(doctype, {"voucher_type": service.NATIVE, "voucher_no": draft_name}))
			self.assertFalse(frappe.db.get_value(service.HANDOFF, {"stock_count": count_name}, "serial_posted_fingerprint"))
			draft = frappe.get_doc(service.NATIVE, draft_name)
			draft.submit()
			self.assertEqual(draft.docstatus, 1)
			self.assertEqual(present(), retained)
			assert_batches((0, 0) if full else (1, 0))
			self.assertEqual(get_stock_balance(item, self.warehouse), len(retained))
			self.assertEqual(workspace.get_serial_count(count_name)["action_status"], "Reconciled")
			for serial in (serials[0], serials[2]):
				warehouse = frappe.db.get_value("Serial No", serial, "warehouse")
				if serial in retained:
					self.assertEqual(warehouse, self.warehouse)
				else:
					self.assertFalse(warehouse)
			if retained:
				self.assertEqual(_native_serial_rates(count, item, frappe.utils.now_datetime(),
					sorted(retained)), {serial: 100 for serial in retained})
			link = frappe.db.get_value(service.HANDOFF, {"stock_count": count_name},
				["serial_posted_cutoff", "serial_posted_fingerprint"], as_dict=True)
			self.assertTrue(link.serial_posted_cutoff)
			self.assertTrue(link.serial_posted_fingerprint)
			ledger = frappe.get_all("Stock Ledger Entry", filters={
				"voucher_type": service.NATIVE, "voucher_no": draft.name, "is_cancelled": 0,
			}, fields=["actual_qty", "stock_value_difference", "serial_and_batch_bundle"])
			movement_count = 1 if full else 2
			self.assertEqual(len(ledger), movement_count)
			self.assertEqual(sum(row.actual_qty for row in ledger), -shortage)
			self.assertAlmostEqual(sum(row.stock_value_difference for row in ledger), -shortage_value)
			self.assertEqual(len({row.serial_and_batch_bundle for row in ledger}), movement_count)
			if full:
				self.assertEqual(ledger[0].actual_qty, -2)
				self.assertEqual(ledger[0].serial_and_batch_bundle, draft.items[0].current_serial_and_batch_bundle)
				self.assertFalse(draft.items[0].serial_and_batch_bundle)
			gl = frappe.get_all("GL Entry", filters={"voucher_type": service.NATIVE,
				"voucher_no": draft.name, "is_cancelled": 0}, fields=["debit", "credit", "account"])
			self.assertTrue(gl)
			self.assertAlmostEqual(sum(row.debit - row.credit for row in gl), 0)
			self.assertAlmostEqual(sum(row.debit - row.credit for row in gl if row.account == draft.expense_account), shortage_value)
			self.assertFalse(recount.can_start_recount(count, basis="Serial"))
			with patch.object(service, "serial_posting_enabled", return_value=False):
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(service.NATIVE, draft.name).cancel()
			with patch.object(posting, "_record", return_value=frappe._dict(
				serial_posted_cutoff=link.serial_posted_cutoff, serial_posted_fingerprint="changed",
			)):
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(service.NATIVE, draft.name).cancel()
			draft.reload()
			draft.cancel()
			self.assertEqual(draft.docstatus, 2)
			self.assertEqual(present(), {serials[0], serials[2]})
			assert_batches((1, 1))
			self.assertEqual(get_stock_balance(item, self.warehouse), 2)
			self.assertEqual(_native_serial_rates(count, item, frappe.utils.now_datetime(),
				[serials[0], serials[2]]), {serials[0]: 100, serials[2]: missing_cost})
			self.assertEqual(workspace.get_serial_count(count_name)["action_status"], "Reconciliation Cancelled")
			self.assertEqual(service.create_reconciliation_draft(count_name)["docstatus"], 2)
			self.assertEqual(get_approved_valuation(count_name)["net_variance_value"], -shortage_value)
			self.assertEqual(frappe.db.get_value(service.HANDOFF, {"stock_count": count_name},
				"serial_posted_fingerprint"), link.serial_posted_fingerprint)

	def test_batch_only_history_uses_native_cutoff_and_preserves_zero_identity(self):
		# Batch/serial capability is opt-in on the pinned ERPNext test site.
		# Use the native Single setter (which invalidates its caches) only
		# for this fixture, and restore the original setting on every exit.
		field = "enable_serial_and_batch_no_for_item"
		original = frappe.db.get_single_value("Stock Settings", field, cache=False)
		try:
			frappe.db.set_single_value("Stock Settings", field, 1, update_modified=False)
			# make_stock_entry selects the native standard type by purpose.
			# The common test fixture creates Material Receipt; this test
			# also issues stock to prove that zero-net identities survive.
			stock_fixture.TestQARuntimeSupplierStockAcceptance._ensure_stock_entry_type("Material Issue")
			self._assert_batch_history()
		finally:
			frappe.db.set_single_value("Stock Settings", field, original, update_modified=False)

	def _assert_batch_history(self):
		from datetime import datetime

		from retailedge.stock_count_batch_baseline import read_batch_count_baseline
		from retailedge.stock_count_batch_evidence import prepare_batch_draft_evidence

		item = frappe.get_doc({
			"doctype": "Item", "item_code": f"COUNT-BATCH-{uuid4().hex[:10]}",
			"item_name": "Stock Count Batch QA Item", "item_group": ITEM_GROUP,
			"stock_uom": "Nos", "is_stock_item": 1, "has_batch_no": 1,
		}).insert().name
		first, second, later = [
			frappe.get_doc({"doctype": "Batch", "batch_id": f"COUNT-{uuid4().hex[:12]}", "item": item}).insert().name
			for _ in range(3)
		]
		day = nowdate()
		for batch, qty, posting_time in (
			(first, 4, "00:00:01"), (second, 3, "00:00:02"),
		):
			make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=qty, rate=100,
				company=COMPANY, batch_no=batch, posting_date=day, posting_time=posting_time)
		# Empty one lot before the historic cutoff. It must still be present
		# even though omitting it would not change native item-level parity.
		make_stock_entry(item_code=item, from_warehouse=self.warehouse, qty=3,
			company=COMPANY, batch_no=second, posting_date=day, posting_time="00:00:03")
		make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=2, rate=100,
			company=COMPANY, batch_no=later, posting_date=day, posting_time="00:00:04")
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			scope = dict(company=COMPANY, branch=self.branch, warehouse=self.warehouse,
				as_at_date=day, item_codes=[item])
			historical = read_batch_count_baseline(
				**scope, frozen_cutoff=datetime.fromisoformat(f"{day}T00:00:03"),
			)
			row = historical["items"][0]
			self.assertEqual(row["system_qty"], 4)
			self.assertEqual({r["batch_no"]: r["system_qty"] for r in row["batches"]}, {first: 4, second: 0})
			# Physical stock still includes an expired lot; dispatch availability does not.
			expired = frappe.get_doc("Batch", first)
			expired.expiry_date = frappe.utils.add_days(day, -1)
			expired.save()
			current = read_batch_count_baseline(**scope)["items"][0]
			self.assertEqual(current["system_qty"], 6)
			self.assertEqual({r["batch_no"]: r["system_qty"] for r in current["batches"]},
				{first: 4, second: 0, later: 2})
			initial = prepare_batch_draft_evidence(**scope)
			self.assertFalse(initial["complete"])
			self.assertEqual(initial["batches_counted"], 0)
			physical = [
				{"item_code": item, "batch_no": batch, "counted": 1, "physical_qty": qty}
				for batch, qty in ((first, 3), (second, 0), (later, 3))
			]
			captured = prepare_batch_draft_evidence(**scope, rows=physical, previous=initial)
			self.assertTrue(captured["complete"])
			self.assertEqual(captured["batches_counted"], 3)
			self.assertEqual(captured["batches_with_differences"], 2)
			self.assertEqual(captured["quantity_differences"],
				[{"stock_uom": "Nos", "shortage_qty": 1, "excess_qty": 1}])
			self.assertEqual({r["batch_no"]: r["variance_qty"] for r in captured["items"]},
				{first: -1, second: 0, later: 1})
			# Persist exactly the qualified quantity evidence through the native
			# parent/child lifecycle, with the development gate explicitly scoped.
			values = {
				"doctype": COUNT, "count_basis": "Batch",
				**{key: scope[key] for key in ("company", "branch", "warehouse", "as_at_date")},
				"items": [{"item_code": item}],
			}
			with patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=False):
				with self.assertRaises(frappe.PermissionError):
					frappe.get_doc(values).insert()
				with self.assertRaises(frappe.PermissionError):
					workspace.save_batch_count(values)
				with self.assertRaises(frappe.PermissionError):
					workspace.get_register(basis="Batch")
				with self.assertRaises(frappe.PermissionError):
					workspace.search_options("item", company=COMPANY, branch=self.branch, count_basis="Batch")
			with patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=True):
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc({**values, "items": physical}).insert()
				batch_options = workspace.search_options("item", txt=item, company=COMPANY, branch=self.branch, count_basis="Batch")
				self.assertEqual([option["value"] for option in batch_options], [item])
				self.assertEqual(workspace.search_options("item", txt=item, company=COMPANY, branch=self.branch), [])
				initial_sheet = workspace.save_batch_count(values)
				self.assertEqual(initial_sheet["count_basis"], "Batch")
				self.assertNotIn("ledger_fingerprint", initial_sheet)
				self.assertFalse(initial_sheet["can_approve"])
				sheet = frappe.get_doc(COUNT, initial_sheet["name"])
				self.assertEqual(sheet.count_basis, "Batch")
				self.assertEqual(sheet.docstatus, 0)
				self.assertEqual(sheet.count_status, "Counting")
				self.assertEqual({r.batch_no: r.system_qty for r in sheet.items},
					{first: 4, second: 0, later: 2})
				self.assertTrue(all(not r.counted and not r.counted_by for r in sheet.items))
				identities = {r.batch_no: r.name for r in sheet.items}
				quantities = {r["batch_no"]: r["physical_qty"] for r in physical}
				for row in sheet.items:
					row.update({"counted": 1, "physical_qty": quantities[row.batch_no],
						"reason": "QA physical count", "system_qty": 999, "variance_qty": 999,
						"counted_by": self.reviewer})
				sheet.save()
				sheet = frappe.get_doc(COUNT, sheet.name)
				self.assertEqual(sheet.items_counted, 3)
				self.assertEqual(sheet.variance_items, 2)
				self.assertEqual(sheet.count_status, "Counting")
				self.assertEqual({r.batch_no: r.variance_qty for r in sheet.items},
					{first: -1, second: 0, later: 1})
				self.assertEqual({r.batch_no: r.name for r in sheet.items}, identities)
				self.assertTrue(all(r.counted_by == "Administrator" and r.counted_on for r in sheet.items))
				provenance = {r.name: r.counted_on for r in sheet.items}
				sheet.notes = "Unchanged quantities"
				sheet.save()
				self.assertEqual({r.name: r.counted_on for r in frappe.get_doc(COUNT, sheet.name).items}, provenance)
				self.assertEqual(workspace.get_register({"reference": sheet.name})["rows"], [])
				batch_register = workspace.get_register({"reference": sheet.name, "count_status": "Counting"}, basis="Batch")
				self.assertEqual([row["name"] for row in batch_register["rows"]], [sheet.name])
				self.assertEqual(batch_register["rows"][0]["quantity_differences"],
					[{"stock_uom": "Nos", "shortage_qty": 1, "excess_qty": 1}])
				self.assertNotIn("net_variance_value", batch_register["rows"][0])
				detail = workspace.get_batch_count(sheet.name)
				self.assertEqual({row["batch_no"]: row["physical_qty"] for row in detail["items"]}, quantities)
				self.assertNotIn("ledger_fingerprint", detail)
				self.assertNotIn("valuation", detail)
				self.assertFalse(detail["can_prepare_reconciliation"])
				self.assertTrue(detail["can_recount"])
				self.assertTrue(detail["can_abandon"])
				values_copy = {**values, "notes": "Saved via workspace",
					"items": [{**row, "name": "spoofed", "system_qty": 999, "counted_by": self.reviewer}
						for row in detail["items"]]}
				with self.assertRaises(frappe.TimestampMismatchError):
					workspace.save_batch_count(values_copy, sheet.name, "stale")
				with self.assertRaises(frappe.ValidationError):
					workspace.save_batch_count({**values_copy, "items": values_copy["items"][:-1]}, sheet.name, str(detail["modified"]))
				saved = workspace.save_batch_count(values_copy, sheet.name, str(detail["modified"]))
				sheet = frappe.get_doc(COUNT, sheet.name)
				self.assertEqual(saved["notes"], "Saved via workspace")
				self.assertEqual({r.batch_no: r.name for r in sheet.items}, identities)
				self.assertEqual({r.name: r.counted_on for r in sheet.items}, provenance)
				self.assertEqual({r.batch_no: r.system_qty for r in sheet.items}, {first: 4, second: 0, later: 2})
				with self.assertRaises(frappe.PermissionError):
					workspace.get_count(sheet.name)
				with self.assertRaises(frappe.PermissionError):
					workspace.approve_count(sheet.name, str(sheet.modified))
				with self.assertRaises(frappe.PermissionError):
					service.create_reconciliation_draft(sheet.name)
				self.assertFalse(recount.can_start_recount(sheet))
				self.assertFalse(recount.can_close_count(sheet))
				self.assertTrue(recount.can_start_recount(sheet, basis="Batch"))
				self.assertTrue(recount.can_close_count(sheet, basis="Batch"))
				# Administrator still cannot create a native batch closure directly.
				with self.assertRaises(frappe.PermissionError):
					frappe.get_doc({"doctype": recount.RECOUNT, "stock_count": sheet.name,
						"reason": "Bypass", "requested_by": "Administrator", "requested_on": frappe.utils.now_datetime(),
					}).insert()
				with self.assertRaises(frappe.PermissionError):
					workspace.start_recount(sheet.name, str(sheet.modified), "Wrong register")
				self.assertFalse(frappe.db.exists(COUNT_VALUATION, {"stock_count": sheet.name}))
				self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": sheet.name}))
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(COUNT, sheet.name).submit()
				changed = frappe.get_doc(COUNT, sheet.name)
				changed.count_basis = "Item"
				with self.assertRaises(frappe.ValidationError):
					changed.save()
				changed = frappe.get_doc(COUNT, sheet.name)
				changed.items[0].batch_no, changed.items[1].batch_no = changed.items[1].batch_no, changed.items[0].batch_no
				with self.assertRaises(frappe.ValidationError):
					changed.save()
				self.assertEqual(frappe.db.get_value(COUNT, sheet.name, "docstatus"), 0)
				frappe.set_user(self.reviewer)
				try:
					self.assertFalse(frappe.has_permission(COUNT, "read",
						doc=frappe.get_doc(COUNT, sheet.name), ignore_share_permissions=True))
					self.assertEqual(frappe.get_list(COUNT, filters={"name": sheet.name}, fields=["name"]), [])
					for operation in (
						lambda: workspace.get_batch_count(sheet.name),
						lambda: workspace.get_register(basis="Batch"),
						lambda: workspace.save_batch_count(values_copy, sheet.name, str(sheet.modified)),
						lambda: workspace.search_options("item", company=COMPANY, branch=self.branch, count_basis="Batch"),
						lambda: workspace.start_batch_recount(sheet.name, str(sheet.modified), "Denied"),
						lambda: workspace.abandon_batch_count(sheet.name, str(sheet.modified), "Denied"),
					):
						with self.assertRaises(frappe.PermissionError):
							operation()
				finally:
					frappe.set_user("Administrator")
				self._assert_operational_batch_read(sheet, quantities, values_copy)
				self._assert_operational_batch_capture(sheet, values_copy)
			with patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=False):
				with self.assertRaises(frappe.PermissionError):
					frappe.get_doc(COUNT, sheet.name).save()
				with self.assertRaises(frappe.PermissionError):
					workspace.get_batch_count(sheet.name)
				with self.assertRaises(frappe.PermissionError):
					workspace.start_batch_recount(sheet.name, str(sheet.modified), "Gate off")
				with self.assertRaises(frappe.PermissionError):
					workspace.abandon_batch_count(sheet.name, str(sheet.modified), "Gate off")
			# Actual intervening stock entry invalidates the saved candidate
			# even though the original frozen native quantities still match.
			make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=1, rate=100,
				company=COMPANY, batch_no=later)
			with self.assertRaises(frappe.ValidationError):
				prepare_batch_draft_evidence(**scope, rows=physical, previous=captured)
			with patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=True):
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(COUNT, sheet.name).save()
			self.assertEqual(frappe.db.get_value(COUNT, sheet.name, "docstatus"), 0)
			self.assertEqual({r.batch_no: r.name for r in frappe.get_doc(COUNT, sheet.name).items}, identities)
			with self.assertRaises(frappe.ValidationError):
				workspace.save_count({
					**{key: scope[key] for key in ("company", "branch", "warehouse", "as_at_date")},
					"items": [{"item_code": item, "counted": 1, "physical_qty": 4}],
				})
			# Recount at a fresh cutoff includes new identities and does not copy
			# the physical quantities, original row names or provenance.
			new_lot = frappe.get_doc({"doctype": "Batch", "batch_id": f"COUNT-{uuid4().hex[:12]}", "item": item}).insert().name
			make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=2, rate=100,
				company=COMPANY, batch_no=new_lot)
			with patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=True):
				original = workspace.get_batch_count(sheet.name)
				with self.assertRaises(frappe.TimestampMismatchError):
					workspace.start_batch_recount(sheet.name, "stale", "Refresh balance")
				with self.assertRaises(frappe.ValidationError):
					workspace.start_batch_recount(sheet.name, str(original["modified"]), "")
				replacement = workspace.start_batch_recount(sheet.name, str(original["modified"]), "Stock moved")
				self.assertNotEqual(replacement["name"], sheet.name)
				self.assertTrue(replacement["is_recount"])
				self.assertTrue(replacement["can_edit"])
				self.assertEqual(replacement["count_basis"], "Batch")
				self.assertEqual({r["batch_no"]: r["system_qty"] for r in replacement["items"]},
					{first: 4, second: 0, later: 3, new_lot: 2})
				self.assertTrue(all(not r["counted"] and not r["counted_by"] for r in replacement["items"]))
				self.assertEqual(workspace.start_batch_recount(sheet.name, str(original["modified"]), "Retry")["name"], replacement["name"])
				self.assertEqual(frappe.db.count(recount.RECOUNT, {"stock_count": sheet.name}), 1)
				old = workspace.get_batch_count(sheet.name)
				self.assertEqual(old["action_status"], "Recounted")
				self.assertEqual(old["recount"]["replacement_count"], replacement["name"])
				self.assertEqual(old["recount"]["reason"], "Stock moved")
				self.assertFalse(old["can_edit"])
				self.assertFalse(old["can_recount"])
				self.assertFalse(old["can_abandon"])
				self.assertEqual({r["batch_no"]: r["physical_qty"] for r in old["items"]}, quantities)
				self.assertEqual({r.batch_no: r.name for r in frappe.get_doc(COUNT, sheet.name).items}, identities)
				self.assertEqual({r.name: r.counted_on for r in frappe.get_doc(COUNT, sheet.name).items}, provenance)
				self.assertEqual(workspace.get_register({"reference": sheet.name, "count_status": "Counting"}, basis="Batch")["rows"], [])
				closed_rows = workspace.get_register({"reference": sheet.name, "count_status": "Recounted"}, basis="Batch", page_size=1)
				self.assertEqual([r["name"] for r in closed_rows["rows"]], [sheet.name])
				self.assertEqual(closed_rows["rows"][0]["action_status"], "Recounted")
				with self.assertRaises(frappe.PermissionError):
					workspace.save_batch_count(values_copy, sheet.name, str(old["modified"]))
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(COUNT, sheet.name).save()
				with self.assertRaises(frappe.ValidationError):
					workspace.abandon_batch_count(sheet.name, str(old["modified"]), "Already replaced")
				# Native Advanced onload uses the same closed-state evidence.
				from frappe.desk.form.load import run_onload
				native = frappe.get_doc(COUNT, sheet.name)
				run_onload(native)
				self.assertFalse(native.get_onload("batch_count_editable"))
				self.assertEqual(native.get_onload("batch_closure_status"), "Recounted")
				name, modified = replacement["name"], str(replacement["modified"])
				native = frappe.get_doc(COUNT, name)
				native.as_at_date = frappe.utils.add_days(nowdate(), -1)
				with self.assertRaises(frappe.ValidationError):
					native.save()
				closed = workspace.abandon_batch_count(name, modified, "Count stopped")
				self.assertEqual(closed["action_status"], "Abandoned")
				self.assertFalse(closed["can_edit"])
				self.assertNotIn("replacement_count", closed["recount"])
				self.assertEqual(workspace.abandon_batch_count(name, modified, "Retry")["recount"]["reason"], "Count stopped")
				self.assertEqual([r["name"] for r in workspace.get_register(
					{"reference": name, "count_status": "Abandoned"}, basis="Batch")["rows"]], [name])
				with self.assertRaises(frappe.ValidationError):
					workspace.start_batch_recount(name, modified, "Already closed")
				for count_name in (sheet.name, name):
					self.assertFalse(frappe.db.exists(COUNT_VALUATION, {"stock_count": count_name}))
					self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": count_name}))
				self.assertEqual(get_stock_balance(item, self.warehouse), 9)
			disabled = frappe.get_doc("Batch", second)
			disabled.disabled = 1
			disabled.save()
			with self.assertRaises(frappe.ValidationError):
				read_batch_count_baseline(**scope)

	def _assert_operational_batch_read(self, sheet, quantities, values):
		from frappe.client import get as native_get
		from frappe.desk.form.load import run_onload
		from retailedge import stock_count_batch_access as batch_access

		with patch.object(batch_access, "batch_read_enabled", return_value=True):
			frappe.set_user(self.batch_reader)
			try:
				self.assertTrue(batch_access.can_read_batch_counts(self.batch_reader))
				context = workspace.get_context()
				self.assertTrue(context["can_view_batch"])
				self.assertFalse(context["can_capture_batch"])
				detail = workspace.get_batch_count(sheet.name)
				self.assertEqual({row["batch_no"]: row["physical_qty"] for row in detail["items"]}, quantities)
				for action in ("can_edit", "can_recount", "can_abandon", "can_approve", "can_prepare_reconciliation"):
					self.assertFalse(detail[action], action)
				self.assertNotIn("valuation", detail)
				self.assertNotIn("ledger_fingerprint", detail)
				self.assertEqual([r["name"] for r in workspace.get_register(
					{"reference": sheet.name}, basis="Batch", page_size=1)["rows"]], [sheet.name])
				self.assertEqual(frappe.get_list(COUNT, filters={"name": sheet.name}, pluck="name"), [sheet.name])
				self.assertEqual(workspace.get_register({"reference": sheet.name})["rows"], [])
				native = native_get(COUNT, sheet.name)
				self.assertEqual(len(native["items"]), len(quantities))
				# Native as_dict retains absent DocType fields as null.
				self.assertIsNone(native.get("ledger_fingerprint"))
				self.assertIsNone(native.get("evidence_sha256"))
				doc = frappe.get_doc(COUNT, sheet.name)
				run_onload(doc)
				self.assertFalse(doc.get_onload("batch_count_editable"))
				for action in ("write", "submit", "cancel", "delete", "share", "print", "export"):
					self.assertFalse(frappe.has_permission(COUNT, action, doc=doc, ignore_share_permissions=True), action)
				for action in (
					lambda: workspace.save_batch_count(values, sheet.name, str(sheet.modified)),
					lambda: workspace.save_batch_count(values),
					lambda: workspace.start_batch_recount(sheet.name, str(sheet.modified), "Denied"),
					lambda: workspace.abandon_batch_count(sheet.name, str(sheet.modified), "Denied"),
					lambda: workspace.search_options("item", company=COMPANY, branch=self.branch, count_basis="Batch"),
					lambda: frappe.get_doc(COUNT, sheet.name).save(),
					lambda: frappe.get_doc(COUNT, sheet.name).submit(),
				):
					with self.assertRaises(frappe.PermissionError):
						action()
				for scope_patch in (
					patch("retailedge.stock_count_access._scope_locations", return_value={}),
					patch.object(batch_access, "get_user_permissions", return_value={"Batch": [{"doc": "Restricted"}]}),
					patch.object(batch_access, "batch_read_enabled", return_value=False),
				):
					with scope_patch:
						self.assertFalse(frappe.has_permission(COUNT, "read", doc=doc, ignore_share_permissions=True))
						self.assertEqual(frappe.get_list(COUNT, filters={"name": sheet.name}, fields=["name"]), [])
						with self.assertRaises(frappe.PermissionError):
							workspace.get_batch_count(sheet.name)
			finally:
				frappe.set_user("Administrator")
			# Recreate a pre-hardening Version on the disposable fixture only.
			version = frappe.get_doc({"doctype": "Version", "ref_doctype": COUNT,
				"docname": sheet.name, "data": '{"changed":[["notes","old","new"]]}'}).insert()
			frappe.db.set_value("Version", version.name, "data",
				'{"changed":[["ledger_fingerprint","old-private","new-private"]]}')
			try:
				frappe.set_user(self.batch_reader)
				self.assertFalse(frappe.has_permission(COUNT, "read", doc=sheet.name, ignore_share_permissions=True))
				self.assertEqual(frappe.get_list(COUNT, filters={"name": sheet.name}, fields=["name"]), [])
				with self.assertRaises(frappe.PermissionError):
					native_get(COUNT, sheet.name)
			finally:
				frappe.set_user("Administrator")
				frappe.db.delete("Version", {"name": version.name})


	def _assert_operational_batch_capture(self, original, values):
		from frappe.client import get as native_get, insert as native_insert, save as native_save, set_value
		from frappe.desk.form.load import run_onload
		from retailedge import stock_count_batch_access as batch_access

		item = original.items[0].item_code
		initial = {key: values[key] for key in ("company", "branch", "warehouse", "as_at_date")}
		initial.update({"count_basis": "Batch", "items": [{"item_code": item}]})
		with (
			patch.object(batch_access, "batch_read_enabled", return_value=True),
			patch.object(batch_access, "batch_write_enabled", return_value=True),
			patch.object(recount, "_batch_closure_enabled", return_value=False),
			patch("retailedge.stock_count_access.should_hide_cost_price", return_value=True),
		):
			frappe.set_user(self.batch_reader)
			try:
				from frappe.model import get_permitted_fields

				# The native scalar list deliberately excludes Table fields.
				fields = get_permitted_fields(COUNT, user=self.batch_reader, permission_type="write")
				self.assertNotIn("items", fields)
				self.assertTrue({"company", "branch", "warehouse", "as_at_date", "notes"}.issubset(fields))
				self.assertTrue(batch_access._has_items_table_access(self.batch_reader, "write"))
				self.assertTrue(batch_access.can_capture_batch_counts(self.batch_reader))
				self.assertTrue(workspace.get_context()["can_capture_batch"])
				self.assertIn(item, [row["value"] for row in workspace.search_options(
					"item", txt=item, company=COMPANY, branch=self.branch, count_basis="Batch")])
				with self.assertRaises(frappe.PermissionError):
					native_insert({"doctype": COUNT, **initial})
				sheet = workspace.save_batch_count(initial)
				self.assertTrue(sheet["can_edit"])
				self.assertFalse(sheet["can_approve"])
				self.assertFalse(sheet["can_recount"])
				self.assertFalse(sheet["can_abandon"])
				self.assertEqual(sheet["items_counted"], 0)
				self.assertEqual({row["batch_no"] for row in sheet["items"]}, {row.batch_no for row in original.items})
				name, modified = sheet["name"], str(sheet["modified"])
				physical = {**initial, "items": [
					{**row, "counted": 1, "physical_qty": 0, "reason": "QA zero count",
						"system_qty": 999, "counted_by": "Administrator"}
					for row in sheet["items"]
				]}
				with self.assertRaises(frappe.TimestampMismatchError):
					workspace.save_batch_count(physical, name, "stale")
				with self.assertRaises(frappe.ValidationError):
					workspace.save_batch_count({**physical, "items": physical["items"][:-1]}, name, modified)
				with patch("retailedge.stock_count_access._scope_locations", return_value={}):
					with self.assertRaises(frappe.PermissionError):
						workspace.save_batch_count(physical, name, modified)
					with self.assertRaises(frappe.PermissionError):
						workspace.save_batch_count(initial)
				saved = workspace.save_batch_count(physical, name, modified)
				self.assertEqual(saved["items_counted"], len(sheet["items"]))
				self.assertTrue(all(row["counted"] and row["physical_qty"] == 0
					and row["counted_by"] == self.batch_reader and row["counted_on"] for row in saved["items"]))
				self.assertEqual({row["batch_no"]: row["system_qty"] for row in saved["items"]},
					{row["batch_no"]: row["system_qty"] for row in sheet["items"]})
				self.assertNotIn("ledger_fingerprint", saved)
				self.assertNotIn("evidence_sha256", saved)
				self.assertNotIn("valuation", saved)
				native = frappe.get_doc(COUNT, name)
				self.assertTrue(native.ledger_fingerprint)
				self.assertFalse(frappe.has_permission(COUNT, "write", doc=native, ignore_share_permissions=True))
				run_onload(native)
				self.assertFalse(native.get_onload("batch_count_editable"))
				self.assertIsNone(native_get(COUNT, name).get("ledger_fingerprint"))
				for action in (
					lambda: native_save(native.as_dict()),
					lambda: set_value(COUNT, name, "notes", "Bypass"),
					lambda: set_value("RetailEdge Stock Count Item", native.items[0].name, "physical_qty", 9),
					lambda: workspace.start_batch_recount(name, str(saved["modified"]), "Denied"),
					lambda: workspace.abandon_batch_count(name, str(saved["modified"]), "Denied"),
					lambda: workspace.approve_count(name, str(saved["modified"])),
				):
					with self.assertRaises(frappe.PermissionError):
						action()
				with patch.object(batch_access, "batch_write_enabled", return_value=False):
					self.assertFalse(workspace.get_batch_count(name)["can_edit"])
					with self.assertRaises(frappe.PermissionError):
						workspace.save_batch_count(physical, name, str(saved["modified"]))
				self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": name}))
				self.assertFalse(frappe.db.exists(COUNT_VALUATION, {"stock_count": name}))
				self._assert_operational_batch_closure(saved, physical)
			finally:
				frappe.set_user("Administrator")

	def _assert_operational_batch_closure(self, original, values):
		from frappe.client import save as native_save
		from retailedge import stock_count_batch_access as batch_access

		name, modified = original["name"], str(original["modified"])
		with patch.object(recount, "_batch_closure_enabled", return_value=True):
			before = workspace.get_batch_count(name)
			self.assertTrue(before["can_recount"])
			self.assertTrue(before["can_abandon"])
			self.assertFalse(before["native_editable"])
			with self.assertRaises(frappe.TimestampMismatchError):
				workspace.start_batch_recount(name, "stale", "Recheck")
			with self.assertRaises(frappe.ValidationError):
				workspace.abandon_batch_count(name, modified, "")
			with patch.object(batch_access, "batch_write_enabled", return_value=False):
				self.assertFalse(workspace.get_batch_count(name)["can_recount"])
				with self.assertRaises(frappe.PermissionError):
					workspace.start_batch_recount(name, modified, "Denied")
			with patch("retailedge.stock_count_access._scope_locations", return_value={}):
				with self.assertRaises(frappe.PermissionError):
					workspace.abandon_batch_count(name, modified, "Out of scope")
			# Private closure links are never a generic native document action.
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc({"doctype": recount.RECOUNT, "stock_count": name,
					"reason": "Direct bypass", "requested_by": self.batch_reader,
					"requested_on": frappe.utils.now_datetime()}).insert(ignore_permissions=True)
			replacement = workspace.start_batch_recount(name, modified, "Recheck physical count")
			new_name = replacement["name"]
			self.assertNotEqual(new_name, name)
			self.assertTrue(replacement["is_recount"])
			self.assertTrue(replacement["can_edit"])
			self.assertFalse(replacement["native_editable"])
			self.assertTrue(all(not row["counted"] and not row["counted_by"] for row in replacement["items"]))
			self.assertEqual({row["batch_no"]: row["system_qty"] for row in replacement["items"]},
				{row["batch_no"]: row["system_qty"] for row in before["items"]})
			self.assertEqual(workspace.start_batch_recount(name, modified, "Retry")["name"], new_name)
			self.assertEqual(frappe.db.count(recount.RECOUNT, {"stock_count": name}), 1)
			old = workspace.get_batch_count(name)
			self.assertEqual(old["items"], before["items"])
			self.assertEqual(old["action_status"], "Recounted")
			self.assertFalse(old["can_edit"])
			self.assertFalse(old["can_recount"])
			self.assertFalse(old["can_abandon"])
			self.assertEqual(old["recount"]["requested_by"], self.batch_reader)
			self.assertEqual(old["recount"]["replacement_count"], new_name)
			self.assertNotIn("ledger_fingerprint", old)
			self.assertEqual([row["name"] for row in workspace.get_register(
				{"reference": name, "count_status": "Recounted"}, basis="Batch")["rows"]], [name])
			with self.assertRaises(frappe.PermissionError):
				workspace.save_batch_count(values, name, modified)
			with self.assertRaises(frappe.PermissionError):
				native_save(frappe.get_doc(COUNT, new_name).as_dict())
			with self.assertRaises(frappe.ValidationError):
				workspace.abandon_batch_count(name, modified, "Opposing action")
			new_modified = str(replacement["modified"])
			closed = workspace.abandon_batch_count(new_name, new_modified, "Counting stopped")
			self.assertEqual(closed["action_status"], "Abandoned")
			self.assertEqual(closed["recount"]["requested_by"], self.batch_reader)
			self.assertFalse(closed["can_edit"])
			self.assertEqual(workspace.abandon_batch_count(new_name, new_modified, "Retry")["recount"]["reason"],
				"Counting stopped")
			with self.assertRaises(frappe.ValidationError):
				workspace.start_batch_recount(new_name, new_modified, "Opposing action")
			for count_name in (name, new_name):
				self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": count_name}))
				self.assertFalse(frappe.db.exists(COUNT_VALUATION, {"stock_count": count_name}))
			self.assertEqual(get_stock_balance(before["items"][0]["item_code"], self.warehouse), 6)


	def test_batch_cost_review_approval_and_native_reconciliation_draft(self):
		from retailedge import stock_count_batch_access as batch_access
		from retailedge import stock_count_batch_reconciliation as batch_handoff

		# Real native lot receipts with intentionally different unit rates.
		# Restore Stock Settings even when the fixture fails.
		settings = ("enable_serial_and_batch_no_for_item", "do_not_use_batchwise_valuation")
		old_settings = {field: frappe.db.get_single_value("Stock Settings", field, cache=False) for field in settings}
		try:
			for field, value in zip(settings, (1, 0)):
				frappe.db.set_single_value("Stock Settings", field, value, update_modified=False)
			item = frappe.get_doc({
				"doctype": "Item", "item_code": f"COUNT-VALUATION-{uuid4().hex[:10]}",
				"item_name": "Batch Valuation QA Item", "item_group": ITEM_GROUP,
				"stock_uom": "Nos", "is_stock_item": 1, "has_batch_no": 1,
			}).insert().name
			first, second, empty = [frappe.get_doc({"doctype": "Batch", "batch_id": f"COUNT-{uuid4().hex[:12]}",
				"item": item}).insert().name for _ in range(3)]
			day = nowdate()
			for batch, qty, rate, time in ((first, 4, 100, "00:00:01"), (second, 2, 160, "00:00:02"),
				(empty, 1, 80, "00:00:03")):
				make_stock_entry(item_code=item, to_warehouse=self.warehouse, qty=qty, rate=rate,
					company=COMPANY, batch_no=batch, posting_date=day, posting_time=time)
			stock_fixture.TestQARuntimeSupplierStockAcceptance._ensure_stock_entry_type("Material Issue")
			make_stock_entry(item_code=item, from_warehouse=self.warehouse, qty=1, company=COMPANY,
				batch_no=empty, posting_date=day, posting_time="00:00:04")
			with (
				patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}),
				patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=True),
				patch.object(batch_access, "batch_read_enabled", return_value=True),
				patch.object(batch_access, "batch_review_enabled", return_value=True),
				patch.object(batch_handoff, "batch_handoff_enabled", return_value=True),
			):
				scope = {"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse, "as_at_date": day,
					"count_basis": "Batch", "items": [{"item_code": item}]}
				def capture(quantities):
					initial = workspace.save_batch_count(scope)
					values = {**scope, "items": [
						{**row, "counted": 1, "physical_qty": quantities[row["batch_no"]],
							"reason": "Counted physical quantity"} for row in initial["items"]
					]}
					return workspace.save_batch_count(values, initial["name"], str(initial["modified"]))
				sheet = capture({first: 3, second: 3, empty: 0})
				balanced = capture({first: 4, second: 2, empty: 0})
				unvalued = capture({first: 4, second: 2, empty: 1})
				zero = capture({first: 0, second: 2, empty: 0})
				name, modified = sheet["name"], str(sheet["modified"])
				self.assertEqual(sheet["count_status"], "Ready for Review")
				self.assertFalse(sheet["can_approve"])
				with self.assertRaises(frappe.PermissionError):
					workspace.approve_batch_count(name, modified)
				with self.assertRaises(frappe.PermissionError):
					frappe.get_doc(COUNT, name).submit()
				frappe.set_user(self.batch_reviewer)
				self.assertTrue(batch_access.can_review_batch_counts(self.batch_reviewer))
				preview = workspace.preview_batch_valuation(name)
				self.assertTrue(preview["cost_available"])
				self.assertEqual({row["batch_no"]: row["valuation_rate"] for row in preview["items"]},
					{first: 100, second: 160, empty: None})
				self.assertEqual(preview["shortage_value"], 100)
				self.assertEqual(preview["excess_value"], 160)
				self.assertEqual(preview["net_variance_value"], 60)
				with patch("retailedge.stock_count_access.should_hide_cost_price", return_value=True):
					self.assertFalse(workspace.get_batch_count(name)["can_approve"])
					with self.assertRaises(frappe.PermissionError):
						workspace.preview_batch_valuation(name)
					with self.assertRaises(frappe.PermissionError):
						workspace.approve_batch_count(name, modified)
				with self.assertRaises(frappe.TimestampMismatchError):
					workspace.approve_batch_count(name, "stale")
				with self.assertRaises(frappe.PermissionError):
					frappe.get_doc(COUNT, name).submit()
				approved = workspace.approve_batch_count(name, modified)
				self.assertEqual(approved["docstatus"], 1)
				self.assertEqual(approved["count_status"], "Awaiting Reconciliation")
				self.assertEqual(approved["approved_by"], self.batch_reviewer)
				self.assertFalse(approved["can_edit"])
				self.assertEqual(approved["valuation"]["net_variance_value"], 60)
				self.assertEqual(frappe.db.count(COUNT_VALUATION, {"stock_count": name}), 1)
				self.assertEqual([row["name"] for row in workspace.get_register(
					{"reference": name, "count_status": "Awaiting Reconciliation"}, basis="Batch")["rows"]], [name])
				with patch("retailedge.stock_count_access.should_hide_cost_price", return_value=True):
					self.assertNotIn("valuation", workspace.get_batch_count(name))
					self.assertNotIn("net_variance_value", workspace.get_register(
						{"reference": name}, basis="Batch")["rows"][0])
					with self.assertRaises(frappe.PermissionError):
						get_approved_valuation(name)
				balanced = workspace.approve_batch_count(balanced["name"], str(balanced["modified"]))
				self.assertEqual(balanced["count_status"], "Balanced")
				self.assertEqual(balanced["valuation"]["net_variance_value"], 0)
				with self.assertRaises(frappe.ValidationError):
					service.create_reconciliation_draft(balanced["name"])
				self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": balanced["name"]}))
				unavailable = workspace.preview_batch_valuation(unvalued["name"])
				self.assertFalse(unavailable["cost_available"])
				self.assertIsNone(unavailable["net_variance_value"])
				unvalued = workspace.approve_batch_count(unvalued["name"], str(unvalued["modified"]))
				self.assertEqual(unvalued["count_status"], "Valuation Review Required")
				with self.assertRaises(frappe.ValidationError):
					service.create_reconciliation_draft(unvalued["name"])
				zero = workspace.approve_batch_count(zero["name"], str(zero["modified"]))
				self.assertEqual(zero["valuation"]["net_variance_value"], -400)
				zero_result = service.create_reconciliation_draft(zero["name"])
				zero_draft = frappe.get_doc(service.NATIVE, zero_result["name"])
				self.assertEqual([(row.batch_no, row.qty, row.current_qty) for row in zero_draft.items],
					[(first, 0, 4)])
				self.assertEqual(zero_draft.difference_amount, -400)
				with patch.object(batch_handoff, "batch_handoff_enabled", return_value=False):
					with self.assertRaises(frappe.PermissionError):
						service.create_reconciliation_draft(name)
				result = service.create_reconciliation_draft(name)
				self.assertEqual(result["docstatus"], 0)
				self.assertEqual(service.create_reconciliation_draft(name)["name"], result["name"])
				self.assertEqual(frappe.db.count(service.HANDOFF, {"stock_count": name}), 1)
				draft = frappe.get_doc(service.NATIVE, result["name"])
				self.assertEqual({row.batch_no: (row.current_qty, row.qty, row.valuation_rate) for row in draft.items},
					{first: (4, 3, 100), second: (2, 3, 160)})
				self.assertEqual(draft.difference_amount, 60)
				self.assertEqual(workspace.get_batch_count(name)["action_status"], "Reconciliation Draft")
				tampered = frappe.get_doc(service.NATIVE, draft.name)
				tampered.items[0].valuation_rate += 1
				with self.assertRaises(frappe.ValidationError):
					tampered.save()
				with patch.object(service, "posting_enabled", return_value=True), patch.object(service, "batch_posting_enabled", return_value=False):
					with self.assertRaises(frappe.ValidationError):
						draft.submit()
				self.assertEqual(frappe.db.get_value(service.NATIVE, draft.name, "docstatus"), 0)
				for doctype in ("Stock Ledger Entry", "GL Entry"):
					self.assertFalse(frappe.db.exists(doctype, {"voucher_type": service.NATIVE, "voucher_no": draft.name}))
				self.assertEqual(get_stock_balance(item, self.warehouse), 6)
				self._assert_native_batch_post_and_reverse(item, first, second, empty, draft.name, name, zero_draft.name)
		finally:
			frappe.set_user("Administrator")
			for field, value in old_settings.items():
				frappe.db.set_single_value("Stock Settings", field, value, update_modified=False)


	def _assert_native_batch_post_and_reverse(self, item, first, second, empty, draft_name, count_name, stale_zero_draft):
		from erpnext.stock.doctype.batch.batch import get_batch_qty
		from retailedge import stock_count_batch_posting as posting

		def quantities():
			return {row.batch_no: row.qty for row in get_batch_qty(
				item_code=item, warehouse=self.warehouse, for_stock_levels=True,
				ignore_reserved_stock=True, consider_negative_batches=True, do_not_check_future_batches=True,
			)}
		with (
			patch.object(service, "posting_enabled", return_value=True),
			patch.object(service, "batch_posting_enabled", return_value=True),
			stock_fixture.TestQARuntimeSupplierStockAcceptance._temporary_perpetual_inventory(self),
		):
			# Simulate a native postcondition failure after native ledger/GL
			# creation. The request transaction must not leave partial evidence.
			frappe.db.savepoint("batch_count_postcondition")
			try:
				with patch.object(posting, "_assert_gl", side_effect=frappe.ValidationError("Injected postcondition failure")):
					with self.assertRaisesRegex(frappe.ValidationError, "Injected postcondition failure"):
						frappe.get_doc(service.NATIVE, draft_name).submit()
			finally:
				frappe.db.rollback(save_point="batch_count_postcondition")
				frappe.clear_document_cache(service.NATIVE, draft_name)
			self.assertEqual(frappe.db.get_value(service.NATIVE, draft_name, "docstatus"), 0)
			self.assertEqual(quantities(), {first: 4, second: 2, empty: 0})
			for doctype in ("Stock Ledger Entry", "GL Entry"):
				self.assertFalse(frappe.db.exists(doctype, {"voucher_type": service.NATIVE, "voucher_no": draft_name}))
			self.assertFalse(frappe.db.get_value(service.HANDOFF, {"stock_count": count_name}, "batch_posted_fingerprint"))
			draft = frappe.get_doc(service.NATIVE, draft_name)
			draft.submit()
			self.assertEqual(draft.docstatus, 1)
			self.assertEqual(quantities(), {first: 3, second: 3, empty: 0})
			self.assertEqual(get_stock_balance(item, self.warehouse), 6)
			self.assertEqual(workspace.get_batch_count(count_name)["action_status"], "Reconciled")
			link = frappe.db.get_value(service.HANDOFF, {"stock_count": count_name},
				["batch_posted_cutoff", "batch_posted_fingerprint"], as_dict=True)
			self.assertTrue(link.batch_posted_cutoff)
			self.assertTrue(link.batch_posted_fingerprint)
			ledger = frappe.get_all("Stock Ledger Entry", filters={
				"voucher_type": service.NATIVE, "voucher_no": draft.name, "is_cancelled": 0,
			}, fields=["actual_qty", "stock_value_difference", "serial_and_batch_bundle"])
			self.assertEqual(len(ledger), 4)
			self.assertEqual(sum(row.actual_qty for row in ledger), 0)
			self.assertAlmostEqual(sum(row.stock_value_difference for row in ledger), 60)
			self.assertEqual(len({row.serial_and_batch_bundle for row in ledger}), 4)
			gl = frappe.get_all("GL Entry", filters={
				"voucher_type": service.NATIVE, "voucher_no": draft.name, "is_cancelled": 0,
			}, fields=["debit", "credit", "account"])
			self.assertTrue(gl)
			self.assertAlmostEqual(sum(row.debit - row.credit for row in gl if row.account == draft.expense_account), -60)
			self.assertAlmostEqual(sum(row.debit - row.credit for row in gl), 0)
			self.assertFalse(recount.can_start_recount(frappe.get_doc(COUNT, count_name), basis="Batch"))
			# A changed private posting fingerprint cannot authorize reversal.
			with patch.object(posting, "_handoff_record", return_value=frappe._dict(
				batch_posted_cutoff=link.batch_posted_cutoff, batch_posted_fingerprint="changed",
			)):
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(service.NATIVE, draft.name).cancel()
			draft.reload()
			draft.cancel()
			self.assertEqual(draft.docstatus, 2)
			self.assertEqual(quantities(), {first: 4, second: 2, empty: 0})
			self.assertEqual(get_stock_balance(item, self.warehouse), 6)
			self.assertEqual(workspace.get_batch_count(count_name)["action_status"], "Reconciliation Cancelled")
			self.assertEqual(service.create_reconciliation_draft(count_name)["docstatus"], 2)
			self.assertEqual(get_approved_valuation(count_name)["net_variance_value"], 60)
			# Even though cancellation restored quantities, a different
			# previously approved sheet must not silently reuse the old guard.
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc(service.NATIVE, stale_zero_draft).submit()
			self.assertEqual(frappe.db.get_value(service.NATIVE, stale_zero_draft, "docstatus"), 0)
			frappe.set_user("Administrator")
			scope = {"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "count_basis": "Batch", "items": [{"item_code": item}]}
			initial = workspace.save_batch_count(scope)
			values = {**scope, "items": [{**row, "counted": 1,
				"physical_qty": 0 if row["batch_no"] == first else row["system_qty"],
				"reason": "Zero physical stock"} for row in initial["items"]]}
			sheet = workspace.save_batch_count(values, initial["name"], str(initial["modified"]))
			frappe.set_user(self.batch_reviewer)
			approved = workspace.approve_batch_count(sheet["name"], str(sheet["modified"]))
			self.assertEqual(approved["valuation"]["net_variance_value"], -400)
			zero = frappe.get_doc(service.NATIVE, service.create_reconciliation_draft(sheet["name"])["name"])
			zero.submit()
			self.assertEqual(quantities(), {first: 0, second: 2, empty: 0})
			self.assertEqual(get_stock_balance(item, self.warehouse), 2)
			self.assertEqual(len(frappe.get_all("Stock Ledger Entry", filters={
				"voucher_type": service.NATIVE, "voucher_no": zero.name, "is_cancelled": 0,
			}, fields=["name"])), 1)
			zero.cancel()
			self.assertEqual(quantities(), {first: 4, second: 2, empty: 0})
			self.assertEqual(get_stock_balance(item, self.warehouse), 6)

	def test_balanced_count_retains_valuation_and_no_reconciliation(self):
		count = self._count_and_approve(5)
		self.assertEqual(count.count_status, "Balanced")
		self._assert_register_status(count.name, "Balanced", "Reconciled")
		self.assertTrue(frappe.db.exists(COUNT_VALUATION, {"stock_count": count.name}))
		self.assertEqual(get_approved_valuation(count.name)["net_variance_value"], 0)
		with self.assertRaises(frappe.ValidationError):
			service.create_reconciliation_draft(count.name)
		self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": count.name}))

	def test_discrepancy_creates_one_native_draft_without_posting(self):
		count = self._count_and_approve(3)
		self.assertEqual(count.count_status, "Awaiting Reconciliation")
		self._assert_register_status(count.name, "Awaiting Reconciliation", "Reconciliation Draft")
		self.assertEqual(get_approved_valuation(count.name)["net_variance_value"], -200)
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			first = service.create_reconciliation_draft(count.name)
			second = service.create_reconciliation_draft(count.name)
			self.assertEqual(first["name"], second["name"])
			self.assertTrue(second["existing"])
			draft = frappe.get_doc(service.NATIVE, first["name"])
			self.assertEqual(draft.docstatus, 0)
			self._assert_register_status(count.name, "Reconciliation Draft", "Awaiting Reconciliation")
			self.assertEqual(draft.get("items")[0].qty, 3)
			self.assertEqual(draft.get("items")[0].current_qty, 5)
			self.assertEqual(draft.get("items")[0].warehouse, self.warehouse)
			self.assertEqual(frappe.db.count(service.HANDOFF, {"stock_count": count.name}), 1)
			with self.assertRaises(frappe.ValidationError):
				draft.submit()
			self.assertEqual(frappe.db.get_value(service.NATIVE, draft.name, "docstatus"), 0)
			for doctype in ("Stock Ledger Entry", "GL Entry"):
				self.assertFalse(frappe.db.exists(doctype, {
					"voucher_type": service.NATIVE, "voucher_no": draft.name,
				}))


	def test_guarded_native_posting_and_cancellation(self):
		count = self._count_and_approve(3)
		with (
			patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}),
			patch.dict(frappe.conf),
			stock_fixture.TestQARuntimeSupplierStockAcceptance._temporary_perpetual_inventory(self),
		):
			frappe.conf.pop(posting.POSTING_CONFIG, None)
			context = settings_page.get_settings_context()
			disabled = settings_page.save_settings({posting.POSTING_FIELD: 0}, modified=context["modified"])
			self.assertFalse(service.posting_enabled())
			result = service.create_reconciliation_draft(count.name)
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc(service.NATIVE, result["name"]).submit()
			self.assertEqual(frappe.db.get_value(service.NATIVE, result["name"], "docstatus"), 0)
			enabled = settings_page.save_settings({posting.POSTING_FIELD: 1}, modified=disabled["modified"])
			self.assertTrue(service.posting_enabled())
			draft = frappe.get_doc(service.NATIVE, result["name"])
			draft.submit()
			self.assertEqual(draft.docstatus, 1)
			self._assert_register_status(count.name, "Reconciled", "Reconciliation Draft")
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 3)
			ledger = frappe.get_all("Stock Ledger Entry", filters={
				"voucher_type": service.NATIVE, "voucher_no": draft.name, "is_cancelled": 0,
			}, fields=["actual_qty", "qty_after_transaction", "stock_value_difference"])
			self.assertEqual(len(ledger), 1)
			self.assertEqual(ledger[0].qty_after_transaction, 3)
			# Native ordinary-item reconciliation records an absolute balance, not a signed movement.
			self.assertEqual(ledger[0].qty_after_transaction - draft.get("items")[0].current_qty, -2)
			self.assertAlmostEqual(ledger[0].stock_value_difference, -200)
			gl = frappe.get_all("GL Entry", filters={
				"voucher_type": service.NATIVE, "voucher_no": draft.name, "is_cancelled": 0,
			}, fields=["debit", "credit"])
			self.assertTrue(gl)
			self.assertAlmostEqual(sum(row.debit for row in gl), 200)
			self.assertAlmostEqual(sum(row.credit for row in gl), 200)
			self.assertFalse(recount.can_start_recount(count))
			# Disabling is immediately effective, including on the native reversal,
			# but does not modify stock or cancel already posted documents.
			disabled = settings_page.save_settings({posting.POSTING_FIELD: 0}, modified=enabled["modified"])
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc(service.NATIVE, draft.name).cancel()
			self.assertEqual(frappe.db.get_value(service.NATIVE, draft.name, "docstatus"), 1)
			settings_page.save_settings({posting.POSTING_FIELD: 1}, modified=disabled["modified"])
			draft = frappe.get_doc(service.NATIVE, draft.name)
			draft.cancel()
			self.assertEqual(draft.docstatus, 2)
			self._assert_register_status(count.name, "Reconciliation Cancelled", "Reconciled")
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 5)
			self.assertEqual(service.create_reconciliation_draft(count.name)["docstatus"], 2)
			self.assertTrue(recount.can_start_recount(count))
			self.assertTrue(frappe.db.exists(service.HANDOFF, {"stock_count": count.name}))
			self.assertEqual(get_approved_valuation(count.name)["net_variance_value"], -200)
			settings_page.save_settings({posting.POSTING_FIELD: 0}, modified=settings_page.get_settings_context()["modified"])
			self.assertFalse(service.posting_enabled())

	def test_posting_setting_is_admin_only_revision_checked_and_versioned(self):
		settings = posting.RETAILEDGE_SETTINGS_DOCTYPE
		with patch.dict(frappe.conf):
			frappe.conf.pop(posting.POSTING_CONFIG, None)
			frappe.set_user(self.reviewer)
			context = settings_page.get_settings_context()
			disabled = settings_page.save_settings({posting.POSTING_FIELD: 0}, modified=context["modified"])
			with self.assertRaises(frappe.TimestampMismatchError):
				settings_page.save_settings({posting.POSTING_FIELD: 1}, modified="stale")
			with patch.dict(frappe.conf, {posting.POSTING_CONFIG: 0}):
				locked = settings_page.get_settings_context()
				field = next(field for group in locked["groups"] for section in group["sections"]
					for field in section["fields"] if field["fieldname"] == posting.POSTING_FIELD)
				self.assertTrue(field["read_only"])
				self.assertEqual(field["value"], 0)
				with self.assertRaises(frappe.ValidationError):
					settings_page.save_settings({posting.POSTING_FIELD: 1}, modified=locked["modified"])
				native = frappe.get_single(settings)
				native.set(posting.POSTING_FIELD, 1)
				with self.assertRaises(frappe.ValidationError):
					native.save()
			enabled = settings_page.save_settings({posting.POSTING_FIELD: 1}, modified=disabled["modified"])
			self.assertTrue(service.posting_enabled())
			versions = frappe.get_all("Version", filters={"ref_doctype": settings, "docname": settings, "owner": self.reviewer},
				fields=["data"], order_by="creation desc", limit=10)
			self.assertTrue(any(
				change[0] == posting.POSTING_FIELD and change[1] != change[2]
				for version in versions for change in frappe.parse_json(version.data).get("changed", [])
			))
			frappe.set_user("Administrator")
			user = f"stock-posting-settings-{uuid4().hex[:10]}@example.invalid"
			_ensure_permission_user(user, "Stock Settings Denial", ("Stock User",))
			frappe.set_user(user)
			for action in (
				settings_page.get_settings_context,
				lambda: settings_page.save_settings({posting.POSTING_FIELD: 0}, modified=enabled["modified"]),
			):
				with self.assertRaises(frappe.PermissionError):
					action()
			native = frappe.get_single(settings)
			native.set(posting.POSTING_FIELD, 0)
			with self.assertRaises(frappe.PermissionError):
				native.save()
			self.assertTrue(service.posting_enabled())
			frappe.set_user(self.reviewer)
			settings_page.save_settings({posting.POSTING_FIELD: 0}, modified=enabled["modified"])
			self.assertFalse(service.posting_enabled())

	def test_guarded_posting_rejects_intervening_receipt(self):
		count = self._count_and_approve(3)
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			result = service.create_reconciliation_draft(count.name)
			frappe.set_user("Administrator")
			make_stock_entry(item_code=self.item, to_warehouse=self.warehouse, qty=1, rate=100, company=COMPANY)
			frappe.set_user(self.reviewer)
			with patch.object(service, "posting_enabled", return_value=True), self.assertRaises(frappe.ValidationError):
				frappe.get_doc(service.NATIVE, result["name"]).submit()
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 6)
			self.assertEqual(frappe.db.get_value(service.NATIVE, result["name"], "docstatus"), 0)


	def test_difference_reason_is_required_for_both_workspace_and_native_approval(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			values = {
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1,
					"physical_qty": 3, "reason": "  "}],
			}
			sheet = workspace.save_count(values)
			name = sheet["name"]
			frappe.set_user(self.reviewer)
			self.assertFalse(workspace.get_count(name)["can_approve"])
			with self.assertRaises(frappe.PermissionError):
				workspace.approve_count(name, str(sheet["modified"]))
			with self.assertRaisesRegex(frappe.ValidationError, "Enter a reason for every stock difference"):
				frappe.get_doc(COUNT, name).submit()
			self.assertEqual(frappe.db.get_value(COUNT, name, "docstatus"), 0)
			frappe.set_user("Administrator")
			values["items"][0]["reason"] = "Damaged stock"
			sheet = workspace.save_count(values, name=name, modified=str(sheet["modified"]))
			frappe.set_user(self.reviewer)
			self.assertTrue(workspace.get_count(name)["can_approve"])
			approved = workspace.approve_count(name, str(sheet["modified"]))
			self.assertEqual(approved["docstatus"], 1)
			self.assertEqual(approved["items"][0]["reason"], "Damaged stock")

	def test_workspace_count_sheet_and_permission_aware_register(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			values = {
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 0, "physical_qty": 0}],
			}
			sheet = workspace.save_count(values)
			self.assertEqual(sheet["items"][0]["system_qty"], 5)
			self.assertEqual(sheet["count_status"], "Counting")
			self.assertNotIn("ledger_fingerprint", sheet)
			self.assertIsNone(sheet["valuation"])
			values["items"][0].update({"counted": 1, "physical_qty": 3, "reason": "Physical shortage",
				"system_qty": 999, "valuation_rate": 999, "variance_qty": 999})
			values["docstatus"] = 1
			with self.assertRaises(frappe.TimestampMismatchError):
				workspace.save_count(values, name=sheet["name"], modified="stale")
			saved = workspace.save_count(values, name=sheet["name"], modified=str(sheet["modified"]))
			self.assertEqual(saved["docstatus"], 0)
			self.assertEqual(saved["items"][0]["system_qty"], 5)
			self.assertEqual(saved["items"][0]["variance_qty"], -2)
			self.assertFalse(saved["can_approve"])
			self.assertNotIn("valuation_rate", saved["items"][0])
			frappe.set_user(self.reviewer)
			review = workspace.get_count(saved["name"])
			self.assertTrue(review["can_approve"])
			self.assertEqual(workspace.preview_valuation(saved["name"])["net_variance_value"], -200)
			approved = workspace.approve_count(saved["name"], str(saved["modified"]))
			self.assertEqual(approved["docstatus"], 1)
			self.assertFalse(approved["can_edit"])
			self.assertEqual(approved["valuation"]["net_variance_value"], -200)
			rows = workspace.get_register({"company": COMPANY, "branch": self.branch,
				"reference": saved["name"]})["rows"]
			self.assertEqual(len(rows), 1)
			self.assertEqual(rows[0]["net_variance_value"], -200)
			self.assertEqual(rows[0]["quantity_differences"], [
				{"stock_uom": "Nos", "shortage_qty": 2.0, "excess_qty": 0.0},
			])
			with patch("retailedge.stock_count_access.should_hide_cost_price", return_value=True):
				hidden = workspace.get_count(saved["name"])
				self.assertIsNone(hidden["valuation"])
				self.assertFalse(hidden["can_prepare_reconciliation"])
				rows = workspace.get_register({"reference": saved["name"]})["rows"]
				self.assertEqual(len(rows), 1)
				self.assertNotIn("net_variance_value", rows[0])
				self.assertEqual(rows[0]["quantity_differences"][0]["shortage_qty"], 2.0)
				with self.assertRaises(frappe.PermissionError):
					workspace.preview_valuation(saved["name"])


	def test_recount_preserves_approved_evidence_and_blocks_linked_draft(self):
		count = self._count_and_approve(3)
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			native = service.create_reconciliation_draft(count.name)
			original = workspace.get_count(count.name)
			replacement = workspace.start_recount(count.name, str(original["modified"]), "Recheck physical shortage")
			retry = workspace.start_recount(count.name, str(original["modified"]), "Repeated request")
			self.assertEqual(retry["name"], replacement["name"])
			self.assertNotEqual(replacement["name"], count.name)
			self.assertTrue(replacement["is_recount"])
			self.assertEqual(replacement["docstatus"], 0)
			self.assertEqual(replacement["items"][0]["system_qty"], 5)
			self.assertFalse(replacement["items"][0]["counted"])
			superseded = workspace.get_count(count.name)
			self.assertEqual(superseded["action_status"], "Recounted")
			self._assert_register_status(count.name, "Recounted", "Reconciliation Draft")
			self._assert_register_status(replacement["name"], "Counting", "Recounted")
			self.assertEqual(superseded["recount"]["replacement_count"], replacement["name"])
			self.assertEqual(superseded["recount"]["reason"], "Recheck physical shortage")
			self.assertEqual(superseded["valuation"]["net_variance_value"], -200)
			self.assertEqual(superseded["items"][0]["physical_qty"], 3)
			self.assertFalse(superseded["can_prepare_reconciliation"])
			with self.assertRaises(frappe.ValidationError):
				service.create_reconciliation_draft(count.name)
			with patch.object(service, "posting_enabled", return_value=True), self.assertRaises(frappe.ValidationError):
				frappe.get_doc(service.NATIVE, native["name"]).submit()
			self.assertEqual(frappe.db.get_value(service.NATIVE, native["name"], "docstatus"), 0)
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 5)
			self.assertEqual(frappe.db.count(recount.RECOUNT, {"stock_count": count.name}), 1)

	def test_recount_preserves_draft_and_cannot_change_replacement_scope(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			values = {
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1, "physical_qty": 2}],
			}
			original = workspace.save_count(values)
			replacement = workspace.start_recount(original["name"], str(original["modified"]), "Repeat counting")
			self.assertFalse(workspace.get_count(original["name"])["can_edit"])
			self.assertEqual(workspace.get_count(original["name"])["items"][0]["physical_qty"], 2)
			with self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
				workspace.save_count(values, name=original["name"], modified=str(original["modified"]))
			native = frappe.get_doc(COUNT, replacement["name"])
			native.as_at_date = frappe.utils.add_days(nowdate(), -1)
			with self.assertRaises(frappe.ValidationError):
				native.save()


	def test_native_file_evidence_is_private_and_protected_before_disk_mutation(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			values = {
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1, "physical_qty": 3,
					"reason": "Physical shortage"}],
			}
			sheet = workspace.save_count(values)
			content = f"Stock Count evidence {uuid4().hex}".encode()
			file = frappe.get_doc({
				"doctype": "File", "file_name": f"count-{uuid4().hex}.txt",
				"content": content, "is_private": 1, "attached_to_doctype": COUNT,
				"attached_to_name": sheet["name"], "attached_to_field": "evidence",
			}).insert()
			path = Path(file.get_full_path())
			try:
				# Native upload may already have assigned the Attach field.
				sheet = workspace.get_count(sheet["name"])
				sheet = workspace.attach_evidence(sheet["name"], str(sheet["modified"]), file.file_url)
				self.assertEqual(frappe.db.get_value(COUNT, sheet["name"], "evidence_sha256"), hashlib.sha256(content).hexdigest())
				self.assertNotIn("evidence_sha256", sheet)
				with self.assertRaises(frappe.ValidationError):
					file.save_file(content=b"replacement", overwrite=True)
				with self.assertRaises(frappe.ValidationError):
					frappe.delete_doc("File", file.name)
				self.assertEqual(path.read_bytes(), content)
				frappe.set_user(self.reviewer)
				# Out-of-band tamper detection on disposable fixture only.
				path.write_bytes(b"changed")
				with self.assertRaises(frappe.ValidationError):
					workspace.approve_count(sheet["name"], str(sheet["modified"]))
				path.write_bytes(content)
				approved = workspace.approve_count(sheet["name"], str(sheet["modified"]))
				self.assertEqual(approved["docstatus"], 1)
				frappe.set_user("Administrator")
				with self.assertRaises(frappe.ValidationError):
					frappe.delete_doc("File", file.name)
				self.assertEqual(path.read_bytes(), content)
			finally:
				# Integration transaction rolls back metadata; native rollback
				# hooks clean the fixture's file. Restore original bytes first.
				if path.exists():
					path.write_bytes(content)


	def test_count_file_access_follows_parent_not_uploader(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			sheet = workspace.save_count({
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1, "physical_qty": 2}],
			})
			frappe.set_user(self.reviewer)
			content = f"Count sheet {uuid4().hex}".encode()
			file = frappe.get_doc({
				"doctype": "File", "file_name": f"count-{uuid4().hex}.txt",
				"content": content, "is_private": 1, "attached_to_doctype": COUNT,
				"attached_to_name": sheet["name"], "attached_to_field": "evidence",
			}).insert()
			self.assertEqual(file.owner, self.reviewer)
			file = frappe.get_doc("File", file.name)
			sheet = workspace.get_count(sheet["name"])
			workspace.attach_evidence(sheet["name"], str(sheet["modified"]), file.file_url)
			self.assertTrue(frappe.has_permission("File", "read", doc=file, ignore_share_permissions=True))
			self.assertEqual(find_file_by_url(file.file_url, name=file.name).name, file.name)
			self.assertEqual(find_file_by_url(file.file_url).get_content(encodings=[]), content)
			self.assertTrue(File.zip_files([file.name]))
			# Count evidence is discoverable via the parent, never File Manager.
			self.assertFalse(frappe.get_list("File", filters={"name": file.name}, pluck="name"))
			with patch.object(File, "make_thumbnail") as make_image:
				self.assertIsNone(file.make_thumbnail())
				make_image.assert_not_called()
			# Same actual user and File owner after loss of branch eligibility.
			# Pin only scope resolution, exercising the unmodified native File,
			# parent and private URL permission entry points.
			with patch("retailedge.stock_count_access._scope_locations", return_value={}):
				self.assertFalse(frappe.has_permission(COUNT, "read", doc=sheet["name"], ignore_share_permissions=True))
				self.assertFalse(frappe.has_permission("File", "read", doc=file, ignore_share_permissions=True))
				self.assertFalse(find_file_by_url(file.file_url, name=file.name))
				self.assertFalse(find_file_by_url(file.file_url))
				with self.assertRaises(frappe.PermissionError):
					file.get_content(encodings=[])
				with self.assertRaises(frappe.PermissionError):
					File.zip_files([file.name])
				self.assertFalse(frappe.get_list("File", filters={"name": file.name}, pluck="name"))
			# Unrelated File permissions retain native behavior.
			normal_content = f"Ordinary attachment {uuid4().hex}".encode()
			normal = frappe.get_doc({
				"doctype": "File", "file_name": f"ordinary-{uuid4().hex}.txt",
				"content": normal_content, "is_private": 1,
			}).insert()
			self.assertEqual(find_file_by_url(normal.file_url).get_content(encodings=[]), normal_content)
			self.assertTrue(frappe.get_list("File", filters={"name": normal.name}, pluck="name"))
			frappe.set_user("Administrator")
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc({
					"doctype": "DocShare", "share_doctype": "File",
					"share_name": file.name, "user": self.reviewer, "read": 1,
				}).insert(ignore_permissions=True)
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc({
					"doctype": "File", "file_name": f"public-{uuid4().hex}.txt",
					"content": b"Public evidence is not allowed", "is_private": 0,
					"attached_to_doctype": COUNT, "attached_to_name": sheet["name"],
				}).insert()
			with self.assertRaises(frappe.ValidationError):
				file.create_attachment_copy("User", self.reviewer)
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc({
					"doctype": "File", "file_name": f"duplicate-{uuid4().hex}.txt",
					"content": content, "is_private": 1,
				}).insert()
			self.assertEqual(Path(file.get_full_path()).read_bytes(), content)
			# Reproduce a pre-existing ambiguous URL via metadata only. The
			# disposable fixture never writes or alters the protected blob.
			alias = frappe.get_doc({
				"doctype": "File", "name": uuid4().hex, "file_name": file.file_name,
				"file_url": file.file_url, "content_hash": file.content_hash,
				"is_private": 1, "owner": self.reviewer,
			})
			alias.db_insert()
			try:
				frappe.set_user(self.reviewer)
				self.assertFalse(find_file_by_url(file.file_url))
				self.assertFalse(find_file_by_url(file.file_url, name=alias.name))
				with self.assertRaises(frappe.PermissionError):
					alias.get_content(encodings=[])
				self.assertFalse(frappe.get_list("File", filters={"name": alias.name}, pluck="name"))
			finally:
				frappe.set_user("Administrator")
				frappe.db.delete("File", {"name": alias.name})
			self.assertEqual(find_file_by_url(file.file_url).get_content(encodings=[]), content)

	def test_abandonment_preserves_original_without_creating_replacement(self):
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			values = {
				"company": COMPANY, "branch": self.branch, "warehouse": self.warehouse,
				"as_at_date": nowdate(), "items": [{"item_code": self.item, "counted": 1, "physical_qty": 2}],
			}
			# The integration class shares a branch across tests. Derive the
			# complete prior closure population independently of the register.
			prior_names = frappe.get_all(COUNT, filters={"company": COMPANY, "branch": self.branch}, pluck="name")
			closed_names = {
				name for name in prior_names
				if (closure := recount.get_recount(name)) and not closure.replacement_count
			}
			for _ in range(2):
				original = workspace.save_count(values)
				name, modified = original["name"], str(original["modified"])
				with self.assertRaises(frappe.ValidationError):
					workspace.abandon_saved_count(name, modified, "")
				closed = workspace.abandon_saved_count(name, modified, "Count stopped")
				self.assertEqual(closed["name"], name)
				closed_names.add(name)
				self._assert_register_status(name, "Abandoned", "Ready for Review")
				self.assertEqual(closed["action_status"], "Abandoned")
				self.assertEqual(closed["items"][0]["physical_qty"], 2)
				self.assertFalse(closed["can_edit"])
				self.assertFalse(closed["can_abandon"])
				self.assertFalse(closed["can_recount"])
				self.assertNotIn("replacement_count", closed["recount"])
				self.assertEqual(workspace.abandon_saved_count(name, modified, "Retry")["recount"]["reason"], "Count stopped")
				with self.assertRaises(frappe.ValidationError):
					workspace.start_recount(name, modified, "Retry")
				with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
					workspace.save_count(values, name=name, modified=modified)
				self.assertFalse(frappe.db.exists(service.HANDOFF, {"stock_count": name}))
			# A newer open count must not consume a page of closed results.
			opened = workspace.save_count(values)
			filters = {"company": COMPANY, "branch": self.branch, "count_status": "Abandoned"}
			actual = []
			for page in range(1, len(closed_names) + 1):
				result = workspace.get_register(filters, page=page, page_size=1)
				self.assertEqual(len(result["rows"]), 1)
				self.assertEqual(result["rows"][0]["action_status"], "Abandoned")
				self.assertEqual(result["has_next"], page < len(closed_names))
				actual.append(result["rows"][0]["name"])
			self.assertEqual(len(actual), len(set(actual)))
			self.assertEqual(set(actual), closed_names)
			self.assertNotIn(opened["name"], actual)
			self.assertEqual(workspace.get_register(filters, page=len(closed_names) + 1, page_size=1)["rows"], [])
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 5)

	def test_abandoned_approved_count_cannot_post_existing_reconciliation(self):
		count = self._count_and_approve(3)
		with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
			native = service.create_reconciliation_draft(count.name)
			closed = workspace.abandon_saved_count(count.name, str(count.modified), "Do not adjust")
			self._assert_register_status(count.name, "Abandoned", "Reconciliation Draft")
			self.assertEqual(closed["action_status"], "Abandoned")
			self.assertEqual(closed["valuation"]["net_variance_value"], -200)
			self.assertFalse(closed["can_prepare_reconciliation"])
			with patch.object(service, "posting_enabled", return_value=True), self.assertRaises(frappe.ValidationError):
				frappe.get_doc(service.NATIVE, native["name"]).submit()
			self.assertEqual(get_stock_balance(self.item, self.warehouse), 5)

