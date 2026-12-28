from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe

from retailedge import stock_count_batch_evidence as evidence
from retailedge import stock_count_batch_guard as guard


class TestBatchDraftEvidence(unittest.TestCase):
	def setUp(self):
		self.scope = dict(company="Company A", branch="Branch A", warehouse="Warehouse A",
			as_at_date="2026-12-25", item_codes=["A"])
		self.snapshot = {
			**{k: self.scope[k] for k in ("company", "branch", "warehouse", "as_at_date")},
			"cutoff": "2026-12-25T23:59:59.999999",
			"items": [{"item_code": "A", "item_name": "Product A", "stock_uom": "Nos", "system_qty": 7,
				"batches": [{"batch_no": "B1", "system_qty": 5}, {"batch_no": "B2", "system_qty": 2},
					{"batch_no": "B3", "system_qty": 0}]}],
		}

	def _prepare(self, rows=None, previous=None, fingerprint="stable", user="counter@example.com",
		confirmed=None, whole=1, second_fingerprint=None):
		with (
			patch.object(evidence, "read_batch_count_baseline", side_effect=[
				self.snapshot, self.snapshot if confirmed is None else confirmed,
			]) as native,
			patch.object(evidence, "read_batch_ledger_guard", side_effect=[
				{"fingerprint": fingerprint, "later_movements": False},
				{"fingerprint": second_fingerprint or fingerprint, "later_movements": False},
			]),
			patch.object(evidence.frappe, "get_precision", return_value=6),
			patch.object(evidence.frappe.db, "get_value", return_value=whole),
			patch.dict(evidence.frappe.local.session, {"user": user}),
			patch.object(evidence, "now_datetime", return_value=datetime(2026, 12, 26, 12)),
		):
			result = evidence.prepare_batch_draft_evidence(**self.scope, rows=rows, previous=previous)
			self.assertEqual(native.call_args_list[1].kwargs["frozen_cutoff"], self.snapshot["cutoff"])
			if previous is not None:
				self.assertEqual(native.call_args_list[0].kwargs["frozen_cutoff"], previous["cutoff"])
			return result

	def _rows(self, quantities=(4, 3, 0)):
		return [{"item_code": "A", "batch_no": batch, "counted": 1, "physical_qty": qty,
			"system_qty": 999, "variance_qty": 999, "counted_by": "spoofed", "valuation_rate": 999}
			for batch, qty in zip(("B1", "B2", "B3"), quantities)]

	def test_initial_uncounted_then_counted_zero_and_equal_net_cannot_be_balanced(self):
		initial = self._prepare()
		self.assertFalse(initial["complete"])
		self.assertEqual(initial["batches_counted"], 0)
		self.assertEqual([r["system_qty"] for r in initial["items"]], [5, 2, 0])
		result = self._prepare(self._rows(), previous=initial)
		self.assertTrue(result["complete"])
		self.assertEqual(result["batches_counted"], 3)
		self.assertEqual(result["batches_with_differences"], 2)
		self.assertEqual([r["variance_qty"] for r in result["items"]], [-1, 1, 0])
		self.assertEqual(result["quantity_differences"], [{"stock_uom": "Nos", "shortage_qty": 1, "excess_qty": 1}])
		self.assertTrue(all(r["counted_by"] == "counter@example.com" for r in result["items"]))
		self.assertTrue(all("valuation_rate" not in r for r in result["items"]))

	def test_exact_saved_identity_and_counter_attribution(self):
		first = self._prepare(self._rows())
		second = self._prepare(self._rows((4, 2, 0)), previous=first, user="other@example.com")
		self.assertEqual([r["counted_by"] for r in second["items"]],
			["counter@example.com", "other@example.com", "counter@example.com"])
		with self.assertRaises(frappe.ValidationError):
			self._prepare(self._rows(), previous=first, fingerprint="changed")
		with self.assertRaises(frappe.ValidationError):
			self._prepare(self._rows(), previous=first, second_fingerprint="changed")
		with self.assertRaises(frappe.ValidationError):
			self._prepare(self._rows(), previous=dict(first, branch="Other"))
		with self.assertRaises(frappe.ValidationError):
			self._prepare(self._rows(), previous=dict(first, selected_items=["Other"]))

	def test_missing_duplicate_unknown_and_wrong_item_fail_closed(self):
		entries = self._rows()
		for rows in (entries[:-1], entries + entries[:1], [dict(entries[0], batch_no="Other"), *entries[1:]],
			[dict(entries[0], item_code="Other"), *entries[1:]]):
			with self.subTest(rows=rows), self.assertRaises(frappe.ValidationError):
				self._prepare(rows)
		first = self._prepare(entries)
		with self.assertRaises(frappe.ValidationError):
			self._prepare([dict(entries[0], counted=0, physical_qty=0), *entries[1:]], previous=first)
		self.snapshot["items"][0]["batches"] = []
		with self.assertRaises(frappe.ValidationError):
			self._prepare()

	def test_invalid_quantities_unconfirmed_nonzero_and_unsupported_precision_fail(self):
		for value in (-1, None, "NaN", "Infinity", True, 1.5, 1.0000001):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				self._prepare(self._rows((value, 2, 0)))
		rows = self._rows()
		rows[0]["counted"] = 0
		with self.assertRaises(frappe.ValidationError):
			self._prepare(rows)
		rows[0]["physical_qty"] = 0
		result = self._prepare(rows)
		self.assertFalse(result["complete"])
		self.assertEqual(result["items"][0]["variance_qty"], 0)
		self.assertIsNone(result["items"][0]["counted_by"])


class TestBatchMovementGuard(unittest.TestCase):
	def setUp(self):
		self.snapshot = {"company": "C", "branch": "B", "warehouse": "W", "cutoff": "2026-12-25T23:59:59",
			"items": [{"item_code": "A", "stock_uom": "Nos", "system_qty": 7,
				"batches": [{"batch_no": "B1", "system_qty": 5}, {"batch_no": "B2", "system_qty": 2}]}]}
		self.rows = {
			"Stock Ledger Entry": [{"name": "SLE", "item_code": "A", "warehouse": "W", "company": "C",
				"serial_and_batch_bundle": "Bundle", "is_cancelled": 0}],
			"Serial and Batch Bundle": [{"name": "Bundle", "total_qty": 7, "docstatus": 1}],
			"Serial and Batch Entry": [{"name": "E1", "parent": "Bundle", "batch_no": "B1", "qty": 5},
				{"name": "E2", "parent": "Bundle", "batch_no": "B2", "qty": 2}],
			"Batch": [{"name": "B1", "item": "A", "disabled": 0}, {"name": "B2", "item": "A", "disabled": 0}],
		}

	def _read(self, later=False):
		with (
			patch.object(guard, "read_ledger_guard", return_value={"fingerprint": "ordinary", "later_movements": later}),
			patch.object(guard, "get_encryption_key", return_value="unit-key"),
			patch.object(guard, "_rows", side_effect=lambda dt, filters, fields: self.rows[dt]) as reader,
		):
			result = guard.read_batch_ledger_guard(self.snapshot)
			self.assertEqual(reader.call_args_list[2].args[1],
				{"parent": ["in", ["Bundle"]], "parenttype": "Serial and Batch Bundle", "parentfield": "entries"})
			self.assertEqual(set(result), {"fingerprint", "later_movements"})
			self.assertEqual(result["later_movements"], later)
			return result["fingerprint"]

	def test_equal_net_bundle_movement_identity_change_changes_guard(self):
		first = self._read()
		self.assertEqual(first, self._read())
		self.rows["Serial and Batch Entry"][0]["qty"] = 4
		self.rows["Serial and Batch Entry"][1]["qty"] = 3
		self.assertNotEqual(first, self._read())
		changed = self._read()
		self.rows["Serial and Batch Entry"][0]["batch_no"] = "B2"
		self.assertNotEqual(changed, self._read())

	def test_bundle_and_master_change_invalidate_and_missing_active_bundle_is_denied(self):
		initial = self._read(True)
		self.rows["Batch"][0]["disabled"] = 1
		self.assertNotEqual(initial, self._read(True))
		master_changed = self._read()
		self.rows["Serial and Batch Bundle"][0]["is_cancelled"] = 1
		self.assertNotEqual(master_changed, self._read())
		self.rows["Serial and Batch Bundle"] = []
		with self.assertRaises(frappe.ValidationError):
			self._read()


	def test_locked_guard_matches_original_digest_and_reads_current_rows(self):
		original = self._read()
		with (
			patch.object(guard, "read_ledger_guard", return_value={"fingerprint": "ordinary", "later_movements": False}) as native,
			patch.object(guard, "get_encryption_key", return_value="unit-key"),
			patch.object(guard, "_locked_rows", side_effect=lambda dt, filters, fields: self.rows[dt]) as reader,
		):
			current = guard.read_batch_ledger_guard(self.snapshot, locked=True)
			self.assertEqual(current["fingerprint"], original)
			native.assert_called_once_with(self.snapshot, locked=True)
			self.assertEqual(reader.call_count, 4)

	def test_strict_native_bundle_identity_and_signed_quantity(self):
		scope = dict(company="C", item_code="A", warehouse="W", voucher_type="Stock Entry",
			voucher_no="STE-1", voucher_detail_no="ROW-1")
		sle = frappe._dict(**scope, actual_qty=-7)
		parent = frappe._dict(**scope, docstatus=1, has_batch_no=1, has_serial_no=0,
			is_cancelled=0, total_qty=-7)
		entry_scope = {key: value for key, value in scope.items() if key != "company"}
		entries = [frappe._dict(**entry_scope, parenttype="Serial and Batch Bundle",
			parentfield="entries", docstatus=1, is_cancelled=0, batch_no=batch, qty=qty)
			for batch, qty in (("B1", -5), ("B2", -2))]
		with patch.object(guard.frappe, "get_precision", return_value=6):
			guard._assert_bundle_movement(sle, [parent], entries)
			for field, value in (("warehouse", "Other"), ("voucher_no", "Other"), ("qty", 5),
				("qty", -4), ("docstatus", 0), ("serial_no", "SN-1")):
				bad = [frappe._dict(entries[0], **{field: value}), entries[1]]
				with self.subTest(field=field, value=value), self.assertRaises(frappe.ValidationError):
					guard._assert_bundle_movement(sle, [parent], bad)
			with self.assertRaises(frappe.ValidationError):
				guard._assert_bundle_movement(sle, [frappe._dict(parent, total_qty=-6)], entries)
