from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe

from retailedge import stock_count_serial_baseline as baseline
from retailedge import stock_count_serial_evidence as evidence
from retailedge import stock_count_serial_guard as guard


class TestSerialMovementManifest(unittest.TestCase):
	def setUp(self):
		self.cutoff = datetime(2026, 12, 25, 23, 59)
		scope = dict(company="C", item_code="A", warehouse="W", voucher_type="Stock Entry")
		self.ledger = [
			frappe._dict(**scope, name="L1", posting_datetime=datetime(2026, 12, 25, 8),
				creation=datetime(2026, 12, 25, 8), actual_qty=2, serial_no="S1\nS2",
				batch_no="B1", voucher_no="V1", voucher_detail_no="R1"),
			frappe._dict(**scope, name="L2", posting_datetime=datetime(2026, 12, 25, 9),
				creation=datetime(2026, 12, 25, 9), actual_qty=-1, serial_and_batch_bundle="P2",
				voucher_no="V2", voucher_detail_no="R2"),
		]
		self.parent = frappe._dict(**scope, name="P2", voucher_no="V2", voucher_detail_no="R2",
			docstatus=1, is_cancelled=0, total_qty=-1, has_serial_no=1, has_batch_no=1)
		self.child = frappe._dict(item_code="A", warehouse="W", voucher_type="Stock Entry",
			voucher_no="V2", voucher_detail_no="R2", name="E2", parent="P2",
			parenttype="Serial and Batch Bundle", parentfield="entries", docstatus=1,
			is_cancelled=0, serial_no="S1", batch_no="B1", qty=-1)

	def _read(self):
		with (
			patch.object(baseline, "_rows", side_effect=lambda dt, filters, fields: {
				"Stock Ledger Entry": self.ledger, "Serial and Batch Bundle": [self.parent],
				"Serial and Batch Entry": [self.child],
			}[dt]),
			patch.object(baseline, "_require_read"),
		):
			return baseline._manifest("C", "W", "A", self.cutoff, mixed=True)

	def test_legacy_and_bundle_preserve_historical_serial_batch_pairs(self):
		active, history = self._read()
		self.assertEqual(active, {"S2": "B1"})
		self.assertEqual(history, {("S1", "B1"), ("S2", "B1")})

	def test_bad_signed_quantity_duplicate_serial_and_mismatched_bundle_fail_closed(self):
		for field, value in (("qty", 1), ("qty", -2), ("batch_no", "B2"),
			("serial_no", "S3"), ("parentfield", "Other"), ("voucher_no", "Other")):
			with self.subTest(field=field, value=value):
				original = self.child.get(field)
				self.child[field] = value
				try:
					with self.assertRaises(frappe.ValidationError):
						self._read()
				finally:
					self.child[field] = original
		self.ledger[0].serial_no = "S1\nS1"
		with self.assertRaises(frappe.ValidationError):
			self._read()

	def test_native_identity_and_lot_parity_are_independent_of_total_qty(self):
		active = {"S2": "B1"}
		history = {("S1", "B2"), ("S2", "B1")}
		with (
			patch.object(baseline, "get_serial_nos_based_on_posting_date", return_value=["S2"]) as serials,
			patch.object(baseline, "get_stock_balance", return_value=1),
			patch.object(baseline, "get_batch_qty", return_value=[
				{"warehouse": "W", "batch_no": "B1", "qty": 1},
				{"warehouse": "W", "batch_no": "B2", "qty": 0},
			]) as batches,
		):
			self.assertEqual(baseline._verify_native("C", "W", "A", self.cutoff, active, history, mixed=True),
				(1, {"B1": 1, "B2": 0}))
			self.assertEqual(serials.call_args.args[1], [])
			self.assertTrue(batches.call_args.kwargs["ignore_reserved_stock"])
			batches.return_value = [{"warehouse": "W", "batch_no": "B2", "qty": 1},
				{"warehouse": "W", "batch_no": "B1", "qty": 0}]
			with self.assertRaises(frappe.ValidationError):
				baseline._verify_native("C", "W", "A", self.cutoff, active, history, mixed=True)
			serials.return_value = ["S1"]
			with self.assertRaises(frappe.ValidationError):
				baseline._verify_native("C", "W", "A", self.cutoff, active, history, mixed=False)


class TestSerialPhysicalEvidence(unittest.TestCase):
	def setUp(self):
		self.scope = dict(company="C", branch="BR", warehouse="W", as_at_date="2026-12-25", item_codes=["A"])
		self.snapshot = {**{key: self.scope[key] for key in evidence._SCOPE},
			"cutoff": "2026-12-25T23:59:59.999999",
			"items": [{"item_code": "A", "item_name": "Tracked item", "stock_uom": "Nos",
				"has_batch_no": 1, "system_qty": 2,
				"serials": [{"serial_no": "S1", "batch_no": "B1", "system_qty": 1},
					{"serial_no": "S2", "batch_no": "B2", "system_qty": 1}],
				"historical_identities": [{"serial_no": "S1", "batch_no": "B1"},
					{"serial_no": "S2", "batch_no": "B2"}],
				"batches": [{"batch_no": "B1", "system_qty": 1}, {"batch_no": "B2", "system_qty": 1}],
			}]}

	def _prepare(self, rows=None, previous=None, fingerprint="stable", actor="counter@example.invalid"):
		with (
			patch.object(evidence, "read_serial_count_baseline", return_value=self.snapshot) as native,
			patch.object(evidence, "read_serial_ledger_guard", return_value={
				"fingerprint": fingerprint, "later_movements": False}),
			patch.object(frappe.db, "get_value", return_value=1),
			patch.dict(frappe.local.session, {"user": actor}),
		):
			result = evidence.prepare_serial_draft_evidence(**self.scope, rows=rows, previous=previous)
			self.assertEqual(native.call_args.kwargs["frozen_cutoff"], self.snapshot["cutoff"])
			return result

	def test_explicit_missing_serial_and_counter_provenance(self):
		initial = self._prepare()
		self.assertFalse(initial["complete"])
		rows = [{**row, "counted": 1, "physical_qty": i, "counted_by": "spoofed", "system_qty": 999}
			for i, row in enumerate(initial["items"])]
		saved = self._prepare(rows, previous=initial)
		self.assertTrue(saved["complete"])
		self.assertEqual(saved["serials_counted"], 2)
		self.assertEqual(saved["serials_with_differences"], 1)
		self.assertEqual(saved["quantity_differences"], [{"stock_uom": "Nos", "shortage_qty": 1, "excess_qty": 0}])
		self.assertEqual([row["system_qty"] for row in saved["items"]], [1, 1])
		self.assertTrue(all(row["counted_by"] == "counter@example.invalid" for row in saved["items"]))
		unchanged = self._prepare(rows, previous=saved, actor="other@example.invalid")
		self.assertEqual(saved["items"], unchanged["items"])
		for bad in (rows[:-1], rows + rows[:1], [dict(rows[0], batch_no="Wrong"), rows[1]],
			[dict(rows[0], serial_no="Unknown"), rows[1]], [dict(rows[0], physical_qty=2), rows[1]],
			[dict(rows[0], physical_qty=0.5), rows[1]], [dict(rows[0], counted=0), rows[1]]):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				self._prepare(bad, previous=saved)
		with self.assertRaises(frappe.ValidationError):
			self._prepare(rows, previous=saved, fingerprint="different")

	def test_serial_master_state_changes_guard_without_rewriting_historical_identity(self):
		master = frappe._dict(name="S1", item_code="A", company="C", warehouse="W", batch_no="B1", status="Active")
		with (
			patch.object(guard, "read_batch_ledger_guard", return_value={"fingerprint": "native", "later_movements": True}),
			patch.object(guard, "get_encryption_key", return_value="test-key"),
			patch.object(guard, "_rows", side_effect=lambda dt, filters, fields: [master] if dt == "Serial No" else []),
		):
			first = guard.read_serial_ledger_guard(self.snapshot)
			master.warehouse = "Other"
			second = guard.read_serial_ledger_guard(self.snapshot)
			self.assertNotEqual(first["fingerprint"], second["fingerprint"])
			self.assertTrue(second["later_movements"])
			self.assertEqual(set(second), {"fingerprint", "later_movements"})


	def test_serial_scope_restrictions_fail_before_native_read(self):
		with (
			patch.object(baseline, "can_access", return_value=True),
			patch.object(baseline, "get_user_permissions", return_value={"Serial No": [{"doc": "S1"}]}),
			patch.object(baseline, "_require_read") as native,
		):
			with self.assertRaises(frappe.PermissionError):
				baseline._check_scope_permissions("counter@example.invalid", mixed=True)
			native.assert_not_called()
