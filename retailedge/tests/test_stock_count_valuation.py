from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge import stock_count_valuation as valuation


class TestStockCountValuation(unittest.TestCase):
	def setUp(self):
		self.doc = frappe._dict(
			name="SC-1", docstatus=1, currency="NGN", ledger_fingerprint="guard",
			items=[
				frappe._dict(item_code="A", system_qty=5, variance_qty=-2),
				frappe._dict(item_code="B", system_qty=3, variance_qty=1),
			],
		)
		self.snapshot = {
			"show_costs": True,
			"items": [
				{"item_code": "A", "system_qty": 5, "valuation_rate": 10},
				{"item_code": "B", "system_qty": 3, "valuation_rate": 30},
			],
		}

	def test_costs_are_calculated_without_mutating_count(self):
		result = valuation.calculate_valuation(self.doc, self.snapshot, currency_precision=2)
		self.assertEqual(result["shortage_value"], 20)
		self.assertEqual(result["excess_value"], 30)
		self.assertEqual(result["net_variance_value"], 10)
		self.assertNotIn("net_variance_value", self.doc)
		self.assertNotIn("valuation_rate", self.doc.get("items")[0])

	def test_missing_rate_and_changed_quantity(self):
		self.snapshot["items"][0]["valuation_rate"] = 0
		result = valuation.calculate_valuation(self.doc, self.snapshot, currency_precision=2)
		self.assertFalse(result["cost_available"])
		self.assertIsNone(result["net_variance_value"])
		self.snapshot["items"][0]["system_qty"] = 4
		with self.assertRaises(frappe.ValidationError):
			valuation.calculate_valuation(self.doc, self.snapshot, currency_precision=2)

	def test_read_denied_before_monetary_query(self):
		with (
			patch.object(valuation, "can_view_valuation", return_value=False),
			patch.object(valuation.frappe, "get_doc") as get_doc,
			patch.object(valuation.frappe.db, "get_value") as get_value,
			self.assertRaises(frappe.PermissionError),
		):
			valuation.get_approved_valuation("SC-1")
		get_doc.assert_not_called()
		get_value.assert_not_called()

	def test_parent_scope_and_approval_required(self):
		with (
			patch.object(valuation, "can_view_valuation", return_value=True),
			patch.object(valuation.frappe, "get_doc", return_value=self.doc),
			patch.object(valuation.frappe, "has_permission", return_value=False),
			patch.object(valuation.frappe.db, "get_value") as get_value,
			self.assertRaises(frappe.PermissionError),
		):
			valuation.get_approved_valuation("SC-1")
		get_value.assert_not_called()
		self.doc.docstatus = 0
		with (
			patch.object(valuation, "can_view_valuation", return_value=True),
			patch.object(valuation.frappe, "get_doc", return_value=self.doc),
			patch.object(valuation.frappe, "has_permission", return_value=True),
			patch.object(valuation.frappe.db, "get_value") as get_value,
			self.assertRaises(frappe.ValidationError),
		):
			valuation.get_approved_valuation("SC-1")
		get_value.assert_not_called()

	def test_authorized_read_returns_only_matching_approved_evidence(self):
		evidence = frappe._dict(
			currency="NGN", cost_available=1, shortage_value=20, excess_value=30,
			net_variance_value=10, ledger_fingerprint="guard", items_json="[]",
		)
		with (
			patch.object(valuation, "can_view_valuation", return_value=True),
			patch.object(valuation.frappe, "get_doc", return_value=self.doc),
			patch.object(valuation.frappe, "has_permission", return_value=True),
			patch.object(valuation.frappe.db, "get_value", return_value=evidence),
		):
			result = valuation.get_approved_valuation("SC-1")
			self.assertEqual(result["net_variance_value"], 10)
			self.assertNotIn("ledger_fingerprint", result)
			evidence.ledger_fingerprint = "other"
			with self.assertRaises(frappe.ValidationError):
				valuation.get_approved_valuation("SC-1")
