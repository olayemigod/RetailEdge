from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from retailedge import sales_forecasting, sales_reporting
from retailedge.sales_forecasting import _aggregate_monthly_sales, _completed_month_window


class TestSalesForecasting(unittest.TestCase):
	def test_partial_current_month_is_excluded_from_history(self):
		from_date, to_date, forecast_start = _completed_month_window("2026-08-24", 3)
		self.assertEqual(from_date, "2026-05-01")
		self.assertEqual(to_date, "2026-07-31")
		self.assertEqual(forecast_start, "2026-08-01")

	def test_month_end_as_of_date_includes_that_completed_month(self):
		from_date, to_date, forecast_start = _completed_month_window("2026-08-31", 3)
		self.assertEqual(from_date, "2026-06-01")
		self.assertEqual(to_date, "2026-08-31")
		self.assertEqual(forecast_start, "2026-09-01")

	def test_empty_completed_month_is_explicit_zero_actual(self):
		rows = _aggregate_monthly_sales(
			[
				frappe._dict(
					name="SINV-1",
					posting_date="2026-05-15",
					base_net_total=1000,
					is_return=0,
				),
				frappe._dict(
					name="SINV-2",
					posting_date="2026-07-10",
					base_net_total=500,
					is_return=0,
				),
			],
			from_date="2026-05-01",
			to_date="2026-07-31",
		)
		self.assertEqual(len(rows), 3)
		self.assertEqual(rows[1]["period_start"], "2026-06-01")
		self.assertEqual(rows[1]["net_sales"], 0)
		self.assertEqual(rows[1]["invoice_count"], 0)

	def test_returns_reduce_net_sales_without_inflating_sales_invoice_count(self):
		rows = _aggregate_monthly_sales(
			[
				frappe._dict(
					name="SINV-3",
					posting_date="2026-07-01",
					base_net_total=1000,
					is_return=0,
				),
				frappe._dict(
					name="SINV-RET-3",
					posting_date="2026-07-20",
					base_net_total=-250,
					is_return=1,
				),
			],
			from_date="2026-07-01",
			to_date="2026-07-31",
		)[0]
		self.assertEqual(rows["gross_sales"], 1000)
		self.assertEqual(rows["returns_value"], 250)
		self.assertEqual(rows["net_sales"], 750)
		self.assertEqual(rows["invoice_count"], 1)
		self.assertEqual(rows["return_count"], 1)

	def test_item_scoped_forecast_uses_matching_line_values_not_whole_invoice(self):
		headers = [
			frappe._dict(
				name="SINV-4",
				posting_date="2026-07-05",
				base_net_total=5000,
				is_return=0,
			),
			frappe._dict(
				name="SINV-5",
				posting_date="2026-07-10",
				base_net_total=3000,
				is_return=0,
			),
		]
		items = [frappe._dict(parent="SINV-4", base_net_amount=1200)]
		row = _aggregate_monthly_sales(
			headers,
			from_date="2026-07-01",
			to_date="2026-07-31",
			items=items,
			item_scoped=True,
		)[0]
		self.assertEqual(row["gross_sales"], 1200)
		self.assertEqual(row["net_sales"], 1200)
		self.assertEqual(row["invoice_count"], 1)

	def test_item_scoped_return_uses_matching_return_line_value(self):
		headers = [
			frappe._dict(
				name="SINV-RET-6",
				posting_date="2026-07-15",
				base_net_total=-1000,
				is_return=1,
			)
		]
		items = [frappe._dict(parent="SINV-RET-6", base_net_amount=-200)]
		row = _aggregate_monthly_sales(
			headers,
			from_date="2026-07-01",
			to_date="2026-07-31",
			items=items,
			item_scoped=True,
		)[0]
		self.assertEqual(row["returns_value"], 200)
		self.assertEqual(row["net_sales"], -200)
		self.assertEqual(row["return_count"], 1)


	def test_complete_forecast_and_export_across_legacy_scan_ceilings(self):
		headers = [
			frappe._dict(
				name=f"INV-{index:06d}", posting_date="2026-07-15",
				base_net_total=-60 if index == 2100 else 60, is_return=int(index == 2100),
			)
			for index in range(2101)
		]
		names = {row.name for row in headers}
		items = [
			frappe._dict(
				name=f"{header.name}-{idx}", parent=header.name, idx=idx,
				item_code="A", base_net_amount=-10 if header.is_return else 10,
				qty=2 if idx == 0 else 1, stock_qty=24 if idx == 0 else 1,
			)
			for header in headers
			for idx in range(5)
		]
		items.append(frappe._dict(name="FOREIGN", parent="FOREIGN", item_code="A", base_net_amount=99999))
		items.append(frappe._dict(name="OTHER", parent=headers[0].name, item_code="B", base_net_amount=99999))

		def read(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice Item")
			query = kwargs["filters"]
			parents = set(query["parent"][1])
			self.assertTrue(parents.issubset(names))
			self.assertLessEqual(len(parents), sales_reporting.SALES_CHILD_BATCH_SIZE)
			self.assertEqual(query["parenttype"], "Sales Invoice")
			self.assertEqual(query["item_code"], "A")
			self.assertEqual(kwargs["order_by"], "name asc")
			self.assertLessEqual(kwargs["limit_page_length"], sales_reporting.SALES_CHILD_BATCH_SIZE)
			cursor = query.get("name", ["", ""])[1]
			return [
				row for row in items if row.parent in parents and row.item_code == "A" and row.name > cursor
			][:kwargs["limit_page_length"]]

		filters = {
			"company": "Test", "as_of_date": "2026-08-15",
			"history_months": 2, "forecast_months": 1, "item_code": "A",
		}
		with (
			patch.object(sales_forecasting, "nowdate", return_value="2026-08-15"),
			patch.object(sales_forecasting, "_assert_report_access"),
			patch.object(sales_forecasting, "_company_currency", return_value="NGN"),
			patch.object(sales_forecasting, "_get_permitted_invoice_headers", return_value=headers) as get_headers,
			patch.object(sales_reporting.frappe, "get_all", side_effect=read),
		):
			page = sales_forecasting.get_sales_forecast(filters)
			export = sales_forecasting.get_sales_forecast_export(filters)
			self.assertTrue(all(call.args[0].invoice_kind == "All" for call in get_headers.call_args_list))
		self.assertEqual(page, export)
		self.assertEqual(page["scan"], {
			"invoices": 2101, "item_rows": 10505, "matching_invoices": 2101,
			"item_scoped": True, "complete": True,
		})
		self.assertEqual(page["scope"]["history_from_date"], "2026-06-01")
		self.assertEqual(page["scope"]["history_to_date"], "2026-07-31")
		zero, actual, forecast = page["rows"]
		self.assertEqual(zero["net_sales"], 0)
		self.assertEqual(actual["gross_sales"], 105000)
		self.assertEqual(actual["returns_value"], 50)
		self.assertEqual(actual["net_sales"], 104950)
		self.assertEqual(actual["invoice_count"], 2100)
		self.assertEqual(actual["return_count"], 1)
		self.assertEqual(forecast["period_start"], "2026-08-01")
		self.assertEqual(forecast["forecast"], actual["net_sales"])

	def test_forecast_options_use_selected_completed_months(self):
		filters = {
			"company": "Test", "branch": "Lagos", "as_of_date": "2026-08-15",
			"history_months": 2, "forecast_months": 1,
			"from_date": "1900-01-01", "to_date": "1900-12-31",
		}
		with (
			patch.object(sales_forecasting, "nowdate", return_value="2026-08-31"),
			patch.object(sales_forecasting, "search_sales_reporting_options", return_value=[]) as search,
		):
			for kind in ("customer", "salesperson"):
				sales_forecasting.search_sales_forecast_options(kind, "A", filters)
				search.assert_called_once_with(
					kind=kind, txt="A", company="Test", branch="Lagos", item_group="",
					from_date="2026-06-01", to_date="2026-07-31",
				)
				search.reset_mock()
				sales_forecasting.search_sales_forecast_options(kind, "A", {**filters, "as_of_date": "2026-08-31"})
				search.assert_called_once_with(
					kind=kind, txt="A", company="Test", branch="Lagos", item_group="",
					from_date="2026-07-01", to_date="2026-08-31",
				)
				search.reset_mock()

	def test_export_and_option_search_follow_distinct_report_selections(self):
		ui = (Path(__file__).resolve().parents[1] / "public/js/sales_forecast/SalesForecast.vue").read_text()
		self.assertIn("value: this.appliedFilters[key]", ui)
		self.assertIn("filters: { ...this.appliedFilters }", ui)
		self.assertIn("as_of_date: this.scope.as_of_date || filters.as_of_date", ui)
		self.assertIn("request !== this.requestSequence", ui)
		self.assertIn('v-if="rows.length && !loading && !metadataLoading"', ui)
		self.assertIn("retailedge.sales_forecasting.search_sales_forecast_options", ui)
		self.assertNotIn("from_date: this.scope.history_from_date", ui)
		self.assertNotIn("Explainable deterministic baseline", ui)


if __name__ == "__main__":
	unittest.main()
