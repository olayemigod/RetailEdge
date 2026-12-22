from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge.customer_sales_intelligence import (
	SEGMENT_NEW,
	SEGMENT_RETURNING,
	_aggregate_customer_rows,
	classify_customer_segment,
)


class TestCustomerSalesIntelligence(unittest.TestCase):
	def test_customer_segment_uses_first_submitted_purchase_not_customer_creation(self):
		self.assertEqual(classify_customer_segment("2026-08-01", "2026-08-01"), SEGMENT_NEW)
		self.assertEqual(classify_customer_segment("2026-08-15", "2026-08-01"), SEGMENT_NEW)
		self.assertEqual(classify_customer_segment("2026-07-31", "2026-08-01"), SEGMENT_RETURNING)
		self.assertEqual(classify_customer_segment(None, "2026-08-01"), SEGMENT_RETURNING)

	def test_returns_reduce_net_sales_but_do_not_inflate_purchase_count(self):
		headers = [
			frappe._dict(
				name="SINV-1",
				customer="CUST-1",
				customer_name="Customer One",
				posting_date="2026-08-02",
				base_net_total=1000,
				is_return=0,
			),
			frappe._dict(
				name="SINV-RET-1",
				customer="CUST-1",
				customer_name="Customer One",
				posting_date="2026-08-05",
				base_net_total=-200,
				is_return=1,
			),
		]
		rows = _aggregate_customer_rows(
			headers,
			first_purchase_dates={"CUST-1": "2026-08-02"},
			receivables={},
			profitability={},
			from_date="2026-08-01",
			to_date="2026-08-31",
			show_profitability=False,
		)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row["sales_invoice_count"], 1)
		self.assertEqual(row["return_invoice_count"], 1)
		self.assertEqual(row["gross_sales"], 1000)
		self.assertEqual(row["returns_value"], 200)
		self.assertEqual(row["net_sales"], 800)
		self.assertEqual(row["average_purchase_value"], 1000)
		self.assertEqual(row["segment"], SEGMENT_NEW)

	def test_receivable_exposure_is_separate_from_selected_period_sales(self):
		headers = [
			frappe._dict(
				name="SINV-2",
				customer="CUST-2",
				customer_name="Customer Two",
				posting_date="2026-08-20",
				base_net_total=500,
				is_return=0,
			)
		]
		rows = _aggregate_customer_rows(
			headers,
			first_purchase_dates={"CUST-2": "2026-01-10"},
			receivables={
				"CUST-2": {
					"current_outstanding": 750,
					"overdue_outstanding": 250,
					"open_invoice_count": 2,
					"max_overdue_days": 45,
				}
			},
			profitability={},
			from_date="2026-08-01",
			to_date="2026-08-31",
			show_profitability=False,
		)
		row = rows[0]
		self.assertEqual(row["segment"], SEGMENT_RETURNING)
		self.assertEqual(row["current_outstanding"], 750)
		self.assertEqual(row["overdue_outstanding"], 250)
		self.assertEqual(row["open_invoice_count"], 2)
		self.assertEqual(row["max_overdue_days"], 45)

	def test_profitability_fields_are_optional_and_use_supplied_r8_metrics(self):
		headers = [
			frappe._dict(
				name="SINV-3",
				customer="CUST-3",
				customer_name="Customer Three",
				posting_date="2026-08-10",
				base_net_total=1000,
				is_return=0,
			)
		]
		with_profit = _aggregate_customer_rows(
			headers,
			first_purchase_dates={"CUST-3": "2026-08-10"},
			receivables={},
			profitability={"CUST-3": {"cost_of_sales": 700, "gross_profit": 300}},
			from_date="2026-08-01",
			to_date="2026-08-31",
			show_profitability=True,
		)[0]
		self.assertEqual(with_profit["cost_of_sales"], 700)
		self.assertEqual(with_profit["gross_profit"], 300)
		self.assertEqual(with_profit["gross_margin_percent"], 30)

		without_profit = _aggregate_customer_rows(
			headers,
			first_purchase_dates={"CUST-3": "2026-08-10"},
			receivables={},
			profitability={},
			from_date="2026-08-01",
			to_date="2026-08-31",
			show_profitability=False,
		)[0]
		self.assertNotIn("cost_of_sales", without_profit)
		self.assertNotIn("gross_profit", without_profit)
		self.assertNotIn("gross_margin_percent", without_profit)

	def test_last_purchase_and_recency_ignore_return_date(self):
		headers = [
			frappe._dict(
				name="SINV-4",
				customer="CUST-4",
				customer_name="Customer Four",
				posting_date="2026-08-05",
				base_net_total=100,
				is_return=0,
			),
			frappe._dict(
				name="SINV-RET-4",
				customer="CUST-4",
				customer_name="Customer Four",
				posting_date="2026-08-20",
				base_net_total=-20,
				is_return=1,
			),
		]
		row = _aggregate_customer_rows(
			headers,
			first_purchase_dates={"CUST-4": "2026-06-01"},
			receivables={},
			profitability={},
			from_date="2026-08-01",
			to_date="2026-08-31",
			show_profitability=False,
		)[0]
		self.assertEqual(row["last_purchase_date"], "2026-08-05")
		self.assertEqual(row["days_since_last_purchase"], 26)


	def test_complete_customer_and_profitability_population_above_old_ceilings(self):
		from retailedge import customer_sales_intelligence as customer
		from retailedge import profitability_intelligence as profit

		count = 2101
		codes = [f"CUST-{i:06d}" for i in range(count)]
		names = [f"INV-{i:06d}" for i in range(count)]
		headers = [
			frappe._dict(
				name=name, customer=code, customer_name=code, posting_date="2026-08-10",
				base_net_total=100, is_return=0, branch="Abuja",
			)
			for name, code in zip(names, codes)
		]
		items = [
			frappe._dict(
				name=f"ITEM-{i:06d}", parent=name, idx=j + 1, item_code="Product",
				item_name="Product", item_group="Products", stock_qty=1, base_net_amount=20, incoming_rate=6,
			)
			for i, (name, j) in enumerate((name, j) for name in names for j in range(5))
		]
		# One authorized invoice has an additional full child page.
		items.extend(
			frappe._dict(
				name=f"ZZ-{j:06d}", parent=names[0], idx=j + 6, item_code="Product",
				item_name="Product", item_group="Products", stock_qty=0, base_net_amount=0, incoming_rate=0,
			)
			for j in range(501)
		)
		seen_customers = []
		def read_history(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice")
			filters = kwargs["filters"]
			self.assertEqual(filters["company"], "Merchant")
			self.assertEqual(filters["retailedge_branch"], "Abuja")
			self.assertEqual(filters["docstatus"], 1)
			self.assertEqual(filters["is_return"], 0)
			self.assertEqual(filters["posting_date"], ["<=", "2026-08-31"])
			self.assertEqual(kwargs["fields"], ["customer", {"MIN": "posting_date", "as": "first_purchase_date"}])
			self.assertEqual(kwargs["group_by"], "customer")
			batch = filters["customer"][1]
			self.assertLessEqual(len(batch), 500)
			self.assertEqual(kwargs["limit"], len(batch))
			seen_customers.extend(batch)
			return [
				frappe._dict(customer=code, first_purchase_date="2026-07-01" if code == codes[-1] else "2026-08-10")
				for code in batch
			]

		def read_items(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice Item")
			filters = kwargs["filters"]
			self.assertEqual(filters["parenttype"], "Sales Invoice")
			parents = set(filters["parent"][1])
			self.assertTrue(parents.issubset(names))
			self.assertLessEqual(len(parents), 500)
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = filters.get("name", ["", ""])[1]
			return [row for row in items if row.parent in parents and row.name > cursor][:kwargs["limit_page_length"]]

		filters = {
			"company": "Merchant", "branch": "Abuja", "from_date": "2026-08-01", "to_date": "2026-08-31",
		}
		with (
			patch.object(customer, "_get_permitted_invoice_headers", return_value=headers),
			patch.object(customer, "_validate_filters"),
			patch.object(customer, "_assert_report_access"),
			patch.object(customer, "_invoice_branch_scope", return_value=("retailedge_branch", "Abuja")),
			patch.object(customer, "_get_receivable_exposure", return_value={}),
			patch.object(customer, "_company_currency", return_value="NGN"),
			patch.object(customer, "should_hide_cost_price", return_value=False),
			patch.object(customer.frappe, "get_list", side_effect=read_history),
			patch.object(customer.frappe, "get_all", side_effect=read_items),
		):
			report = customer.get_customer_sales_intelligence(filters, page=85, page_size=25)
			export = customer.get_customer_sales_intelligence_export(filters)
			costed = profit._get_costed_items(names)
		self.assertEqual(seen_customers, codes + codes)
		self.assertEqual(report["pagination"]["total_rows"], count)
		self.assertEqual(report["rows"], export["rows"][2100:])
		self.assertEqual(report["summary"], export["summary"])
		self.assertEqual(len(export["rows"]), count)
		self.assertEqual(len(costed), 11006)
		self.assertEqual(sum(row["net_sales"] for row in export["rows"]), count * 100)
		self.assertEqual(sum(row["cost_of_sales"] for row in export["rows"]), count * 30)
		self.assertEqual(sum(row["gross_profit"] for row in export["rows"]), count * 70)
		self.assertEqual(export["rows"][-1]["segment"], SEGMENT_RETURNING)
		self.assertEqual(export["rows"][-1]["first_purchase_date"], "2026-07-01")

	def test_cost_restricted_report_does_not_load_profitability_items(self):
		from retailedge import customer_sales_intelligence as customer

		filters = frappe._dict(company="Merchant", from_date="2026-08-01", to_date="2026-08-31")
		with (
			patch.object(customer, "_validate_filters"),
			patch.object(customer, "_assert_report_access"),
			patch.object(customer, "_get_permitted_invoice_headers", return_value=[
				frappe._dict(name="INV-1", customer="CUST-1", base_net_total=100, posting_date="2026-08-10"),
			]),
			patch.object(customer, "_get_first_purchase_dates", return_value={"CUST-1": "2026-08-10"}),
			patch.object(customer, "_get_receivable_exposure", return_value={}),
			patch.object(customer, "_company_currency", return_value="NGN"),
			patch.object(customer, "should_hide_cost_price", return_value=True),
			patch.object(customer, "_get_costed_items") as read_costs,
		):
			result = customer._build_customer_sales_dataset(filters)
		read_costs.assert_not_called()
		self.assertNotIn("gross_profit", result["rows"][0])
		self.assertNotIn("cost_of_sales", result["rows"][0])


if __name__ == "__main__":
	unittest.main()
