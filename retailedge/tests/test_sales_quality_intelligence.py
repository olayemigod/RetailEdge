from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from retailedge.sales_quality_intelligence import _get_sales_quality_items, build_sales_quality_rows


class TestSalesQualityIntelligence(FrappeTestCase):
	def test_price_reduction_uses_recorded_reference_and_net_amount(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", posting_date="2026-08-24", customer="CUST-1", customer_name="Alpha", branch="Lagos")],
			invoice_details={"SINV-1": frappe._dict(base_discount_amount=10, additional_discount_percentage=5)},
			items=[frappe._dict(parent="SINV-1", item_code="A", qty=2, stock_qty=2, base_price_list_rate=100, base_rate_with_margin=0, discount_percentage=10, distributed_discount_amount=10, base_net_amount=180, incoming_rate=50)],
			team_map={"SINV-1": ["Ada"]},
			show_costs=True,
		)
		row = rows[0]
		self.assertEqual(row["reference_value"], 200)
		self.assertEqual(row["net_sales"], 180)
		self.assertEqual(row["price_reduction"], 20)
		self.assertEqual(row["effective_reduction_percent"], 10)
		self.assertEqual(row["additional_discount_amount"], 10)
		self.assertEqual(row["gross_profit"], 80)

	def test_line_scoped_rows_do_not_include_companion_product_values(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", customer="CUST-1")],
			invoice_details={"SINV-1": frappe._dict(base_discount_amount=50, additional_discount_percentage=5)},
			items=[frappe._dict(parent="SINV-1", item_code="ITEM-A", qty=1, stock_qty=1, base_price_list_rate=100, base_rate_with_margin=0, discount_percentage=20, distributed_discount_amount=0, base_net_amount=80, incoming_rate=60)],
			show_costs=True,
		)
		row = rows[0]
		self.assertEqual(row["reference_value"], 100)
		self.assertEqual(row["net_sales"], 80)
		self.assertEqual(row["price_reduction"], 20)
		self.assertEqual(row["gross_profit"], 20)
		self.assertEqual(row["additional_discount_amount"], 50)

	def test_rate_with_margin_is_preferred_as_discount_reference(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", customer="CUST-1")],
			invoice_details={},
			items=[frappe._dict(parent="SINV-1", qty=1, stock_qty=1, base_price_list_rate=100, base_rate_with_margin=120, discount_percentage=25, base_net_amount=90, incoming_rate=0)],
			show_costs=False,
		)
		self.assertEqual(rows[0]["reference_value"], 120)
		self.assertEqual(rows[0]["price_reduction"], 30)
		self.assertEqual(rows[0]["effective_reduction_percent"], 25)

	def test_missing_reference_is_visible_not_fabricated(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", customer="CUST-1")],
			invoice_details={},
			items=[frappe._dict(parent="SINV-1", qty=1, stock_qty=1, base_price_list_rate=0, base_rate_with_margin=0, discount_percentage=0, base_net_amount=100, incoming_rate=20)],
			show_costs=False,
		)
		row = rows[0]
		self.assertEqual(row["reference_value"], 0)
		self.assertEqual(row["price_reduction"], 0)
		self.assertEqual(row["missing_reference_lines"], 1)
		self.assertFalse(row["high_reduction"])

	def test_cost_restricted_rows_omit_profit_fields(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", customer="CUST-1")],
			invoice_details={},
			items=[frappe._dict(parent="SINV-1", qty=1, stock_qty=1, base_price_list_rate=100, base_rate_with_margin=0, base_net_amount=90, incoming_rate=80)],
			show_costs=False,
		)
		self.assertNotIn("cost_of_sales", rows[0])
		self.assertNotIn("gross_profit", rows[0])
		self.assertNotIn("gross_margin_percent", rows[0])
		self.assertNotIn("low_margin", rows[0])

	@patch("retailedge.sales_quality_intelligence.frappe.get_all", return_value=[])
	def test_cost_restricted_query_does_not_request_cost_fields(self, mock_get_all):
		_get_sales_quality_items(["SINV-1"], show_costs=False)
		fields = mock_get_all.call_args.kwargs["fields"]
		self.assertNotIn("incoming_rate", fields)
		self.assertNotIn("stock_qty", fields)

	@patch("retailedge.sales_quality_intelligence.frappe.get_all", return_value=[])
	def test_cost_authorized_query_requests_r8_cost_fields(self, mock_get_all):
		_get_sales_quality_items(["SINV-1"], show_costs=True)
		fields = mock_get_all.call_args.kwargs["fields"]
		self.assertIn("incoming_rate", fields)
		self.assertIn("stock_qty", fields)

	@patch("retailedge.sales_quality_intelligence.frappe.get_all", return_value=[])
	def test_item_group_and_warehouse_are_applied_to_quality_item_query(self, mock_get_all):
		_get_sales_quality_items(
			["SINV-1"],
			show_costs=False,
			filters=frappe._dict(item_code="ITEM-A", item_group="Batteries", warehouse="Lagos - RE"),
		)
		filters = mock_get_all.call_args.kwargs["filters"]
		self.assertEqual(filters["item_code"], "ITEM-A")
		self.assertEqual(filters["item_group"], "Batteries")
		self.assertEqual(filters["warehouse"], "Lagos - RE")

	def test_low_margin_flag_uses_r8_transactional_margin_contract(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", customer="CUST-1")],
			invoice_details={},
			items=[frappe._dict(parent="SINV-1", qty=1, stock_qty=1, base_price_list_rate=100, base_rate_with_margin=0, base_net_amount=90, incoming_rate=85)],
			show_costs=True,
			low_margin_percent=10,
		)
		self.assertEqual(rows[0]["gross_profit"], 5)
		self.assertTrue(rows[0]["low_margin"])

	def test_high_reduction_threshold_is_explicit(self):
		rows = build_sales_quality_rows(
			[frappe._dict(name="SINV-1", customer="CUST-1")],
			invoice_details={},
			items=[frappe._dict(parent="SINV-1", qty=1, stock_qty=1, base_price_list_rate=100, base_rate_with_margin=0, base_net_amount=80, incoming_rate=0)],
			show_costs=False,
			high_reduction_percent=15,
		)
		self.assertTrue(rows[0]["high_reduction"])


	def test_complete_scoped_sales_quality_above_old_item_ceiling(self):
		from retailedge import sales_quality_intelligence as quality

		names = [f"INV-{i:06d}" for i in range(2101)]
		return_name = "RETURN-000001"
		eligible = names + [return_name]
		headers = [
			frappe._dict(name=name, customer="Customer", branch="Abuja", is_return=0)
			for name in names
		] + [frappe._dict(name=return_name, customer="Customer", branch="Abuja", is_return=1)]
		items = [
			frappe._dict(
				name=f"ITEM-{i:06d}", parent=name, idx=j + 1, item_code="Selected",
				qty=1, stock_qty=1, base_price_list_rate=100, base_rate_with_margin=0,
				base_net_amount=80, incoming_rate=60, discount_percentage=20,
			)
			for i, (name, j) in enumerate((name, j) for name in names for j in range(5))
		]
		items.extend(
			frappe._dict(
				name=f"ZZ-{j:06d}", parent=names[-1], idx=j + 6, item_code="Selected",
				qty=1, stock_qty=1, base_price_list_rate=100, base_net_amount=80, incoming_rate=60,
			)
			for j in range(501)
		)
		items.append(frappe._dict(
			name="RETURN-ITEM", parent=return_name, idx=1, item_code="Selected",
			qty=-1, base_net_amount=-80,
		))
		items.append(frappe._dict(
			name="OTHER-ITEM", parent=names[-1], idx=999, item_code="Companion",
			qty=1, base_net_amount=999999,
		))
		items.append(frappe._dict(
			name="FOREIGN-ITEM", parent="FOREIGN", idx=1, item_code="Selected",
			qty=1, base_net_amount=999999,
		))
		items.sort(key=lambda row: row.name)

		def read_children(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice Item")
			query = kwargs["filters"]
			self.assertEqual(query["parenttype"], "Sales Invoice")
			self.assertEqual(query["item_code"], "Selected")
			self.assertEqual(query["item_group"], "Products")
			self.assertEqual(query["warehouse"], "Abuja - RE")
			parents = set(query["parent"][1])
			self.assertTrue(parents.issubset(eligible))
			self.assertLessEqual(len(parents), 500)
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = query.get("name", ["", ""])[1]
			return [
				row for row in items
				if row.parent in parents and row.item_code == "Selected" and row.name > cursor
			][:kwargs["limit_page_length"]]

		def read_discounts(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice")
			query = kwargs["filters"]
			self.assertEqual(query["docstatus"], 1)
			batch = query["name"][1]
			self.assertTrue(set(batch).issubset(names))
			self.assertLessEqual(len(batch), 500)
			self.assertEqual(kwargs["limit"], len(batch))
			return [
				frappe._dict(name=name, base_discount_amount=5, additional_discount_percentage=1)
				for name in batch
			]

		filters = {
			"company": "Merchant", "branch": "Abuja", "from_date": "2026-08-01",
			"to_date": "2026-08-31", "item_code": "Selected", "item_group": "Products",
			"warehouse": "Abuja - RE",
		}
		with (
			patch.object(quality, "_validate_filters"),
			patch.object(quality, "_assert_report_access"),
			patch.object(quality, "_get_permitted_invoice_headers", return_value=headers),
			patch.object(quality, "_salespeople_by_invoice", return_value={}),
			patch.object(quality, "should_hide_cost_price", return_value=False),
			patch("frappe.get_all", side_effect=read_children),
			patch("frappe.get_list", side_effect=read_discounts),
		):
			report = quality.get_sales_quality_intelligence(filters, page=1, page_size=25)
			export = quality.get_sales_quality_intelligence_export(filters)
		count = 2101 * 5 + 501
		self.assertEqual(report["pagination"]["total_rows"], 2101)
		self.assertEqual(report["rows"], export["rows"][:25])
		self.assertEqual(report["summary"], export["summary"])
		self.assertEqual(export["scan"]["item_rows"], count)
		self.assertEqual(sum(row["net_sales"] for row in export["rows"]), count * 80)
		self.assertEqual(sum(row["reference_value"] for row in export["rows"]), count * 100)
		self.assertEqual(sum(row["price_reduction"] for row in export["rows"]), count * 20)
		self.assertEqual(sum(row["cost_of_sales"] for row in export["rows"]), count * 60)
		self.assertEqual(sum(row["gross_profit"] for row in export["rows"]), count * 20)
		self.assertEqual(sum(row["additional_discount_amount"] for row in export["rows"]), 2101 * 5)
		summary = {row["label"]: row["value"] for row in export["summary"]}
		self.assertEqual(summary["Returns"], 1)
		self.assertEqual(summary["Return Value"], 80)


if __name__ == "__main__":
	unittest.main()
