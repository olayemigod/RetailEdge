import subprocess
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from retailedge.planning_intelligence import (
	_budget_reference,
	_build_planning_export,
	_inventory_domain,
	_monthly_gl_actuals,
	_safe_domain,
	_summary_cards,
)
from retailedge.planning_scenario_api import get_planning_scenario
from retailedge.scenario_performance import get_scenario_performance

SCENARIO_CONTROLLER = "retailedge.retailedge.doctype.retailedge_planning_scenario.retailedge_planning_scenario"


class TestPlanningMVP(FrappeTestCase):
	def test_expected_domain_unavailability_does_not_queue_error_modals(self):
		# Exercise actual Frappe throw()/message-log behavior, not a mocked exception.
		previous = frappe.get_message_log()
		previous_mute = frappe.flags.mute_messages
		try:
			frappe.flags.mute_messages = False
			frappe.msgprint("Unrelated notice")
			before = frappe.get_message_log()
			filters = frappe._dict(company="Company A", branch="", as_of_date="2026-12-30")
			with (
				patch("retailedge.planning_intelligence.nowdate", return_value="2026-12-31"),
				patch("retailedge.planning_intelligence.get_budget_spend_control", return_value={
					"available": False, "reason": "No submitted budget matches the selected period.",
				}),
			):
				inventory = _safe_domain("inventory", lambda: _inventory_domain(filters))
				budget = _safe_domain("budget", lambda: _budget_reference(filters))
			self.assertFalse(inventory["available"])
			self.assertFalse(budget["available"])
			self.assertIn("Historical Inventory Planning is unavailable", inventory["reason"])
			self.assertIn("No submitted budget matches", budget["reason"])
			denied = _safe_domain("expenses", lambda: frappe.throw("Private detail", frappe.PermissionError))
			self.assertFalse(denied["available"])
			self.assertNotIn("Private detail", denied["reason"])
			self.assertEqual(frappe.get_message_log(), before)
			with self.assertRaises(RuntimeError):
				_safe_domain("cash", lambda: frappe.throw("Unexpected failure", RuntimeError))
			self.assertEqual(frappe.get_message_log()[-1]["message"], "Unexpected failure")
		finally:
			frappe.local.message_log = previous
			frappe.flags.mute_messages = previous_mute

	def test_summary_differentiates_unavailable_from_a_genuine_zero(self):
		cards = {card["key"]: card for card in _summary_cards({
			"sales": {"available": True, "future_rows": [{"forecast": 0, "plan": 0}]},
			"cash": {"available": True, "future_rows": [{"plan": -50}]},
			"expenses": {"available": False},
			"profitability": {"available": False},
		})}
		self.assertEqual(cards["sales_forecast"]["value"], 0)
		self.assertTrue(cards["sales_forecast"]["available"])
		self.assertEqual(cards["cash_plan"]["value"], -50)
		for key in ("expense_plan", "accounting_profit_forecast"):
			self.assertIsNone(cards[key]["value"])
			self.assertFalse(cards[key]["available"])

	def test_frontend_context_races_and_inventory_pagination(self):
		result = subprocess.run(
			["node", "--test", str(Path(__file__).with_name("test_planning_mvp_state.mjs"))],
			capture_output=True, text=True, timeout=30,
		)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

	@patch("retailedge.planning_intelligence.frappe.has_permission", return_value=True)
	@patch("retailedge.planning_intelligence.frappe.get_list")
	def test_gl_actuals_page_across_account_and_ledger_batches(self, get_list, permission):
		accounts = [{"name": f"A-{i:04}"} for i in range(501)]
		def reader(doctype, *, filters, fields, order_by, limit_start, limit_page_length):
			self.assertEqual(order_by, "name asc")
			self.assertEqual(filters["company"], "Company A")
			self.assertLessEqual(limit_page_length, 500)
			if doctype == "Account":
				self.assertEqual(filters["root_type"], "Income")
				rows = accounts
			else:
				self.assertEqual(filters["voucher_type"], ["!=", "Period Closing Voucher"])
				self.assertEqual(filters["is_cancelled"], 0)
				self.assertEqual(filters["posting_date"], ["between", ["2026-06-01", "2026-06-30"]])
				rows = [
					{"name": f"{account}-{i}", "posting_date": "2026-06-10", "debit": 0, "credit": 2}
					for account in filters["account"][1] for i in range(3)
				]
			last = filters.get("name", [None, ""])[1]
			return [row for row in rows if row["name"] > last][:limit_page_length]
		get_list.side_effect = reader
		self.assertEqual(
			_monthly_gl_actuals("Company A", "2026-06-01", "2026-06-30", root_type="Income"),
			[{"period_start": "2026-06-01", "actual": 3006.0}],
		)
		self.assertGreater(get_list.call_count, 5)

	@patch("retailedge.planning_intelligence.nowdate", return_value="2026-12-31")
	@patch("retailedge.planning_intelligence.get_inventory_replenishment", return_value={"items": []})
	@patch("retailedge.planning_intelligence.get_stock_position_export")
	@patch("retailedge.planning_intelligence.get_historical_inventory_demand")
	def test_complete_inventory_export_preserves_identity_and_applied_context(self, demand, stock, replenishment, current_date):
		demand.return_value = {"rows": [
			{"item_code": f"SKU-{item}", "item_name": f"Product {item}", "stock_uom": "Nos", "average_daily_demand": 1}
			for item in range(500)
		]}
		stock.return_value = {"rows": [{"item_code": f"SKU-{item}", "projected_qty": 100} for item in range(500)]}
		scope = {"company": "Company A", "branch": "Branch A", "as_of_date": "2026-12-31", "history_months": 12, "forecast_months": 12}
		assumptions = {"inventory_safety_percent": 0}
		inventory = _inventory_domain(frappe._dict({**scope, **assumptions}))
		self.assertEqual(len(inventory["rows"]), 6000)
		self.assertEqual(inventory["rows"][-1]["cumulative_planned_demand_qty"], 365)
		self.assertEqual(inventory["rows"][-1]["coverage_shortfall_qty"], 265)
		export = _build_planning_export({"scope": scope, "assumptions": assumptions, "domains": {"inventory": {"available": True, **inventory}}})
		coverage = [row for row in export["rows"] if row["section"] == "Inventory Coverage"]
		self.assertEqual(len(coverage), 30000)
		self.assertEqual(len({(row["period_start"], row["reference"]) for row in coverage}), 6000)
		self.assertEqual(coverage[-1]["item_name"], "Product 499")
		self.assertEqual(coverage[-1]["unit"], "Nos")
		self.assertEqual(export["scope"], scope)
		self.assertEqual(export["assumptions"], assumptions)

	@patch("retailedge.planning_scenario_api.frappe.db.exists", return_value=True)
	@patch("retailedge.planning_scenario_api.frappe.get_doc")
	@patch("retailedge.planning_scenario_api.frappe.has_permission")
	def test_scenario_read_and_performance_reject_company_denial_before_comparison(self, permission, get_doc, exists):
		permission.side_effect = lambda doctype, *args, **kwargs: doctype == "RetailEdge Planning Scenario"
		get_doc.return_value = frappe._dict(company="Denied Company", branch="Branch A")
		for reader in (get_planning_scenario, get_scenario_performance):
			with self.assertRaises(frappe.PermissionError):
				reader("PLAN-TEST")

	@patch(f"{SCENARIO_CONTROLLER}.resolve_planning_branch_scope", return_value="")
	@patch(f"{SCENARIO_CONTROLLER}.frappe.has_permission", return_value=True)
	def test_unchanged_scenario_restores_server_owned_baseline(self, permission, branch):
		doc = frappe.get_doc({
			"doctype": "RetailEdge Planning Scenario", "name": "PLAN-TEST", "scenario_name": "Test Plan",
			"status": "Active", "company": "Company A", "as_of_date": "2026-01-01",
			"history_months": 6, "horizon_months": 3, "forecast_snapshot_json": "tampered",
			"snapshot_version": 99, "snapshot_generated_at": "2026-01-02 00:00:00",
		})
		previous = frappe._dict(forecast_snapshot_json="persisted baseline", snapshot_version=1, snapshot_generated_at="2026-01-01 00:00:00", branch=None)
		with patch.object(doc, "is_new", return_value=False), patch.object(doc, "get_doc_before_save", return_value=previous), patch.object(doc, "has_value_changed", return_value=False), patch.object(doc, "_refresh_forecast_snapshot") as refresh:
			doc.validate()
			doc.before_save()
			self.assertEqual(doc.forecast_snapshot_json, previous.forecast_snapshot_json)
			self.assertEqual(doc.snapshot_version, previous.snapshot_version)
			self.assertEqual(doc.snapshot_generated_at, previous.snapshot_generated_at)
			refresh.assert_not_called()
			with patch.object(doc, "has_value_changed", side_effect=lambda field: field == "sales_adjustment_percent"):
				with self.assertRaises(frappe.ValidationError):
					doc.validate()
				doc.status = "Draft"
				doc.validate()
				doc.before_save()
				refresh.assert_called_once()
