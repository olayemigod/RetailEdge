"""Sorting parity for the five previously disabled intelligence report tables."""
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from retailedge import (
	basket_affinity,
	customer_opportunity_intelligence,
	customer_sales_intelligence,
	sales_forecasting,
	sales_quality_intelligence,
)
from retailedge.report_sorting import apply_materialized_report_sort

ROOT = Path(__file__).resolve().parents[1]


def _dataset(field):
	return {
		"title": "Test",
		"rows": [
			{"identity": "A", field: 10},
			{"identity": "B", field: 2},
			{"identity": "C", field: 10},
			{"identity": "D", field: None},
		],
		"columns": [{"fieldname": field, "fieldtype": "Float"}],
		"summary": [{"label": "Transactions", "value": 4}],
		"metadata": {},
		"scan": {},
		"scope": {},
		"company_currency": "NGN",
	}


def _paginated_dataset(field):
	dataset = _dataset(field)
	dataset["rows"] = [
		{**row, "identity": f'{row["identity"]}{index:02d}'}
		for index in range(13)
		for row in dataset["rows"]
	]
	dataset["summary"][0]["value"] = 52
	return dataset


class TestIntelligenceReportSorting(TestCase):
	def test_paginated_reports_sort_all_rows_and_export_in_same_order(self):
		for module, name, builder, field in (
			(basket_affinity, "get_basket_affinity", "_build_basket_affinity_dataset", "pair_invoice_count"),
			(customer_sales_intelligence, "get_customer_sales_intelligence", "_build_customer_sales_dataset", "net_sales"),
			(sales_quality_intelligence, "get_sales_quality_intelligence", "_build_sales_quality_dataset", "price_reduction"),
		):
			with (
				self.subTest(report=name),
				patch.object(module, builder, side_effect=lambda *args: _paginated_dataset(field)),
				patch.object(module, "_normalise_filters", return_value={"company": "Example"}),
			):
				filters = {"company": "Example"}
				page = getattr(module, name)
				export = getattr(module, name + "_export")
				for direction, groups in (("asc", ("B", "AC", "D")), ("desc", ("AC", "B", "D"))):
					expected = [f"{letter}{index:02d}" for group in groups for index in range(13) for letter in group]
					sort = {"field": field, "direction": direction}
					first = page(filters, page=1, page_size=25, sort=sort)
					second = page(filters, page=2, page_size=25, sort=sort)
					third = page(filters, page=3, page_size=25, sort=sort)
					all_rows = export(filters, sort=sort)
					self.assertEqual([row["identity"] for row in first["rows"] + second["rows"] + third["rows"]], expected)
					self.assertEqual(first["rows"] + second["rows"] + third["rows"], all_rows["rows"])
					self.assertEqual(first["summary"], all_rows["summary"])
					self.assertEqual(first["sort"], sort)
					self.assertEqual(second["sort"], sort)
					self.assertEqual(all_rows["sort"], sort)
					self.assertTrue(first["columns"][0]["sortable"])
					self.assertEqual(first["pagination"]["total_rows"], 52)
				default = page(filters, page=1, page_size=25)
				invalid = page(filters, page=1, page_size=25, sort={"field": "untrusted", "direction": "desc"})
				self.assertEqual(default, invalid)
				self.assertIsNone(default["sort"])

	def test_forecast_sort_is_applied_after_calculation_and_export(self):
		with (
			patch.object(sales_forecasting, "_normalise_filters", return_value={"company": "Example"}),
			patch.object(sales_forecasting, "_build_sales_forecast_dataset", side_effect=lambda *args: deepcopy(_dataset("forecast"))),
		):
			sort = {"field": "forecast", "direction": "asc"}
			page = sales_forecasting.get_sales_forecast({}, sort=sort)
			export = sales_forecasting.get_sales_forecast_export({}, sort=sort)
			self.assertEqual(page, export)
			self.assertEqual([row["identity"] for row in page["rows"]], ["B", "A", "C", "D"])

	def test_opportunity_export_calls_same_sorted_query(self):
		sort = {"field": "current_net_sales", "direction": "asc"}
		dataset = _dataset("current_net_sales")
		apply_materialized_report_sort(dataset, sort, "customer-opportunity-intelligence", visible_only=True)
		with patch.object(customer_opportunity_intelligence, "get_customer_opportunity_intelligence", return_value=dataset) as report:
			result = customer_opportunity_intelligence.get_customer_opportunity_intelligence_export({}, sort=sort)
			report.assert_called_once_with({}, sort=sort)
			self.assertEqual(result["rows"], dataset["rows"])
			self.assertEqual(result["sort"], sort)

	def test_hidden_cost_sort_is_declined_even_if_field_is_in_registry(self):
		for key in ("customer-sales-intelligence", "sales-quality-intelligence"):
			dataset = _dataset("net_sales")
			dataset["rows"][0]["gross_profit"] = 1
			dataset["rows"][1]["gross_profit"] = 4
			original = deepcopy(dataset["rows"])
			resolved = apply_materialized_report_sort(
				dataset, {"field": "gross_profit", "direction": "desc"}, key, visible_only=True
			)
			self.assertIsNone(resolved)
			self.assertEqual(dataset["rows"], original)

	def test_all_five_views_use_shared_sort_and_applied_export_scope(self):
		for relative in (
			"basket_affinity/BasketAffinity.vue",
			"customer_sales_intelligence/CustomerSalesIntelligence.vue",
			"customer_opportunity_intelligence/CustomerOpportunityIntelligence.vue",
			"sales_quality_intelligence/SalesQualityIntelligence.vue",
			"sales_forecast/SalesForecast.vue",
		):
			source = (ROOT / "public/js" / relative).read_text(encoding="utf-8")
			self.assertIn(':sort="reportSort"', source, relative)
			self.assertIn('@sort-change="handleSortChange"', source, relative)
			self.assertIn("sort: this.reportSort", source, relative)
			self.assertIn("this.reportSort = result.sort || null", source, relative)
			self.assertIn("filters: { ...this.appliedFilters }, sort: this.reportSort", source, relative)
			self.assertIn("request !== this.requestSequence", source, relative)
			self.assertNotIn("sortable: false", source, relative)

	def test_customer_drilldowns_preserve_displayed_report_scope(self):
		for relative in (
			"customer_sales_intelligence/CustomerSalesIntelligence.vue",
			"customer_opportunity_intelligence/CustomerOpportunityIntelligence.vue",
		):
			source = (ROOT / "public/js" / relative).read_text(encoding="utf-8")
			drilldown = source.split("openReportCell({ column, row }) {", 1)[1].split("formatCell(", 1)[0]
			self.assertIn("this.loading || !this.appliedFilters.company", drilldown, relative)
			self.assertIn("this.scope.company || this.appliedFilters.company", drilldown, relative)
			self.assertIn("this.scope.branch ?? this.appliedFilters.branch", drilldown, relative)
			self.assertIn("this.appliedFilters.from_date", drilldown, relative)
			self.assertIn("this.appliedFilters.to_date", drilldown, relative)
			self.assertNotIn("this.filters.", drilldown, relative)
