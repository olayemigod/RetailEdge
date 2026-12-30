from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe

from retailedge import stock_count_serial_guard as guard


class TestSerialTransactionGuard(unittest.TestCase):
	def setUp(self):
		self.when = datetime(2026, 12, 25, 8)
		scope = dict(item_code="A", warehouse="W", voucher_type="Stock Entry",
			voucher_no="V", voucher_detail_no="R", posting_datetime=self.when)
		self.sle = frappe._dict(**scope, company="C", name="L", actual_qty=2,
			serial_and_batch_bundle="P", has_serial_no=1, has_batch_no=0, is_cancelled=0)
		self.parent = frappe._dict(**scope, company="C", name="P", docstatus=1,
			is_cancelled=0, has_serial_no=1, has_batch_no=0, total_qty=2, type_of_transaction="Inward")
		self.entries = [
			frappe._dict(**scope, name=f"E{i}", parent="P", parenttype="Serial and Batch Bundle",
				parentfield="entries", docstatus=1, is_cancelled=0, qty=1, type_of_transaction="Inward",
				serial_no=f"S{i}") for i in (1, 2)
		]
		self.masters = {f"S{i}": frappe._dict(name=f"S{i}", item_code="A", company="C",
			warehouse="W", status="Active") for i in (1, 2)}
		self.snapshot = {"company": "C", "warehouse": "W", "branch": "BR",
			"cutoff": "2026-12-25T23:59:59", "items": [{"item_code": "A", "stock_uom": "Nos",
				"system_qty": 2, "has_batch_no": 0, "batches": [],
				"serials": [{"serial_no": f"S{i}", "batch_no": "", "system_qty": 1} for i in (1, 2)],
				"historical_identities": [{"serial_no": f"S{i}", "batch_no": ""} for i in (1, 2)]}]}

	def test_exact_serial_bundle_rejects_wrong_sign_scope_identity_and_timestamp(self):
		self.assertEqual(guard.assert_serial_bundle_movement(self.sle, [self.parent], self.entries), {"S1", "S2"})
		for field, value in (("serial_no", "S1"), ("qty", -1), ("batch_no", "B"), ("parent", "Wrong"),
			("docstatus", 0), ("voucher_detail_no", "Other"), ("type_of_transaction", "Outward"),
			("posting_datetime", datetime(2026, 12, 25, 9))):
			with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
				guard.assert_serial_bundle_movement(self.sle, [self.parent],
					[self.entries[0], frappe._dict(self.entries[1], **{field: value})])
		for field, value in (("has_batch_no", 1), ("total_qty", 1), ("name", "Other")):
			with self.subTest(parent=field), self.assertRaises(frappe.ValidationError):
				guard.assert_serial_bundle_movement(self.sle, [frappe._dict(self.parent, **{field: value})], self.entries)

	def _lock_scope(self, *, orphan=False):
		def native_range(doctype, keys, values, fields):
			if doctype == "Serial and Batch Bundle":
				return [self.parent]
			if doctype == "Serial No":
				return [self.masters[values[0]]]
			if keys == ("parent",):
				return self.entries
			if keys == ("warehouse", "serial_no"):
				entries = [r for r in self.entries if r.serial_no == values[1]]
				if orphan:
					entries.append(frappe._dict(entries[0], name="Orphan", parent="Unlinked"))
				return entries
			raise AssertionError((doctype, keys))
		with (
			patch.object(guard, "lock_ledger_ranges") as ledger,
			patch.object(guard, "_locked_rows", return_value=[self.sle]),
			patch.object(guard, "_lock_range", side_effect=native_range) as native,
			patch.object(guard, "lock_tracked_reservations_and_closings") as shared,
		):
			guard.lock_serial_posting_scope(self.snapshot)
			ledger.assert_called_once_with(self.snapshot)
			shared.assert_called_once_with(self.snapshot)
			return [(call.args[0], call.args[1], call.args[2]) for call in native.call_args_list]

	def test_serial_valuation_ranges_and_all_master_locks_are_required(self):
		calls = self._lock_scope()
		for name in ("S1", "S2"):
			self.assertIn(("Serial No", ("name",), (name,)), calls)
			self.assertIn(("Serial and Batch Entry", ("warehouse", "serial_no"), ("W", name)), calls)
		with self.assertRaises(frappe.ValidationError):
			self._lock_scope(orphan=True)
		self.masters["S1"].warehouse = "Other"
		with self.assertRaises(frappe.ValidationError):
			self._lock_scope()
		self.masters["S1"].warehouse = "W"
		self.sle.serial_no = "S1\nS2"
		with self.assertRaises(frappe.ValidationError):
			self._lock_scope()
		self.snapshot["items"][0]["has_batch_no"] = 1
		with self.assertRaises(frappe.ValidationError):
			self._lock_scope()

	def test_mixed_scope_requires_exact_lot_and_serial_ranges(self):
		mapping = {"S1": "B1", "S2": "B2"}
		self.sle.has_batch_no = self.parent.has_batch_no = 1
		item = self.snapshot["items"][0]
		item["has_batch_no"] = 1
		item["batches"] = [{"batch_no": batch, "system_qty": 1} for batch in mapping.values()]
		for row in self.entries:
			row.batch_no = mapping[row.serial_no]
		for row in item["serials"] + item["historical_identities"]:
			row["batch_no"] = mapping[row["serial_no"]]
		for serial, master in self.masters.items():
			master.batch_no = mapping[serial]
		self.assertEqual(guard.assert_serial_bundle_movement(self.sle, [self.parent], self.entries,
			serial_batches=mapping), {"S1", "S2"})
		with self.assertRaises(frappe.ValidationError):
			guard.assert_serial_bundle_movement(self.sle, [self.parent], self.entries,
				serial_batches={"S1": "B2", "S2": "B1"})
		orphan = False
		def native_range(dt, keys, values, fields):
			if dt == "Serial No":
				return [self.masters[values[0]]]
			if dt == "Batch":
				return [frappe._dict(name=values[0], item="A", disabled=0)]
			if dt == "Serial and Batch Bundle":
				return [self.parent]
			if keys == ("parent",):
				return self.entries
			if keys == ("warehouse", "batch_no"):
				rows = [row for row in self.entries if row.batch_no == values[1]]
				return rows + ([frappe._dict(rows[0], name="ORPHAN")] if orphan else [])
			return [row for row in self.entries if row.serial_no == values[1]]
		with (
			patch.object(guard, "lock_ledger_ranges"),
			patch.object(guard, "_locked_rows", return_value=[self.sle]),
			patch.object(guard, "_lock_range", side_effect=native_range) as native,
			patch.object(guard, "lock_tracked_reservations_and_closings"),
		):
			guard.lock_serial_posting_scope(self.snapshot)
			calls = [(c.args[0], c.args[1], c.args[2]) for c in native.call_args_list]
			for batch in mapping.values():
				self.assertIn(("Batch", ("name",), (batch,)), calls)
				self.assertIn(("Serial and Batch Entry", ("warehouse", "batch_no"), ("W", batch)), calls)
			orphan = True
			with self.assertRaises(frappe.ValidationError):
				guard.lock_serial_posting_scope(self.snapshot)
			orphan = False
			self.masters["S1"].batch_no = "B2"
			with self.assertRaises(frappe.ValidationError):
				guard.lock_serial_posting_scope(self.snapshot)

	def test_multi_item_scope_preserves_every_present_serial(self):
		other = {"item_code": "B", "stock_uom": "Nos", "system_qty": 1,
			"has_batch_no": 0, "batches": [],
			"serials": [{"serial_no": "S3", "batch_no": "", "system_qty": 1}],
			"historical_identities": [{"serial_no": "S3", "batch_no": ""}]}
		self.snapshot["items"].append(other)
		sle = frappe._dict(self.sle, name="L2", item_code="B", serial_and_batch_bundle="P2", actual_qty=1)
		parent = frappe._dict(self.parent, name="P2", item_code="B", total_qty=1)
		entry = frappe._dict(self.entries[0], name="E3", item_code="B", parent="P2", serial_no="S3")
		self.masters["S3"] = frappe._dict(name="S3", item_code="B", company="C", warehouse="W", status="Active")
		def native_range(dt, keys, values, fields):
			if dt == "Serial No":
				return [self.masters[values[0]]]
			if dt == "Serial and Batch Bundle":
				return [self.parent if values[0] == "P" else parent]
			if keys == ("parent",):
				return self.entries if values[0] == "P" else [entry]
			return [r for r in self.entries + [entry] if r.serial_no == values[1]]
		with (
			patch.object(guard, "lock_ledger_ranges"),
			patch.object(guard, "_locked_rows", return_value=[self.sle, sle]),
			patch.object(guard, "_lock_range", side_effect=native_range),
			patch.object(guard, "lock_tracked_reservations_and_closings"),
		):
			guard.lock_serial_posting_scope(self.snapshot)
			self.masters["S1"].warehouse = "Other"
			with self.assertRaises(frappe.ValidationError):
				guard.lock_serial_posting_scope(self.snapshot)

	def test_locked_digest_preserves_frozen_format_and_detects_current_master_only_change(self):
		def ordinary(dt, filters, fields):
			return {"Stock Ledger Entry": [self.sle], "Serial and Batch Entry": self.entries,
				"Serial No": list(self.masters.values())}[dt]
		with (
			patch.object(guard, "read_batch_ledger_guard",
				return_value={"fingerprint": "native", "later_movements": False}) as batch,
			patch.object(guard, "get_encryption_key", return_value="test-key"),
			patch.object(guard, "_rows", side_effect=ordinary),
			patch.object(guard, "_locked_rows", side_effect=ordinary) as current,
		):
			old = guard.read_serial_ledger_guard(self.snapshot)
			self.assertEqual(guard.read_serial_ledger_guard(self.snapshot, locked=True), old)
			batch.assert_called_with(self.snapshot, locked=True)
			self.assertEqual([call.args[0] for call in current.call_args_list],
				["Stock Ledger Entry", "Serial and Batch Entry", "Serial No"])
			self.masters["S1"].status = "Inactive"
			self.assertNotEqual(guard.read_serial_ledger_guard(self.snapshot, locked=True), old)
