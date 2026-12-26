from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge.stock_count_evidence import apply_draft_evidence


class TestStockCountEvidence(unittest.TestCase):
	def setUp(self):
		self.snapshot = {
			"as_at_date": "2026-12-25",
			"cutoff": "2026-12-25T23:59:59.999999",
			"show_costs": True,
			"items": [
				{"item_code": "A", "item_name": "Product A", "stock_uom": "Nos", "system_qty": 5, "valuation_rate": 10},
				{"item_code": "B", "item_name": "Product B", "stock_uom": "Kg", "system_qty": 3, "valuation_rate": 20},
			],
		}

	def _doc(self, rows):
		return frappe._dict(company="Company A", branch="Branch A", warehouse="Warehouse A",
			as_at_date="2026-12-25", items=[frappe._dict(row) for row in rows])

	def _apply(self, doc):
		with (
			patch("retailedge.stock_count_evidence.read_count_baseline", return_value=self.snapshot),
			patch("retailedge.stock_count_evidence.frappe.db.get_value", return_value=0),
		):
			apply_draft_evidence(doc)

	def test_explicit_zero_differs_from_uncounted_and_overwrites_spoofed_fields(self):
		doc = self._doc([
			{"item_code": "A", "counted": 1, "physical_qty": 0, "system_qty": 100, "variance_qty": 999},
			{"item_code": "B", "counted": 0, "physical_qty": 0, "variance_qty": 999},
		])
		self._apply(doc)
		self.assertEqual(doc.get("items")[0].system_qty, 5)
		self.assertEqual(doc.get("items")[0].variance_qty, -5)
		self.assertEqual(doc.get("items")[1].variance_qty, 0)
		self.assertEqual(doc.items_counted, 1)
		self.assertEqual(doc.variance_items, 1)
		self.assertEqual(doc.shortage_value, 50)
		self.assertEqual(doc.excess_value, 0)
		self.assertEqual(doc.net_variance_value, -50)
		self.assertEqual(doc.count_status, "Counting")

	def test_complete_balanced_and_mixed_uom_counts(self):
		doc = self._doc([{"item_code": "A", "counted": 1, "physical_qty": 5},
			{"item_code": "B", "counted": 1, "physical_qty": 3}])
		self._apply(doc)
		self.assertEqual(doc.count_status, "Ready for Review")
		self.assertEqual(doc.variance_items, 0)
		self.assertEqual(doc.net_variance_value, 0)
		doc.get("items")[0].physical_qty = 4
		doc.get("items")[1].physical_qty = 5
		self._apply(doc)
		self.assertEqual(doc.shortage_value, 10)
		self.assertEqual(doc.excess_value, 40)
		self.assertEqual(doc.net_variance_value, 30)
		self.assertNotIn("total_variance_qty", doc)

	def test_cost_hidden_or_unavailable_clears_derived_costs(self):
		self.snapshot["show_costs"] = False
		doc = self._doc([{"item_code": "A", "counted": 1, "physical_qty": 0, "valuation_rate": 999},
			{"item_code": "B", "counted": 1, "physical_qty": 3}])
		self._apply(doc)
		self.assertFalse(doc.cost_available)
		self.assertIsNone(doc.net_variance_value)
		self.assertIsNone(doc.get("items")[0].valuation_rate)

	def test_invalid_quantity_and_unconfirmed_nonzero_rejected(self):
		for qty, counted in [(-1, 1), ("bad", 1), (float("nan"), 1), (float("inf"), 1), (2, 0), (None, 1)]:
			with self.subTest(qty=qty, counted=counted), self.assertRaises(frappe.ValidationError):
				self._apply(self._doc([{"item_code": "A", "counted": counted, "physical_qty": qty},
					{"item_code": "B", "counted": 0, "physical_qty": 0}]))

	def test_whole_number_stock_unit_rejects_fraction(self):
		doc = self._doc([{"item_code": "A", "counted": 1, "physical_qty": 1.5},
			{"item_code": "B", "counted": 0, "physical_qty": 0}])
		with (
			patch("retailedge.stock_count_evidence.read_count_baseline", return_value=self.snapshot),
			patch("retailedge.stock_count_evidence.frappe.db.get_value", return_value=1),
			self.assertRaises(frappe.ValidationError),
		):
			apply_draft_evidence(doc)
