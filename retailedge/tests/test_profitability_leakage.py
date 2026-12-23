from pathlib import Path
import unittest
from unittest.mock import patch

import frappe

from retailedge import profitability_leakage as leakage


def test_leakage_evidence_is_bounded_permission_scoped_and_invoice_aggregated():
	text = Path("retailedge/profitability_leakage.py").read_text()
	assert "_get_permitted_invoice_headers" in text
	assert "_assert_report_access" in text
	assert "should_hide_cost_price" in text
	assert "MAX_LEAKAGE_EVIDENCE_ROWS = 100" in text
	assert "MAX_LEAKAGE_SOURCE_ROWS" not in text
	assert "_read_sales_invoice_children" in text
	assert "matching_invoice_count" in text
	assert 'group_by="parent"' in text
	assert "_aggregate_invoice_evidence" in text
	assert '"base_price_list_rate"' in text
	assert '"incoming_rate"' in text
	assert '"effective_discount_percent"' in text
	assert '"missing_recorded_cost"' in text
	assert "ignore_permissions" not in text
	assert "frappe.db.commit" not in text


def test_leakage_invoice_drillthrough_opens_native_document_in_new_tab():
	component = Path("retailedge/public/js/profitability_intelligence/ProfitabilityIntelligence.vue").read_text()
	assert "Review Evidence" in component
	assert "Showing {0} of {1} matching invoices" in component
	assert "get_margin_leakage_evidence" in component
	assert "Effective Discount vs Price List" in component
	assert "Missing Recorded Cost" in component
	assert 'window.open(selected.route, "_blank", "noopener,noreferrer")' in component
	assert 'fieldtype: "HTML"' not in component
	assert "innerHTML" not in component


class TestProfitabilityLeakageCompleteness(unittest.TestCase):
	def test_leakage_evidence_complete_selected_lines_and_exact_population(self):
		headers = [
			frappe._dict(name=f"INV-{i:06d}", posting_date="2026-08-20", customer="Customer", branch="Abuja")
			for i in range(2101)
		]
		names = [row.name for row in headers]
		matching = names[-101:]
		last = names[-1]
		items = [
			frappe._dict(
				name=f"LINE-{i:06d}", parent=name, idx=1, item_code="Carton Item",
				item_name="Carton Item", qty=2, stock_qty=24, base_net_amount=180,
				incoming_rate=5, base_price_list_rate=100,
			)
			for i, name in enumerate(matching)
		]
		items.extend(
			frappe._dict(
				name=f"ZZ-{i:06d}", parent=last, idx=i + 2, item_code="Carton Item",
				item_name="Carton Item", qty=2, stock_qty=24, base_net_amount=180,
				incoming_rate=5, base_price_list_rate=100,
			)
			for i in range(2100)
		)
		items.append(frappe._dict(name="FOREIGN", parent="FOREIGN", idx=1, item_code="Carton Item"))

		def read_children(doctype, **kwargs):
			assert doctype == "Sales Invoice Item"
			query = kwargs["filters"]
			assert query["parenttype"] == "Sales Invoice"
			assert query["item_code"] == "Carton Item"
			parents = set(query["parent"][1])
			assert parents.issubset(names)
			assert len(parents) <= 500
			if kwargs.get("group_by"):
				assert kwargs["limit"] == len(parents)
				return [frappe._dict(parent=name) for name in matching if name in parents]
			assert parents.issubset(matching[-100:])
			assert kwargs["limit_page_length"] <= 500
			cursor = query.get("name", ["", ""])[1]
			return [
				row for row in items if row.parent in parents and row.name > cursor
			][:kwargs["limit_page_length"]]

		filters = {"company": "Scope Co", "branch": "Abuja", "from_date": "2026-08-01", "to_date": "2026-08-31"}
		with (
			patch.object(leakage, "_validate_filters"),
			patch.object(leakage, "_assert_report_access") as access,
			patch.object(leakage, "should_hide_cost_price", return_value=False),
			patch.object(leakage, "_get_permitted_invoice_headers", return_value=headers),
			patch.object(leakage.frappe, "get_all", side_effect=read_children),
		):
			result = leakage.get_margin_leakage_evidence("Carton Item", filters)
			assert access.call_args.args[0].item_code == "Carton Item"
		assert result["matching_invoice_count"] == 101
		assert result["row_count"] == 100
		assert result["truncated"] == 1
		assert [row["invoice"] for row in result["rows"]] == list(reversed(matching[-100:]))
		row = result["rows"][0]
		assert row["branch"] == "Abuja"
		assert row["line_count"] == 2101
		assert row["qty"] == 2101 * 24
		assert row["net_sales"] == 2101 * 180
		assert row["cost_of_sales"] == 2101 * 120
		assert row["gross_profit"] == 2101 * 60
		assert row["price_list_value"] == 2101 * 200
		assert row["effective_discount_percent"] == 10


	def test_leakage_cost_restriction_precedes_invoice_and_item_reads(self):
		with (
			patch.object(leakage, "_validate_filters"),
			patch.object(leakage, "_assert_report_access"),
			patch.object(leakage, "should_hide_cost_price", return_value=True),
			patch.object(leakage, "_get_permitted_invoice_headers") as headers,
			patch.object(leakage.frappe, "get_all") as children,
		):
			with self.assertRaises(frappe.PermissionError):
				leakage.get_margin_leakage_evidence("Carton Item", {
					"company": "Scope Co", "from_date": "2026-08-01", "to_date": "2026-08-31",
				})
		headers.assert_not_called()
		children.assert_not_called()


	def test_return_reference_value_uses_transaction_quantity_and_signed_stock_cost(self):
		row = frappe._dict(
			parent="RETURN", qty=-2, stock_qty=-24, base_price_list_rate=100,
			base_net_amount=-180, incoming_rate=5,
		)
		result = leakage._aggregate_invoice_evidence([row], {"RETURN": frappe._dict(branch="Abuja")})[0]
		assert result["price_list_value"] == -200
		assert result["cost_of_sales"] == -120
		assert result["gross_profit"] == -60
		assert result["effective_discount_percent"] is None
