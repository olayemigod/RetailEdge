from __future__ import annotations

import unittest
from datetime import date, datetime
from unittest.mock import patch

import frappe

from retailedge import stock_count_baseline as baseline


class TestStockCountBaseline(unittest.TestCase):
	def test_date_only_cutoff_for_completed_and_current_days(self):
		now = datetime(2026, 12, 26, 15, 23, 10, 123456)
		with patch.object(baseline, "now_datetime", return_value=now):
			self.assertEqual(
				baseline.resolve_count_cutoff("2026-12-25"),
				datetime(2026, 12, 25, 23, 59, 59, 999999),
			)
			self.assertEqual(baseline.resolve_count_cutoff(date(2026, 12, 26)), now)
			for invalid in ("2026-12-27", "2026-12-26 12:00:00", "20261226", now, "", None):
				with self.subTest(invalid=invalid), self.assertRaises(frappe.ValidationError):
					baseline.resolve_count_cutoff(invalid)

	def _read(self, *, hide_cost=False, ledger_fields=None, item_overrides=None, warehouse_overrides=None,
		denied=None, dimensions=None, item_codes=("A", "B")):
		item = dict(item_name="Product", stock_uom="Nos", is_stock_item=1,
			disabled=0, has_batch_no=0, has_serial_no=0)
		item.update(item_overrides or {})
		warehouse = dict(company="Company A", is_group=0, disabled=0)
		warehouse.update(warehouse_overrides or {})

		def get_value(doctype, name, fields, **kwargs):
			return warehouse if doctype == "Warehouse" else item

		def permitted(doctype, **kwargs):
			if doctype == "Item":
				return ["item_name", "stock_uom"]
			return ledger_fields if ledger_fields is not None else ["qty_after_transaction", "valuation_rate"]

		def stock_balance(item_code, warehouse, posting_date, posting_time, *, with_valuation_rate):
			qty = 0 if item_code == "A" else 7
			return (qty, 125) if with_valuation_rate else qty

		with (
			patch.object(baseline, "now_datetime", return_value=datetime(2026, 12, 26, 10, 20)),
			patch.object(baseline, "resolve_guided_company", return_value="Company A"),
			patch.object(baseline, "resolve_guided_branch", return_value="Branch A"),
			patch.object(baseline, "validate_guided_branch_warehouse") as scope,
			patch.object(baseline.frappe, "has_permission", side_effect=lambda dt, *a, **kw: dt != denied),
			patch.object(baseline.frappe.db, "get_value", side_effect=get_value),
			patch.object(baseline, "get_permitted_fields", side_effect=permitted),
			patch.object(baseline, "get_inventory_dimensions", return_value=dimensions or []),
			patch.object(baseline, "should_hide_cost_price", return_value=hide_cost),
			patch.object(baseline, "get_stock_balance", side_effect=stock_balance) as native,
		):
			try:
				result = baseline.read_count_baseline(
					company="Company A", branch="Branch A", warehouse="Warehouse A",
					as_at_date="2026-12-25", item_codes=item_codes,
				)
			except (frappe.ValidationError, frappe.PermissionError):
				native.assert_not_called()
				raise
			scope.assert_called_once()
			return result, native.call_args_list

	def test_native_balance_exact_date_identity_and_zero(self):
		result, calls = self._read()
		self.assertEqual([row["item_code"] for row in result["items"]], ["A", "B"])
		self.assertEqual([row["system_qty"] for row in result["items"]], [0, 7])
		self.assertEqual([row["valuation_rate"] for row in result["items"]], [125, 125])
		self.assertEqual(result["as_at_date"], "2026-12-25")
		self.assertEqual(result["cutoff"], "2026-12-25T23:59:59.999999")
		for call in calls:
			self.assertEqual(call.args[1:], ("Warehouse A", "2026-12-25", "23:59:59.999999"))
			self.assertTrue(call.kwargs["with_valuation_rate"])

	def test_cost_hidden_by_product_or_native_field_permission(self):
		for options in ({"hide_cost": True}, {"ledger_fields": ["qty_after_transaction"]}):
			with self.subTest(options=options):
				result, calls = self._read(**options)
				self.assertFalse(result["show_costs"])
				self.assertTrue(all("valuation_rate" not in row for row in result["items"]))
				self.assertTrue(all(not call.kwargs["with_valuation_rate"] for call in calls))

	def test_denied_native_permissions_before_balance_read(self):
		for doctype in ("Company", "Warehouse", "Item", "Stock Ledger Entry"):
			with self.subTest(doctype=doctype), self.assertRaises(frappe.PermissionError):
				self._read(denied=doctype)
		with self.assertRaises(frappe.PermissionError):
			self._read(ledger_fields=["valuation_rate"])

	def test_unsupported_or_invalid_scope_fails_without_partial_balance(self):
		for options in (
			{"warehouse_overrides": {"company": "Company B"}},
			{"warehouse_overrides": {"is_group": 1}},
			{"warehouse_overrides": {"disabled": 1}},
			{"item_overrides": {"has_serial_no": 1}},
			{"item_overrides": {"has_batch_no": 1}},
			{"item_overrides": {"disabled": 1}},
			{"item_overrides": {"is_stock_item": 0}},
			{"dimensions": [{"fieldname": "inventory_dimension"}]},
			{"item_codes": ("A", "A")},
			{"item_codes": ()},
		):
			with self.subTest(options=options), self.assertRaises(frappe.ValidationError):
				self._read(**options)

class TestBatchCountBaseline(unittest.TestCase):
	CUTOFF = datetime(2026, 12, 25, 23, 59, 59, 999999)

	def _read(self, *, native_rows=None, expected=None, total=7, master=None, denied=None):
		from retailedge import stock_count_batch_baseline as batches

		if native_rows is None:
			native_rows = [
				{"batch_no": "B", "warehouse": "Warehouse A", "qty": 7},
				{"batch_no": "A", "warehouse": "Warehouse A", "qty": 0},
			]
		if expected is None:
			expected = {"A", "B"}
		if master is None:
			master = {"item": "ITEM", "disabled": 0}
		with (
			patch.object(batches, "can_access", return_value=True),
			patch.dict(batches.frappe.local.session, {"user": "Administrator"}),
			patch.object(batches, "_prepare_scope", return_value=(
				"Company A", "Branch A", "Warehouse A", self.CUTOFF, ["ITEM"], {"qty_after_transaction"},
			)),
			patch.object(batches, "_read_items", return_value=[
				{"item_code": "ITEM", "item_name": "Product", "stock_uom": "Nos"},
			]) as items,
			patch.object(batches.frappe, "has_permission", side_effect=lambda dt, *a, **kw: kw.get("doc") != denied or denied is None),
			patch.object(batches, "get_permitted_fields", return_value=["item", "disabled"]),
			patch.object(batches.frappe, "get_precision", return_value=6),
			patch.object(batches, "_historical_identities", return_value=expected),
			patch.object(batches.frappe.db, "get_value", return_value=master),
			patch.object(batches, "get_batch_qty", return_value=native_rows) as native,
			patch.object(batches, "get_stock_balance", return_value=total) as balance,
		):
			result = batches.read_batch_count_baseline(
				company="Company A", branch="Branch A", warehouse="Warehouse A",
				as_at_date="2026-12-25", item_codes=["ITEM"],
			)
			items.assert_called_once_with(["ITEM"], batch_only=True)
			native.assert_called_once_with(
				item_code="ITEM", warehouse="Warehouse A", posting_datetime=self.CUTOFF,
				for_stock_levels=True, ignore_reserved_stock=True,
				do_not_check_future_batches=True, consider_negative_batches=True,
			)
			balance.assert_called_once_with("ITEM", "Warehouse A", "2026-12-25", "23:59:59.999999",
				with_valuation_rate=False)
			return result

	def test_complete_native_batch_evidence_keeps_zero_and_no_cost(self):
		result = self._read()
		self.assertEqual(result["items"], [{
			"item_code": "ITEM", "item_name": "Product", "stock_uom": "Nos", "system_qty": 7,
			"batches": [{"batch_no": "A", "system_qty": 0}, {"batch_no": "B", "system_qty": 7}],
		}])
		self.assertEqual(result["cutoff"], self.CUTOFF.isoformat())

	def test_incomplete_or_invalid_batch_data_fails_closed(self):
		zero = {"batch_no": "A", "warehouse": "Warehouse A", "qty": 0}
		seven = {"batch_no": "B", "warehouse": "Warehouse A", "qty": 7}
		for options in (
			{"native_rows": [seven]},  # omitted zero identity despite quantity parity
			{"native_rows": [zero, seven, seven]},
			{"native_rows": [zero, dict(seven, warehouse="Other")]},
			{"native_rows": [zero, dict(seven, batch_no="Other")]},
			{"native_rows": [dict(zero, qty=-1), dict(seven, qty=8)]},
			{"native_rows": [dict(zero, qty="NaN"), seven]},
			{"native_rows": [dict(zero, qty=None), seven]},
			{"total": 8},
			{"master": {"item": "OTHER", "disabled": 0}},
			{"master": {"item": "ITEM", "disabled": 1}},
		):
			with self.subTest(options=options), self.assertRaises(frappe.ValidationError):
				self._read(**options)
		with self.assertRaises(frappe.PermissionError):
			self._read(denied="A")

	def test_identity_manifest_refuses_missing_mixed_or_wrong_location_entries(self):
		from retailedge import stock_count_batch_baseline as batches

		legacy = frappe._dict(company="Company A", legacy_batch="A", has_bundle=0,
			legacy_serial=None, batch_no=None, serial_no=None, warehouse=None)
		bundled = frappe._dict(company="Company A", legacy_batch=None, has_bundle=1,
			legacy_serial=None, batch_no="B", serial_no=None, warehouse="Warehouse A")
		with patch.object(batches.frappe.db, "sql", return_value=[legacy, bundled]) as query:
			self.assertEqual(batches._historical_identities("Company A", "Warehouse A", "ITEM", self.CUTOFF), {"A", "B"})
			self.assertEqual(query.call_args.args[1], {
				"item_code": "ITEM", "warehouse": "Warehouse A", "cutoff": self.CUTOFF,
			})
		for changes in (
			{"batch_no": None}, {"legacy_batch": "A"}, {"serial_no": "SERIAL"},
			{"warehouse": "Other"}, {"company": "Other"},
		):
			invalid = frappe._dict(bundled)
			invalid.update(changes)
			with self.subTest(changes=changes), patch.object(batches.frappe.db, "sql", return_value=[invalid]):
				with self.assertRaises(frappe.ValidationError):
					batches._historical_identities("Company A", "Warehouse A", "ITEM", self.CUTOFF)

	def test_restricted_persona_cannot_read_batch_subset(self):
		from retailedge import stock_count_batch_baseline as batches

		with (
			patch.object(batches, "can_access", return_value=True),
			patch.dict(batches.frappe.local.session, {"user": "counter@example.invalid"}),
			patch.object(batches, "get_user_permissions", return_value={"Batch": [{"doc": "A"}]}),
			patch.object(batches, "_prepare_scope") as scope,
			patch.object(batches, "get_batch_qty") as native,
		):
			with self.assertRaises(frappe.PermissionError):
				batches.read_batch_count_baseline(company="Company A", branch="Branch A",
					warehouse="Warehouse A", as_at_date="2026-12-25", item_codes=["ITEM"])
			scope.assert_not_called()
			native.assert_not_called()
