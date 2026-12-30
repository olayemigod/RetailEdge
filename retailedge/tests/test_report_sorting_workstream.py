"""Workstream regression: governed report ordering, scope and file output."""
import csv
import io
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from retailedge import (
	business_expense_register,
	cash_movement,
	expense_register,
	operating_report_defaults,
	reporting_actions,
	reporting_files,
)
from retailedge.report_sorting import apply_materialized_report_sort

ROOT = Path(__file__).resolve().parents[1]
SORT = {"field": "net_sales", "direction": "asc"}
FILTERS = {"company": "Example", "branch": "Branch A"}


def _dataset():
	return {
		"title": "Sales Analysis",
		"columns": [
			{"fieldname": "group_label", "label": "Group", "fieldtype": "Data"},
			{"fieldname": "net_sales", "label": "Net Sales", "fieldtype": "Currency"},
			{"fieldname": "gross_profit", "label": "Profit", "fieldtype": "Currency", "hidden": True},
		],
		"rows": [
			{"group_label": "A", "net_sales": 10, "gross_profit": 2},
			{"group_label": "B", "net_sales": 2, "gross_profit": 1},
			{"group_label": "C", "net_sales": 10, "gross_profit": 3},
			{"group_label": "D", "net_sales": None, "gross_profit": 4},
		],
		"summary": [],
	}


class TestReportSortingWorkstream(TestCase):
	def test_scope_wrappers_forward_sort(self):
		for name in ("sales_by_item", "sales_invoice_register", "purchase_register"):
			with (
				self.subTest(report=name),
				patch.object(operating_report_defaults, "_constrain_report_filters", return_value=FILTERS) as constrain,
				patch.object(operating_report_defaults, "_base_get_" + name, return_value={}) as reader,
			):
				getattr(operating_report_defaults, "get_" + name)({"company": "Draft"}, page=2, page_size=25, sort=SORT)
				constrain.assert_called_once_with({"company": "Draft"})
				reader.assert_called_once_with(filters=FILTERS, page=2, page_size=25, sort=SORT)

	def test_materialized_export_orders_entire_dataset_before_page_slice(self):
		for direction, expected in (("asc", ["B", "A", "C", "D"]), ("desc", ["A", "C", "B", "D"])):
			sort = {**SORT, "direction": direction}
			with patch.object(reporting_actions, "_export_handler", return_value=lambda filters: _dataset()):
				result = reporting_actions.get_report_dataset("sales-analysis", FILTERS, sort)
				self.assertEqual([row["group_label"] for row in result["rows"]], expected)
				page = reporting_files._slice_rows(result["rows"], {"scope": "current_page"}, 1, 2)
				self.assertEqual([row["group_label"] for row in page], expected[1:3])
				self.assertEqual(result["sort"], sort)
		with patch.object(reporting_actions, "_export_handler", return_value=lambda filters: _dataset()):
			self.assertEqual(reporting_actions.get_report_dataset("sales-analysis", FILTERS), _dataset())

	def test_hidden_column_cannot_control_export_order(self):
		dataset = _dataset()
		original = deepcopy(dataset["rows"])
		self.assertIsNone(apply_materialized_report_sort(
			dataset, {"field": "gross_profit", "direction": "desc"}, "sales-analysis"
		))
		self.assertEqual(dataset["rows"], original)
		self.assertFalse(dataset["columns"][-1]["sortable"])

	def test_sql_exports_delegate_to_the_query_order(self):
		for key, field in (("cash-movement", "money_in"), ("expense-register", "amount")):
			sort = {"field": field, "direction": "asc"}
			with (
				self.subTest(report=key),
				patch.object(reporting_actions, "_export_handler") as handler,
			):
				implementation = handler.return_value
				reporting_actions.get_report_dataset(key, FILTERS, sort)
				implementation.assert_called_once_with(filters=FILTERS, sort=sort)

	def test_query_order_helpers_use_fixed_expressions_and_hide_cashier(self):
		sort = {"field": "amount", "direction": "asc"}
		normalized, sql = expense_register._cashier_expense_sort(sort, show_cashier=True)
		self.assertEqual(normalized, sort)
		self.assertEqual(sql, "amount ASC, creation DESC, name DESC")
		normalized, sql = expense_register._cashier_expense_sort(
			{"field": "cashier", "direction": "desc"}, show_cashier=False
		)
		self.assertIsNone(normalized)
		self.assertEqual(sql, "expense_date desc, creation desc")
		self.assertEqual(business_expense_register._consolidated_expense_sort(sort)[0], sort)
		self.assertEqual(cash_movement._cash_movement_sort({"field": "money_in", "direction": "desc"})[0],
			{"field": "money_in", "direction": "desc"})

	def test_current_page_csv_uses_sorted_data_and_checks_export_permission(self):
		with (
			patch.object(reporting_files, "require_report_action") as permission,
			patch.object(reporting_actions, "_export_handler", return_value=lambda filters: _dataset()),
			patch.object(reporting_files, "_set_download_response") as download,
		):
			reporting_files.download_report(
				"sales-analysis", FILTERS, {"format": "csv", "scope": "current_page"},
				start=1, page_length=2, sort=SORT,
			)
			permission.assert_called_once_with("sales-analysis", action="export", company="Example", branch="Branch A")
			content, key, file_format = download.call_args.args
			self.assertEqual((key, file_format), ("sales-analysis", "csv"))
			self.assertEqual(list(csv.reader(io.StringIO(content.decode("utf-8-sig")))),
				[["Group", "Net Sales"], ["A", "10"], ["C", "10"]])

	def test_print_checks_permission_and_uses_sorted_dataset(self):
		with (
			patch.object(reporting_files, "require_report_action") as permission,
			patch.object(reporting_files, "get_report_dataset", return_value=_dataset()) as dataset,
			patch.object(reporting_files, "_report_html", return_value="<html></html>"),
		):
			reporting_files.get_report_print_html("sales-analysis", FILTERS, sort=SORT)
			permission.assert_called_once_with("sales-analysis", action="print", company="Example", branch="Branch A")
			dataset.assert_called_once_with("sales-analysis", FILTERS, sort=SORT)

	def test_shared_shell_sends_displayed_sort_and_page(self):
		source = (ROOT / "public/js/retailedge_reporting_actions.js").read_text(encoding="utf-8")
		self.assertIn("if (parent?.appliedFilters?.company) return { ...parent.appliedFilters };", source)
		self.assertIn("component?.$attrs?.pagination || parent?.pagination", source)
		self.assertIn("sort: JSON.stringify(sort)", source)
		self.assertEqual(source.count("sort: this.$attrs.sort || null"), 2)
		self.assertIn("filters, sort });", source)

	def test_direct_export_labels_follow_applied_scope(self):
		for relative in (
			"inventory_intelligence/InventoryIntelligenceCentre.vue",
			"stock_accounting_integrity/StockAccountingIntegrityReport.vue",
		):
			source = (ROOT / "public/js" / relative).read_text(encoding="utf-8")
			export = source.split("exportDataset() {", 1)[1].split("\n\t},\n\tcreated()", 1)[0]
			self.assertIn("this.appliedFilters.company", export)
			self.assertNotIn("this.filters.", export)
			self.assertNotIn("this.filters[", export)

	def test_managed_review_does_not_sort_a_truncated_preview(self):
		source = (ROOT / "public/js/managed_review_reports/ManagedReviewReport.vue").read_text(encoding="utf-8")
		self.assertIn(':sort="sort"', source)
		self.assertIn("if (this.truncated) return;", source)
		self.assertIn("sortMaterializedRows", source)
