from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge import stock_count_batch_access as access


class TestBatchReadAccess(unittest.TestCase):
	def test_independent_gate_and_native_permissions(self):
		user = "batch-reader@example.invalid"
		with (
			patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=True),
			patch.object(access, "batch_read_enabled", return_value=True),
			patch.object(access, "can_access", return_value=True),
			patch.object(access, "get_user_permissions", return_value={}),
			patch.object(access, "_has_items_table_access", return_value=True),
			patch.object(access.frappe, "has_permission", return_value=True),
			patch.object(access, "get_permitted_fields", side_effect=lambda dt, **kwargs: {
				"Item": ["item_name", "stock_uom"],
				"Batch": ["item", "disabled"],
				"Stock Ledger Entry": ["item_code", "warehouse", "actual_qty", "qty_after_transaction"],
				"Serial and Batch Bundle": ["item_code", "warehouse", "company"],
				"Serial and Batch Entry": ["batch_no", "qty", "warehouse"],
				access.COUNT_ITEM: ["item_code", "batch_no", "item_name", "stock_uom", "system_qty",
					"counted", "physical_qty", "variance_qty", "reason", "counted_by", "counted_on"],
			}[dt]),
			patch.object(access.frappe.db, "exists", return_value=False),
		):
			self.assertTrue(access.can_read_batch_counts(user))
			with patch.object(access, "batch_read_enabled", return_value=False):
				self.assertFalse(access.can_read_batch_counts(user))
				self.assertTrue(access.can_read_batch_counts("Administrator"))
			with patch("retailedge.stock_count_batch_capture.batch_capture_enabled", return_value=False):
				self.assertFalse(access.can_read_batch_counts(user))
				self.assertFalse(access.can_read_batch_counts("Administrator"))
			with patch.object(access, "get_user_permissions", return_value={"Batch": [{"doc": "A"}]}):
				self.assertFalse(access.can_read_batch_counts(user))
			with patch.object(access.frappe, "has_permission", side_effect=lambda dt, *args, **kwargs: dt != "Batch"):
				self.assertFalse(access.can_read_batch_counts(user))
			with patch.object(access, "get_permitted_fields", return_value=["name"]):
				self.assertFalse(access.can_read_batch_counts(user))
			with patch.object(access.frappe.db, "exists", return_value=True):
				self.assertFalse(access.can_read_batch_counts(user))
			with patch.object(access, "_has_items_table_access", return_value=False):
				self.assertFalse(access.can_read_batch_counts(user))

	def test_one_unreadable_identity_excludes_whole_count(self):
		rows = [frappe._dict(count_name=count, item_code=item, batch_no=batch, batch_item=owner)
			for count, item, batch, owner in (
				("GOOD", "A", "B1", "A"), ("GOOD", "A", "B2", "A"),
				("DENIED", "A", "B1", "A"), ("DENIED", "A", "B3", "A"),
				("WRONG", "A", "B4", "Other"), ("EMPTY", None, None, None),
			)]
		with (
			patch.object(access.frappe.db, "sql", return_value=rows) as query,
			patch.object(access.frappe.db, "exists", return_value=True),
			patch.object(access.frappe, "has_permission", side_effect=lambda dt, ptype, **kw: kw["doc"] != "B3") as native,
		):
			self.assertEqual(access.readable_batch_names("reader@example.invalid", "1=1"), ["GOOD"])
			self.assertIn("JSON_VALID", query.call_args.args[0])
			self.assertIn("ledger_fingerprint", query.call_args.args[0])
			self.assertEqual(sum(call.kwargs["doc"] == "B1" for call in native.call_args_list), 1)


	def test_capture_context_is_exact_and_resets_on_exception(self):
		user = "batch-reader@example.invalid"
		doc = frappe._dict(name="SC-1", is_new=lambda: False)
		with (
			patch.dict(frappe.local.session, {"user": user}),
			patch.object(access, "can_capture_batch_counts", return_value=True),
		):
			self.assertFalse(access.capture_context_matches(doc, user, "write"))
			with self.assertRaises(RuntimeError):
				with access.batch_capture_context("SC-1"):
					self.assertTrue(access.capture_context_matches(doc, user, "write"))
					self.assertFalse(access.capture_context_matches(doc, "other@example.invalid", "write"))
					self.assertFalse(access.capture_context_matches(frappe._dict(name="SC-2"), user, "write"))
					self.assertFalse(access.capture_context_matches(doc, user, "submit"))
					raise RuntimeError("fixture")
			self.assertFalse(access.capture_context_matches(doc, user, "write"))


	def test_capture_checks_scalar_fields_and_native_table_level_separately(self):
		user = "batch-reader@example.invalid"
		with (
			patch.object(access, "can_read_batch_counts", return_value=True),
			patch.object(access, "batch_write_enabled", return_value=True),
			patch.object(access.frappe, "has_permission", return_value=True),
			patch.object(access.frappe, "get_meta") as get_meta,
			patch.object(access, "get_permitted_fields", side_effect=lambda dt, **kwargs: {
				access.COUNT: ["company", "branch", "warehouse", "as_at_date", "notes"],
				access.COUNT_ITEM: ["item_code", "counted", "physical_qty", "reason"],
			}[dt]),
		):
			meta = get_meta.return_value
			meta.get_field.return_value = frappe._dict(fieldtype="Table", options=access.COUNT_ITEM, permlevel=0)
			meta.get_permlevel_access.return_value = [0]
			self.assertTrue(access.can_capture_batch_counts(user))
			meta.get_permlevel_access.assert_called_with("write", user=user)
			# A table-level restriction must not disappear just because the
			# child scalar fields are all permitted.
			meta.get_field.return_value.permlevel = 2
			self.assertFalse(access.can_capture_batch_counts(user))
			self.assertFalse(access._has_items_table_access(user, "read"))
			meta.get_permlevel_access.return_value = [0, 2]
			self.assertTrue(access.can_capture_batch_counts(user))
			meta.get_field.return_value.options = "Other Child"
			self.assertFalse(access.can_capture_batch_counts(user))
			meta.get_field.return_value = None
			self.assertFalse(access.can_capture_batch_counts(user))
