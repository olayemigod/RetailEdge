from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from retailedge.payment_settlement_analysis import (
	SUPPORTED_GROUP_BY,
	_add_invoice_tender,
	_add_payment,
	_finalise_bucket,
	_new_bucket,
	_normalise_group_by,
	_period_group,
)

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "payment_settlement_analysis.py"
VIEW = ROOT / "public" / "js" / "payment_settlement_analysis" / "PaymentSettlementAnalysis.vue"
BUNDLE = ROOT / "public" / "js" / "payment_settlement_analysis.bundle.js"
PAGE_JSON = ROOT / "retailedge" / "page" / "payment_settlement_analysis" / "payment_settlement_analysis.json"
PAGE_JS = ROOT / "retailedge" / "page" / "payment_settlement_analysis" / "payment_settlement_analysis.js"
REPORT_CENTER = ROOT / "report_center.py"
CAPABILITIES = ROOT / "reporting_capabilities.py"
ACTIONS = ROOT / "reporting_actions.py"
SHELL_ACTIONS = ROOT / "public" / "js" / "retailedge_reporting_actions.js"
SORTING = ROOT / "report_sorting.py"
PAYMENT_PERMISSION_PATCH = ROOT / "patches" / "ensure_retailedge_manager_payment_entry_read.py"
PATCHES = ROOT / "patches.txt"
HOOKS = ROOT / "hooks.py"


class TestPaymentSettlementAnalysis(FrappeTestCase):
	def test_supported_dimensions_exclude_cashier_and_invoice_payment_mode_inference(self):
		self.assertEqual(
			SUPPORTED_GROUP_BY,
			(
				"Day",
				"Week",
				"Month",
				"Quarter",
				"Year",
				"Mode of Payment",
				"Branch",
				"Payment Type",
				"Party Type",
				"Party",
				"Settlement Account",
				"Payment Source",
				"Payment Document",
			),
		)
		self.assertNotIn("Cashier", SUPPORTED_GROUP_BY)
		self.assertEqual(_normalise_group_by("mode of payment"), "Mode of Payment")
		self.assertEqual(_normalise_group_by(""), "Mode of Payment")

	def test_period_grouping_is_stable(self):
		self.assertEqual(_period_group("2026-09-22", "Day"), ("2026-09-22", "2026-09-22"))
		self.assertEqual(_period_group("2026-09-22", "Week")[0], "2026-W39")
		self.assertEqual(_period_group("2026-09-22", "Month")[0], "2026-09")
		self.assertEqual(_period_group("2026-09-22", "Quarter"), ("2026-Q3", "Q3 2026"))
		self.assertEqual(_period_group("2026-09-22", "Year"), ("2026", "2026"))

	def test_external_receipts_payments_and_internal_transfers_remain_distinct(self):
		bucket = _new_bucket("All", "All")
		_add_payment(
			bucket,
			frappe._dict(
				payment_type="Receive",
				party_type="Customer",
				base_paid_amount=100,
				base_received_amount=100,
				unallocated_amount=30,
				paid_from_account_currency="NGN",
			),
			company_currency="NGN",
		)
		_add_payment(
			bucket,
			frappe._dict(
				payment_type="Pay",
				party_type="Supplier",
				base_paid_amount=60,
				base_received_amount=60,
				unallocated_amount=0,
			),
			company_currency="NGN",
		)
		_add_payment(
			bucket,
			frappe._dict(
				payment_type="Internal Transfer",
				base_paid_amount=50,
				base_received_amount=50,
			),
			company_currency="NGN",
		)
		row = _finalise_bucket(bucket)

		self.assertEqual(row["payment_count"], 3)
		self.assertEqual(row["receive_count"], 1)
		self.assertEqual(row["pay_count"], 1)
		self.assertEqual(row["transfer_count"], 1)
		self.assertEqual(row["money_in"], 100)
		self.assertEqual(row["money_out"], 60)
		self.assertEqual(row["net_external_settlement"], 40)
		self.assertEqual(row["transfer_amount"], 50)
		self.assertEqual(row["customer_receipts_allocated"], 70)
		self.assertEqual(row["customer_advance_available"], 30)
		self.assertEqual(row["average_external_payment"], 80)

	def test_customer_advance_metrics_fail_closed_for_unknown_or_foreign_party_currency(self):
		for party_currency in ("", "USD"):
			bucket = _new_bucket(party_currency or "blank", party_currency or "blank")
			_add_payment(
				bucket,
				frappe._dict(
					payment_type="Receive",
					party_type="Customer",
					base_paid_amount=100,
					base_received_amount=100,
					unallocated_amount=50,
					paid_from_account_currency=party_currency,
				),
				company_currency="NGN",
			)
			row = _finalise_bucket(bucket)
			self.assertEqual(row["money_in"], 100)
			self.assertEqual(row["customer_receipts_allocated"], 0)
			self.assertEqual(row["customer_advance_available"], 0)
			self.assertEqual(row["multi_currency_exception_count"], 1)

	def test_backend_uses_recorded_tender_and_does_not_infer_cashier_or_invoice_payment_mode(self):
		source = BACKEND.read_text(encoding="utf-8")
		for token in (
			'"docstatus": 1',
			'"Payment Entry"',
			"base_paid_amount",
			"base_received_amount",
			"unallocated_amount",
			"constrain_report_filters",
			"_payment_branch_field",
			'"cashier_dimension": "Not exposed; Payment Entry owner is not treated as cashier"',
			'"invoice_payment_mode_policy": "Payment Mode is not inferred from Sales Invoice; uses recorded tender rows"',
		):
			self.assertIn(token, source)
		self.assertIn("invoice_tender_events(filters", source)
		for forbidden in (
			"frappe.db.sql",
			"frappe.db.commit",
			"ignore_permissions",
			'"owner"',
			"Sales Invoice.owner",
		):
			self.assertNotIn(forbidden, source)

	def test_split_tender_and_change_not_double_counted_with_payment_entries(self):
		from retailedge.payment_tender_events import _net_tender_rows

		tender = _net_tender_rows(
			{"name": "SI", "base_change_amount": 20, "account_for_change_amount": "Till"},
			[
				{"mode_of_payment": "Cash", "account": "Till", "base_amount": 50},
				{"mode_of_payment": "Moniepoint", "account": "Bank", "base_amount": 70},
			],
		)
		self.assertEqual(tender, [("Cash", "Till", 30), ("Moniepoint", "Bank", 70)])
		bucket = _new_bucket("All", "All")
		for _mode, _account, amount in tender:
			_add_invoice_tender(bucket, {"tender_amount": amount}, monetary=True)
		_add_invoice_tender(bucket, {"tender_amount": -10}, monetary=True)
		_add_invoice_tender(bucket, {"tender_amount": 25}, monetary=False)
		_add_payment(bucket, frappe._dict(payment_type="Receive", base_received_amount=40), company_currency="NGN")
		row = _finalise_bucket(bucket)
		self.assertEqual(row["money_in"], 140)
		self.assertEqual(row["money_out"], 10)
		self.assertEqual(row["invoice_tender_net"], 115)
		self.assertEqual(row["other_tender_net"], 25)
		self.assertEqual(row["payment_entry_count"], 1)
		self.assertEqual(row["invoice_tender_count"], 4)
		self.assertEqual(row["customer_advance_available"], 0)

	def test_mode_filter_matches_only_selected_settlement(self):
		from retailedge.sales_reporting import _matching_payment_amount

		summary = {"payment_breakdown": [
			{"mode_of_payment": "Cash", "amount": 30},
			{"mode_of_payment": "Moniepoint", "amount": 70},
		]}
		self.assertEqual(_matching_payment_amount(summary, "Moniepoint"), 70)
		self.assertEqual(_matching_payment_amount(summary, "Monie"), 0)

	def test_native_pos_and_sales_invoice_sources_scoped_before_tender_query(self):
		from retailedge.payment_tender_events import invoice_tender_events

		queries = {}
		child_queries = []

		def get_list(doctype, **kwargs):
			queries[doctype] = kwargs["filters"]
			return [frappe._dict(name=doctype, posting_date="2026-12-21", customer="C", branch="Abuja")]

		def get_all(doctype, **kwargs):
			child_queries.append(kwargs["filters"])
			parent = kwargs["filters"]["parent"][1][0]
			return [frappe._dict(parent=parent, mode_of_payment="Moniepoint", account="Bank", base_amount=100)]

		meta = frappe._dict(
			has_field=lambda name: name == "branch",
			get_field=lambda name: frappe._dict(permlevel=0),
			get_permlevel_access=lambda **kwargs: [0],
		)
		permitted = ["name", "posting_date", "company", "customer", "conversion_rate", "branch",
			"mode_of_payment", "account", "amount", "base_amount"]
		filters = frappe._dict(company="Merchant", branch="Abuja", from_date="2026-12-01",
			to_date="2026-12-21", mode_of_payment="Moniepoint")
		with (
			patch("frappe.has_permission", return_value=True),
			patch("frappe.get_meta", return_value=meta),
			patch("frappe.model.get_permitted_fields", return_value=permitted),
			patch("frappe.get_list", side_effect=get_list),
			patch("frappe.get_all", side_effect=get_all),
		):
			events, excluded = invoice_tender_events(filters, batch_size=20)
		self.assertEqual(excluded, [])
		self.assertEqual({event.source for event in events}, {"Sales Invoice", "POS Invoice"})
		self.assertEqual(queries["Sales Invoice"]["is_consolidated"], 0)
		for query in queries.values():
			self.assertEqual(query["company"], "Merchant")
			self.assertEqual(query["branch"], "Abuja")
			self.assertEqual(query["docstatus"], 1)
		self.assertEqual([query["parenttype"] for query in child_queries], ["Sales Invoice", "POS Invoice"])
		self.assertTrue(all(query["parentfield"] == "payments" for query in child_queries))

	def test_unreadable_or_unattributed_invoice_source_is_disclosed(self):
		from retailedge.payment_tender_events import invoice_tender_events

		with (
			patch("frappe.has_permission", side_effect=lambda doctype, *args: doctype == "Sales Invoice"),
			patch("frappe.get_meta", return_value=frappe._dict(has_field=lambda name: False)),
			patch("frappe.get_list") as get_list,
		):
			events, excluded = invoice_tender_events(frappe._dict(branch="Abuja"), batch_size=20)
		self.assertEqual(events, [])
		self.assertEqual(excluded, ["Sales Invoice", "POS Invoice"])
		get_list.assert_not_called()

	def test_manager_payment_entry_read_patch_is_minimal_and_registered(self):
		patch = PAYMENT_PERMISSION_PATCH.read_text(encoding="utf-8")
		patches = PATCHES.read_text(encoding="utf-8")
		for role in (
			"RetailEdgeManager",
			"RetailEdgeBranchManager",
		):
			self.assertIn(role, patch)
		for allowed in (
			'update_permission_property(DOCTYPE, role, PERMLEVEL, "read", 1)',
			'update_permission_property(DOCTYPE, role, PERMLEVEL, "select", 1)',
			'update_permission_property(DOCTYPE, role, PERMLEVEL, "report", 1)',
		):
			self.assertIn(allowed, patch)
		for forbidden in (
			'"write", 1',
			'"create", 1',
			'"submit", 1',
			'"cancel", 1',
			'"amend", 1',
		):
			self.assertNotIn(forbidden, patch)
		self.assertIn("retailedge.patches.ensure_retailedge_manager_payment_entry_read", patches)
		hooks = HOOKS.read_text(encoding="utf-8")
		self.assertIn('"retailedge.patches.ensure_retailedge_manager_payment_entry_read.execute"', hooks)

	def test_page_provider_catalogue_and_governance_are_wired(self):
		for path in (VIEW, BUNDLE, PAGE_JSON, PAGE_JS):
			self.assertTrue(path.exists(), f"Missing Payment & Settlement Analysis artifact: {path}")

		view = VIEW.read_text(encoding="utf-8")
		bundle = BUNDLE.read_text(encoding="utf-8")
		report_center = REPORT_CENTER.read_text(encoding="utf-8")
		capabilities = CAPABILITIES.read_text(encoding="utf-8")
		actions = ACTIONS.read_text(encoding="utf-8")
		shell = SHELL_ACTIONS.read_text(encoding="utf-8")
		sorting = SORTING.read_text(encoding="utf-8")

		for token in (
			"Payment Methods",
			"Customer Receipts",
			"Supplier Payments",
			"Payments by Branch",
			"Settlement Accounts",
			"Customer Advances",
			':sort="reportSort"',
			'@sort-change="handleSortChange"',
		):
			self.assertIn(token, view)
		self.assertIn('const REPORT_KEY = "payment-settlement-analysis"', bundle)
		self.assertIn('"target": "payment-settlement-analysis"', report_center)
		self.assertIn('"payment-settlement-analysis": ReportCapabilitySpec', capabilities)
		self.assertIn('if key == "payment-settlement-analysis"', actions)
		self.assertIn('"/app/payment-settlement-analysis": "payment-settlement-analysis"', shell)
		self.assertIn('"payment-settlement-analysis": frozenset', sorting)



	def test_complete_payment_and_tender_population_above_old_ceiling(self):
		from retailedge import payment_settlement_analysis as analysis

		parent_names = {
			"Sales Invoice": [f"SI-{i:06d}" for i in range(2601)],
			"POS Invoice": [f"POS-{i:06d}" for i in range(2601)],
		}
		payment_names = [f"PE-{i:06d}" for i in range(5101)]
		meta = frappe._dict(
			has_field=lambda name: name in ("branch", "base_change_amount", "account_for_change_amount"),
			get_field=lambda name: frappe._dict(permlevel=0),
			get_permlevel_access=lambda **kwargs: [0],
		)
		permitted = ["name", "posting_date", "company", "customer", "conversion_rate", "branch",
			"base_change_amount", "account_for_change_amount", "mode_of_payment", "account", "amount", "base_amount"]

		def read_list(doctype, **kwargs):
			query = kwargs["filters"]
			self.assertEqual(query["company"], "Merchant")
			self.assertEqual(query["branch"], "Abuja")
			self.assertEqual(query["docstatus"], 1)
			self.assertEqual(query["posting_date"], ["between", ["2026-12-01", "2026-12-21"]])
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = query.get("name", ["", ""])[1]
			if doctype == "Payment Entry":
				return [
					frappe._dict(name=name, posting_date="2026-12-21", payment_type="Receive", party_type="Customer",
						mode_of_payment="Cash", base_paid_amount=10, base_received_amount=10,
						paid_from_account_currency="NGN", unallocated_amount=0)
					for name in payment_names if name > cursor
				][:kwargs["limit_page_length"]]
			if doctype == "Sales Invoice":
				self.assertEqual(query["is_consolidated"], 0)
			return [
				frappe._dict(name=name, posting_date="2026-12-21", customer="C", branch="Abuja",
					base_change_amount=2, account_for_change_amount="Till")
				for name in parent_names[doctype] if name > cursor
			][:kwargs["limit_page_length"]]

		def read_all(doctype, **kwargs):
			query = kwargs["filters"]
			if doctype == "Account":
				self.assertEqual(query["company"], "Merchant")
				return ["Till", "Bank"]
			self.assertEqual(doctype, "Sales Invoice Payment")
			self.assertEqual(query["parentfield"], "payments")
			parents = query["parent"][1]
			self.assertTrue(set(parents).issubset(parent_names[query["parenttype"]]))
			self.assertLessEqual(len(parents), 500)
			cursor = query.get("name", ["", ""])[1]
			rows = [
				frappe._dict(name=f"{parent}-{suffix}", parent=parent, mode_of_payment=mode, account=account, base_amount=amount)
				for parent in parents
				for suffix, mode, account, amount in (("1", "Cash", "Till", 5), ("2", "Transfer", "Bank", 7))
			]
			return [row for row in sorted(rows, key=lambda row: row.name) if row.name > cursor][:kwargs["limit_page_length"]]

		filters = frappe._dict(company="Merchant", branch="Abuja", from_date="2026-12-01",
			to_date="2026-12-21", group_by="Mode of Payment")
		with (
			patch("frappe.has_permission", return_value=True),
			patch("frappe.get_meta", return_value=meta),
			patch("frappe.model.get_permitted_fields", return_value=permitted),
			patch("frappe.get_cached_value", return_value="NGN"),
			patch.object(analysis, "_payment_branch_field", return_value="branch"),
			patch("frappe.get_list", side_effect=read_list),
			patch("frappe.get_all", side_effect=read_all),
		):
			result = analysis._build_dataset(filters)

		rows = {row["group_key"]: row for row in result["rows"]}
		self.assertEqual(result["scan"]["payment_rows"], 5101)
		self.assertEqual(result["scan"]["invoice_tender_events"], 10404)
		self.assertEqual(rows["Cash"]["money_in"], 5101 * 10 + 5202 * 3)
		self.assertEqual(rows["Transfer"]["money_in"], 5202 * 7)
		self.assertEqual(rows["Cash"]["payment_entry_count"], 5101)
		self.assertEqual(rows["Cash"]["invoice_tender_count"], 5202)
		self.assertEqual(rows["Transfer"]["invoice_tender_count"], 5202)
		self.assertEqual(result["metadata"]["excluded_invoice_sources"], [])
