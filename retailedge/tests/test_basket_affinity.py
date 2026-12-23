from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from retailedge import basket_affinity, sales_reporting
from retailedge.basket_affinity import (
	MAX_ITEMS_PER_BASKET,
	MAX_UNIQUE_PAIRS,
	build_basket_affinity_rows,
)


class TestBasketAffinity(FrappeTestCase):
	def test_duplicate_item_lines_count_once_per_basket(self):
		rows, stats = build_basket_affinity_rows(
			[
				frappe._dict(parent="SINV-1", item_code="A", item_group="Group A", qty=1),
				frappe._dict(parent="SINV-1", item_code="A", item_group="Group A", qty=2),
				frappe._dict(parent="SINV-1", item_code="B", item_group="Group B", qty=1),
			]
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["pair_invoice_count"], 1)
		self.assertEqual(rows[0]["item_a_invoice_count"], 1)
		self.assertEqual(rows[0]["item_b_invoice_count"], 1)
		self.assertEqual(stats["eligible_baskets"], 1)

	def test_support_share_and_directional_confidence_are_invoice_based(self):
		rows, stats = build_basket_affinity_rows(
			[
				frappe._dict(parent="SINV-1", item_code="A", item_group="G1", qty=1),
				frappe._dict(parent="SINV-1", item_code="B", item_group="G2", qty=1),
				frappe._dict(parent="SINV-2", item_code="A", item_group="G1", qty=1),
				frappe._dict(parent="SINV-2", item_code="B", item_group="G2", qty=1),
				frappe._dict(parent="SINV-3", item_code="A", item_group="G1", qty=1),
				frappe._dict(parent="SINV-3", item_code="C", item_group="G3", qty=1),
			]
		)
		pair = next(row for row in rows if {row["item_a"], row["item_b"]} == {"A", "B"})
		self.assertEqual(pair["pair_invoice_count"], 2)
		self.assertAlmostEqual(pair["basket_share_percent"], 200 / 3)
		self.assertAlmostEqual(pair["confidence_a_to_b_percent"], 200 / 3)
		self.assertEqual(pair["confidence_b_to_a_percent"], 100)
		self.assertEqual(stats["eligible_baskets"], 3)

	def test_non_positive_quantity_rows_do_not_create_purchase_pairs(self):
		rows, stats = build_basket_affinity_rows(
			[
				frappe._dict(parent="SINV-1", item_code="A", item_group="G1", qty=1),
				frappe._dict(parent="SINV-1", item_code="RETURN-LINE", item_group="G2", qty=-1),
			]
		)
		self.assertEqual(rows, [])
		self.assertEqual(stats["eligible_baskets"], 0)
		self.assertEqual(stats["unique_items"], 1)

	def test_item_anchor_filters_pairs_without_removing_companions(self):
		items = [
			frappe._dict(parent="SINV-1", item_code="A", item_group="G1", qty=1),
			frappe._dict(parent="SINV-1", item_code="B", item_group="G2", qty=1),
			frappe._dict(parent="SINV-2", item_code="B", item_group="G2", qty=1),
			frappe._dict(parent="SINV-2", item_code="C", item_group="G3", qty=1),
		]
		rows, _stats = build_basket_affinity_rows(items, anchor_item="A")
		self.assertEqual(len(rows), 1)
		self.assertEqual({rows[0]["item_a"], rows[0]["item_b"]}, {"A", "B"})

	def test_item_group_anchor_keeps_cross_group_companion(self):
		rows, _stats = build_basket_affinity_rows(
			[
				frappe._dict(parent="SINV-1", item_code="A", item_group="Batteries", qty=1),
				frappe._dict(parent="SINV-1", item_code="B", item_group="Inverters", qty=1),
			],
			anchor_item_group="Batteries",
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual({rows[0]["item_a_group"], rows[0]["item_b_group"]}, {"Batteries", "Inverters"})

	def test_single_item_invoice_counts_for_confidence_denominator_not_pair_support(self):
		rows, stats = build_basket_affinity_rows(
			[
				frappe._dict(parent="SINV-1", item_code="A", item_group="G1", qty=1),
				frappe._dict(parent="SINV-1", item_code="B", item_group="G2", qty=1),
				frappe._dict(parent="SINV-2", item_code="A", item_group="G1", qty=1),
			]
		)
		self.assertEqual(stats["eligible_baskets"], 1)
		self.assertEqual(rows[0]["pair_invoice_count"], 1)
		self.assertEqual(rows[0]["confidence_a_to_b_percent"], 50)
		self.assertEqual(rows[0]["confidence_b_to_a_percent"], 100)

	def test_per_basket_product_cap_fails_closed(self):
		items = [
			frappe._dict(parent="SINV-LARGE", item_code=f"ITEM-{index:03d}", item_group="G", qty=1)
			for index in range(MAX_ITEMS_PER_BASKET + 1)
		]
		with self.assertRaises(frappe.ValidationError):
			build_basket_affinity_rows(items)

	@patch("retailedge.basket_affinity.MAX_UNIQUE_PAIRS", 1)
	def test_global_unique_pair_cap_fails_closed(self):
		items = [
			frappe._dict(parent="SINV-1", item_code="A", item_group="G", qty=1),
			frappe._dict(parent="SINV-1", item_code="B", item_group="G", qty=1),
			frappe._dict(parent="SINV-1", item_code="C", item_group="G", qty=1),
		]
		with self.assertRaises(frappe.ValidationError):
			build_basket_affinity_rows(items)

	def test_pair_cap_constant_is_explicit(self):
		self.assertEqual(MAX_UNIQUE_PAIRS, 5000)


	def test_anchor_limits_pairs_not_confidence_or_share_denominators(self):
		items = [
			frappe._dict(parent="MATCH", item_code="A", item_group="Anchor", qty=1),
			frappe._dict(parent="MATCH", item_code="B", item_group="Companion", qty=1),
			frappe._dict(parent="SINGLE", item_code="A", item_group="Anchor", qty=1),
			frappe._dict(parent="OTHER", item_code="C", item_group="Other", qty=1),
			frappe._dict(parent="OTHER", item_code="D", item_group="Other", qty=1),
			frappe._dict(parent="OTHER", item_code="E", item_group="Other", qty=1),
		]
		full, stats = build_basket_affinity_rows(items)
		expected = [row for row in full if "A" in {row["item_a"], row["item_b"]}]
		with patch.object(basket_affinity, "MAX_UNIQUE_PAIRS", 1):
			for scope in (
				{"anchor_item": "A"}, {"anchor_item_group": "Anchor"},
				{"anchor_item": "B", "anchor_item_group": "Anchor"},
			):
				rows, narrowed = build_basket_affinity_rows(items, **scope)
				self.assertEqual(rows, expected)
				self.assertEqual(narrowed["generated_unique_pairs"], 1)
				self.assertEqual(narrowed["eligible_baskets"], stats["eligible_baskets"])
				self.assertEqual(narrowed["unique_items"], stats["unique_items"])
			with self.assertRaises(frappe.ValidationError):
				build_basket_affinity_rows(items, anchor_item_group="Other")
		self.assertEqual(expected[0]["basket_share_percent"], 50)
		self.assertEqual(expected[0]["confidence_a_to_b_percent"], 50)

	def test_complete_large_baskets_page_and_export_use_shared_authorized_reader(self):
		headers = [
			frappe._dict(name=f"INV-{index:06d}", posting_date="2026-08-01")
			for index in range(2101)
		]
		names = {row.name for row in headers}
		items = [
			frappe._dict(
				name=f"{header.name}-{idx}", parent=header.name, idx=idx,
				item_code=code, item_group="Group", qty=1, stock_qty=12 if idx == 0 else 1,
			)
			for header in headers
			for idx, code in enumerate(("A", "A", "A", "A", "B"))
		]
		items.append(frappe._dict(name="FOREIGN", parent="FOREIGN", item_code="C", qty=1))

		def read(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice Item")
			query = kwargs["filters"]
			parents = set(query["parent"][1])
			self.assertTrue(parents.issubset(names))
			self.assertLessEqual(len(parents), 500)
			self.assertEqual(query["parenttype"], "Sales Invoice")
			self.assertNotIn("item_code", query)
			self.assertNotIn("item_group", query)
			cursor = query.get("name", ["", ""])[1]
			return [
				row for row in items if row.parent in parents and row.name > cursor
			][:kwargs["limit_page_length"]]

		filters = {
			"company": "Test", "from_date": "2026-08-01", "to_date": "2026-08-31",
			"item_code": "A", "minimum_pair_count": 2101,
		}
		with (
			patch.object(basket_affinity, "_assert_report_access"),
			patch.object(basket_affinity, "_get_permitted_invoice_headers", return_value=headers) as get_headers,
			patch.object(sales_reporting.frappe, "get_all", side_effect=read),
		):
			page = basket_affinity.get_basket_affinity(filters, page=1, page_size=1)
			export = basket_affinity.get_basket_affinity_export(filters)
			self.assertTrue(all(call.args[0].invoice_kind == "Sales" for call in get_headers.call_args_list))
		self.assertEqual(page["rows"], export["rows"])
		self.assertEqual(page["summary"], export["summary"])
		self.assertEqual(page["scan"], export["scan"])
		self.assertEqual(page["scan"]["invoices"], 2101)
		self.assertEqual(page["scan"]["item_rows"], 10505)
		self.assertTrue(page["scan"]["complete"])
		self.assertNotIn("invoice_limit", page["scan"])
		self.assertNotIn("item_limit", page["scan"])
		self.assertEqual(page["pagination"]["total_rows"], 1)
		pair = page["rows"][0]
		self.assertEqual((pair["item_a"], pair["item_b"]), ("A", "B"))
		self.assertEqual(pair["pair_invoice_count"], 2101)
		self.assertEqual(pair["item_a_invoice_count"], 2101)
		self.assertEqual(pair["basket_share_percent"], 100)
		self.assertEqual(pair["confidence_a_to_b_percent"], 100)

	def test_export_uses_last_applied_report_selection(self):
		from pathlib import Path

		app = Path(__file__).resolve().parents[1]
		ui = (app / "public/js/basket_affinity/BasketAffinity.vue").read_text(encoding="utf-8")
		self.assertIn("this.appliedFilters = filters", ui)
		self.assertIn("value: this.appliedFilters[key]", ui)
		self.assertIn("filters: { ...this.appliedFilters }", ui)
		self.assertIn("this.fetchData(this.appliedFilters)", ui)
		self.assertIn("request !== this.requestSequence", ui)
		self.assertNotIn("using bounded, explainable", ui)


if __name__ == "__main__":
	unittest.main()
