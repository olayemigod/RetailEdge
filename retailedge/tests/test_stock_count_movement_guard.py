from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe

from retailedge.stock_count_movement_guard import assert_unchanged, read_ledger_guard


class TestStockCountMovementGuard(unittest.TestCase):
	def setUp(self):
		self.snapshot = {
			"company": "Company A",
			"warehouse": "Warehouse A",
			"cutoff": "2026-12-25T23:59:59.999999",
			"items": [{"item_code": "A"}],
		}
		self.rows = [
			frappe._dict(
				name="SLE-1", item_code="A", posting_datetime=datetime(2026, 12, 25, 12),
				actual_qty=5, qty_after_transaction=5, valuation_rate=10, stock_value=50,
				is_cancelled=0, modified="2026-12-25 12:00:00",
			),
		]

	def _read(self, rows=None, pending=False):
		with (
			patch("retailedge.stock_count_movement_guard.iter_named_rows", return_value=iter(
				self.rows if rows is None else rows
			)) as reader,
			patch("retailedge.stock_count_movement_guard.frappe.db.exists", return_value=pending),
		):
			result = read_ledger_guard(self.snapshot)
			self.assertEqual(reader.call_args.kwargs["filters"], {
				"company": "Company A", "warehouse": "Warehouse A", "item_code": ["in", ["A"]],
			})
			return result

	def test_same_ledger_is_stable(self):
		first = self._read()
		self.assertEqual(first, self._read())
		self.assertFalse(first["later_movements"])
		assert_unchanged(first["fingerprint"], self._read())

	def test_equal_net_movements_invalidate_count(self):
		first = self._read()
		rows = self.rows + [
			frappe._dict(name="SLE-2", item_code="A", posting_datetime=datetime(2026, 12, 26, 9),
				actual_qty=2, qty_after_transaction=7, valuation_rate=10, stock_value=70, is_cancelled=0),
			frappe._dict(name="SLE-3", item_code="A", posting_datetime=datetime(2026, 12, 26, 10),
				actual_qty=-2, qty_after_transaction=5, valuation_rate=10, stock_value=50, is_cancelled=0),
		]
		current = self._read(rows)
		self.assertTrue(current["later_movements"])
		with self.assertRaises(frappe.ValidationError):
			assert_unchanged(first["fingerprint"], current)

	def test_backdated_entry_cancellation_and_revaluation_invalidate(self):
		first = self._read()
		for change in ({"posting_datetime": datetime(2026, 12, 24, 9)},
			{"is_cancelled": 1}, {"valuation_rate": 11, "stock_value": 55}):
			with self.subTest(change=change), self.assertRaises(frappe.ValidationError):
				assert_unchanged(first["fingerprint"], self._read([frappe._dict(self.rows[0], **change)]))
		with self.assertRaises(frappe.ValidationError):
			assert_unchanged(first["fingerprint"], self._read([]))

	def test_missing_guard_and_pending_repost_fail_closed(self):
		with self.assertRaises(frappe.ValidationError):
			assert_unchanged("", self._read())
		with self.assertRaises(frappe.ValidationError):
			self._read(pending=True)
