from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge import customer_360, sales_reporting
from retailedge.customer_360 import (
	_period_summary,
	_relationship_summary,
	aggregate_top_items,
)


class TestCustomer360(unittest.TestCase):
	def test_relationship_summary_uses_historical_latest_purchase_but_period_cadence(self):
		headers = [
			frappe._dict({"name": "SI-001", "posting_date": "2026-08-01", "is_return": 0}),
			frappe._dict({"name": "SIR-001", "posting_date": "2026-08-05", "is_return": 1}),
			frappe._dict({"name": "SI-002", "posting_date": "2026-08-11", "is_return": 0}),
		]
		result = _relationship_summary(
			first_purchase_date="2026-07-15",
			latest_purchase_date="2026-08-18",
			headers=headers,
			to_date="2026-08-21",
		)
		self.assertEqual(result["first_purchase_date"], "2026-07-15")
		self.assertEqual(result["last_purchase_date"], "2026-08-18")
		self.assertEqual(result["period_purchase_count"], 2)
		self.assertEqual(result["average_days_between_purchases"], 10)
		self.assertEqual(result["days_since_last_purchase"], 3)

	def test_relationship_summary_keeps_historical_latest_purchase_when_period_is_empty(self):
		result = _relationship_summary(
			first_purchase_date="2026-01-03",
			latest_purchase_date="2026-07-29",
			headers=[],
			to_date="2026-08-10",
		)
		self.assertEqual(result["last_purchase_date"], "2026-07-29")
		self.assertEqual(result["days_since_last_purchase"], 12)
		self.assertEqual(result["period_purchase_count"], 0)
		self.assertIsNone(result["average_days_between_purchases"])

	def test_relationship_summary_has_no_fake_cadence_for_one_purchase(self):
		result = _relationship_summary(
			first_purchase_date="2026-08-03",
			latest_purchase_date="2026-08-03",
			headers=[frappe._dict({"name": "SI-001", "posting_date": "2026-08-03", "is_return": 0})],
			to_date="2026-08-10",
		)
		self.assertIsNone(result["average_days_between_purchases"])
		self.assertEqual(result["period_purchase_count"], 1)

	def test_top_items_net_returns_against_sales(self):
		headers = [
			frappe._dict({"name": "SI-001", "is_return": 0}),
			frappe._dict({"name": "SIR-001", "is_return": 1}),
		]
		items = [
			frappe._dict({"parent": "SI-001", "item_code": "ITEM-A", "item_name": "Item A", "item_group": "Products", "qty": 5, "stock_qty": 5, "stock_uom": "Nos", "base_net_amount": 500}),
			frappe._dict({"parent": "SIR-001", "item_code": "ITEM-A", "item_name": "Item A", "item_group": "Products", "qty": -2, "stock_qty": -2, "stock_uom": "Nos", "base_net_amount": -200}),
			frappe._dict({"parent": "SI-001", "item_code": "ITEM-B", "item_name": "Item B", "item_group": "Products", "qty": 1, "stock_qty": 1, "stock_uom": "Nos", "base_net_amount": 150}),
		]
		rows = aggregate_top_items(headers, items)
		by_item = {row["item_code"]: row for row in rows}
		self.assertEqual(by_item["ITEM-A"]["net_qty"], 3)
		self.assertEqual(by_item["ITEM-A"]["net_sales"], 300)
		self.assertEqual(by_item["ITEM-A"]["invoice_count"], 2)
		self.assertEqual(rows[0]["item_code"], "ITEM-A")

	def test_period_summary_does_not_invent_receivables_or_profitability_when_missing(self):
		result = _period_summary(None)
		self.assertEqual(result["net_sales"], 0)
		self.assertNotIn("current_outstanding", result)
		self.assertNotIn("overdue_outstanding", result)
		self.assertNotIn("gross_profit", result)
		self.assertNotIn("cost_of_sales", result)


	def test_complete_top_item_ranking_uses_stock_units_and_all_authorized_lines(self):
		headers = [
			frappe._dict(name=f"INV-{i:06d}", is_return=int(i == 2100))
			for i in range(2101)
		]
		names = {row.name for row in headers}
		items = [
			frappe._dict(
				name=f"LINE-{i:06d}", parent=header.name, idx=1, item_code="A",
				item_name="Carton Item", stock_uom="Nos", qty=1, stock_qty=12,
				base_net_amount=100 if not header.is_return else -100,
			)
			for i, header in enumerate(headers)
		]
		items.extend(
			frappe._dict(
				name=f"ZZ-{i:06d}", parent=headers[0].name, idx=i + 2,
				item_code="B", item_name="Units", stock_uom="Nos", qty=2,
				stock_qty=2, base_net_amount=30,
			)
			for i in range(8001)
		)
		items.append(frappe._dict(name="FOREIGN", parent="FOREIGN", item_code="A", stock_qty=999999))
		def read(doctype, **kwargs):
			assert doctype == "Sales Invoice Item"
			query = kwargs["filters"]
			parents = set(query["parent"][1])
			assert parents.issubset(names) and len(parents) <= 500
			assert "stock_qty" in kwargs["fields"]
			assert query["parenttype"] == "Sales Invoice"
			cursor = query.get("name", ["", ""])[1]
			return [row for row in items if row.parent in parents and row.name > cursor][:kwargs["limit_page_length"]]
		with patch.object(sales_reporting.frappe, "get_all", side_effect=read):
			rows = customer_360._get_invoice_items(list(names), frappe._dict())
		self.assertEqual(len(rows), 10102)
		ranked = aggregate_top_items(headers, [*rows, items[-1]])
		self.assertEqual([row["item_code"] for row in ranked], ["B", "A"])
		self.assertEqual(ranked[0]["net_qty"], 16002)
		self.assertEqual(ranked[0]["net_sales"], 240030)
		self.assertEqual(ranked[1]["net_qty"], 2099 * 12)
		self.assertEqual(ranked[1]["stock_uom"], "Nos")
		self.assertEqual(ranked[1]["net_sales"], 209900)
		self.assertEqual(ranked[1]["invoice_count"], 2101)

	def test_customer_360_discloses_display_coverage_without_scan_ceiling(self):
		from pathlib import Path

		app = Path(__file__).resolve().parents[1]
		source = (app / "customer_360.py").read_text(encoding="utf-8")
		ui = (app / "public/js/customer_360/Customer360.vue").read_text(encoding="utf-8")
		self.assertNotIn("MAX_ITEM_SCAN_ROWS", source)
		self.assertIn('"complete": True', source)
		self.assertIn("display_coverage", source)
		self.assertIn("Net Stock Qty", ui)
		self.assertIn("data.display_coverage.top_items.total", ui)
		self.assertIn("data.display_coverage.recent_invoices.total", ui)


if __name__ == "__main__":
	unittest.main()
