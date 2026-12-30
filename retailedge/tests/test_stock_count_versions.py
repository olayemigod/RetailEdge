from __future__ import annotations

import unittest

import frappe

from retailedge import stock_count_versions as versions
from retailedge.stock_count_access import COUNT, reject_count_share
from unittest.mock import patch


class TestStockCountVersionBoundary(unittest.TestCase):
	def test_redacts_only_internal_fingerprints_and_legacy_cost_fields(self):
		data = {
			"changed": [["notes", "before", "after"], ["ledger_fingerprint", "a", "b"],
				["evidence_sha256", "c", "d"], ["net_variance_value", 1, 2]],
			"added": [["items", {"item_code": "A", "physical_qty": 2, "valuation_rate": 100}]],
			"removed": [["items", {"item_code": "B", "variance_value": 200}]],
			"row_changed": [["items", 1, "row", [["physical_qty", 1, 2], ["valuation_rate", 50, 100]]]],
			"updater_reference": "Native test",
		}
		doc = frappe._dict(ref_doctype=COUNT, data=frappe.as_json(data))
		versions.sanitize_count_version(doc)
		actual = frappe.parse_json(doc.data)
		self.assertEqual(actual["changed"], [["notes", "before", "after"]])
		self.assertEqual(actual["added"], [["items", {"item_code": "A", "physical_qty": 2}]])
		self.assertEqual(actual["removed"], [["items", {"item_code": "B"}]])
		self.assertEqual(actual["row_changed"], [["items", 1, "row", [["physical_qty", 1, 2]]]])
		self.assertEqual(actual["updater_reference"], "Native test")

	def test_common_unsafe_history_predicate_and_exact_name_binding(self):
		condition = versions.safe_count_history_condition()
		for token in ("NOT EXISTS", "JSON_VALID", "ledger_fingerprint", "evidence_sha256",
			"valuation_rate", "net_variance_value", "`tabRetailEdge Stock Count`.`name`"):
			self.assertIn(token, condition)
		with patch.object(frappe.db, "sql", return_value=[]) as query:
			self.assertTrue(versions.has_safe_count_history("COUNT-1"))
			self.assertEqual(query.call_args.args[1], ("COUNT-1",))
			self.assertIn(versions.unsafe_count_version_condition(), query.call_args.args[0])
			query.return_value = [(1,)]
			self.assertFalse(versions.has_safe_count_history("COUNT-1"))
			query.reset_mock()
			self.assertTrue(versions.has_safe_count_history(None))
			query.assert_not_called()

	def test_unrelated_versions_are_not_changed(self):
		doc = frappe._dict(ref_doctype="Item", data='{"changed":[["valuation_rate",1,2]]}')
		original = doc.data
		versions.sanitize_count_version(doc)
		self.assertEqual(doc.data, original)
		self.assertTrue(versions.has_version_permission(doc, user="manager@example.invalid"))

	def test_generic_version_access_and_sharing_do_not_bypass_count_parent(self):
		for doctype in (COUNT, "RetailEdge Stock Count Valuation", "RetailEdge Stock Count Item",
			"RetailEdge Stock Count Handoff", "RetailEdge Stock Count Recount"):
			with self.subTest(doctype=doctype):
				doc = frappe._dict(ref_doctype=doctype)
				self.assertFalse(versions.has_version_permission(doc, user="manager@example.invalid"))
				self.assertTrue(versions.has_version_permission(doc, user="Administrator"))
				self.assertIn(doctype, versions.get_version_permission_query_conditions("manager@example.invalid"))
				with patch.object(frappe.db, "get_value", return_value=doctype):
					with self.assertRaises(frappe.ValidationError):
						reject_count_share(frappe._dict(share_doctype="Version", share_name="V-1"))
		self.assertEqual(versions.get_version_permission_query_conditions("Administrator"), "")
