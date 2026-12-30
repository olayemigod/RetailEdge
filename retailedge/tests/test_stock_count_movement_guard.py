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
			patch("retailedge.stock_count_movement_guard.get_encryption_key", return_value="test-key"),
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


class TestStockCountFrozenDraft(unittest.TestCase):
	def _doc(self, *, previous=None, codes=("A",), counted=1):
		doc = frappe._dict(
			company="Company A", branch="Branch A", warehouse="Warehouse A",
			as_at_date="2026-12-25", baseline_cutoff="2026-12-25 23:59:59.999999",
			ledger_fingerprint="saved-fingerprint", quantity_only=1,
			items=[frappe._dict(item_code=code, counted=counted, physical_qty=5 if counted else 0)
				for code in codes],
		)
		doc.get_doc_before_save = lambda: previous
		return doc

	def _validate(self, doc, *, fingerprint="saved-fingerprint"):
		from retailedge.retailedge.doctype.retailedge_stock_count import retailedge_stock_count as controller

		snapshot = {"cutoff": "2026-12-25T23:59:59.999999"}
		with (
			patch.object(controller, "can_access", return_value=True),
			patch.object(controller.frappe, "has_permission", return_value=True),
			patch.object(controller, "read_count_baseline", return_value=snapshot) as read,
			patch.object(controller, "read_ledger_guard", return_value={
				"fingerprint": fingerprint, "later_movements": False,
			}),
			patch.object(controller, "apply_draft_evidence"),
		):
			controller.RetailEdgeStockCount.validate(doc)
			return read.call_args_list

	def test_saved_count_reuses_server_owned_cutoff(self):
		previous = self._doc()
		doc = self._doc(previous=previous)
		doc.baseline_cutoff = "2026-12-25 01:00:00"
		doc.ledger_fingerprint = "client-spoof"
		calls = self._validate(doc)
		self.assertEqual(calls[0].kwargs["frozen_cutoff"], previous.baseline_cutoff)
		self.assertEqual(calls[1].kwargs["frozen_cutoff"], "2026-12-25T23:59:59.999999")
		self.assertEqual(doc.ledger_fingerprint, "saved-fingerprint")

	def test_stale_or_missing_guard_blocks_and_requires_recount(self):
		previous = self._doc()
		with self.assertRaises(frappe.ValidationError):
			self._validate(self._doc(previous=previous), fingerprint="changed")
		previous.ledger_fingerprint = ""
		with self.assertRaises(frappe.ValidationError):
			self._validate(self._doc(previous=previous))
		reset = self._doc(previous=previous, counted=0)
		with self.assertRaises(frappe.ValidationError):
			self._validate(reset)

	def test_uncounted_sheet_note_save_retains_baseline(self):
		previous = self._doc(counted=0)
		calls = self._validate(self._doc(previous=previous, counted=0))
		self.assertEqual(calls[0].kwargs["frozen_cutoff"], previous.baseline_cutoff)

	def test_first_physical_count_cannot_silently_rebase_saved_sheet(self):
		previous = self._doc(counted=0)
		with self.assertRaises(frappe.ValidationError):
			self._validate(self._doc(previous=previous), fingerprint="changed")

	def test_counted_item_selection_cannot_change_without_reset(self):
		previous = self._doc()
		with self.assertRaises(frappe.ValidationError):
			self._validate(self._doc(previous=previous, codes=("B",)))
