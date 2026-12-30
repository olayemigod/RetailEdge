"""Executable register SQL and Hub presentation checks without merchant data."""

import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from retailedge import business_expense_register as register
from retailedge.business_hub_home import _headline_cards
from retailedge.business_hub_visuals import _expense_visual


class TestHubExpenseVisibility(unittest.TestCase):
	def setUp(self):
		self.db = sqlite3.connect(":memory:")
		self.db.row_factory = sqlite3.Row
		self.db.create_function("CONCAT", -1, lambda *values: "".join(map(str, values)))
		self.db.execute(
			"""CREATE TABLE `tabRetailEdge Cashier Expense` (
			name TEXT, company TEXT, branch TEXT, expense_date TEXT, expense_category TEXT,
			amount REAL, expense_status TEXT, ledger_status TEXT, posting_reference TEXT,
			posting_ready INT, docstatus INT, cashier TEXT, description TEXT,
			expense_account TEXT, cost_center TEXT, payment_account TEXT, creation TEXT)"""
		)
		for name, branch, date, amount, status, ledger, ref, ready, docstatus in (
			("posted", "HQ", "2026-12-03", 100, "Posted", "Posted", "JE-1", 1, 1),
			("pending", "HQ", "2026-12-05", 200, "Pending Ledger", "Pending", "", 0, 1),
			("submitted", "HQ", "2026-12-06", 300, "Submitted", "Not Applicable", "", 0, 1),
			("missing-ref", "HQ", "2026-12-07", 400, "Posted", "Posted", "", 0, 1),
			("draft", "HQ", "2026-12-09", 50, "Draft", "Not Applicable", "", 0, 0),
			("rejected", "HQ", "2026-12-10", 60, "Rejected", "Not Applicable", "", 0, 1),
			("cancelled", "HQ", "2026-12-06", 1000, "Cancelled", "Pending", "", 0, 2),
			("outside-branch", "East", "2026-12-06", 5000, "Submitted", "Pending", "", 0, 1),
			("old-date", "HQ", "2026-11-06", 6000, "Submitted", "Pending", "", 0, 1),
		):
			self.db.execute(
				"INSERT INTO `tabRetailEdge Cashier Expense` VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
				(
					name,
					"Demo",
					branch,
					date,
					"Transport",
					amount,
					status,
					ledger,
					ref,
					ready,
					docstatus,
					"cashier",
					"",
					"",
					"",
					"",
					date,
				),
			)

	def tearDown(self):
		self.db.close()

	def sql(self, query, values, as_dict):
		return [frappe._dict(dict(row)) for row in self.db.execute(query.replace("%s", "?"), values)]

	def query(self, include, global_access=False):
		where, values = register._build_cashier_where_sql(
			company="Demo",
			from_date="2026-12-01",
			to_date="2026-12-31",
			category="",
			status="",
			source_type="",
			include_unposted_cashier_expenses=include,
			branch_scope={
				"global_access": global_access,
				"effective_branches": [] if global_access else ["HQ"],
			},
		)
		return {
			"cashier_where": where,
			"cashier_values": values,
			"business_expense_where": "",
			"business_expense_reversal_where": "",
			"ledger_where": "",
		}

	def test_posted_total_invariant_missing_reference_and_scope(self):
		with patch.object(register.frappe, "db", SimpleNamespace(sql=self.sql)):
			posted = register._query_summary(self.query(False))
			combined = register._query_summary(self.query(True))
			rows = register._query_rows(self.query(True), limit=20, offset=0)
			global_totals = register._query_summary(self.query(True, global_access=True))
		self.assertEqual(posted["posted_expense_total"], 100)
		self.assertEqual(combined["posted_expense_total"], posted["posted_expense_total"])
		self.assertEqual(combined["unposted_cashier_total"], 1010)
		self.assertEqual(combined["submitted_count"], 1)
		self.assertEqual(combined["posting_blocked_count"], 2)
		self.assertEqual(combined["posting_not_ready_count"], 3)
		self.assertEqual(global_totals["unposted_cashier_total"], 6010)
		self.assertEqual(
			{r["source_reference"] for r in rows},
			{"posted", "pending", "submitted", "draft", "rejected", "missing-ref"},
		)
		self.assertEqual({r["source_reference"] for r in rows if r["is_posted_expense"]}, {"posted"})

	def test_headline_scope_and_drill_separate(self):
		owner = {
			"available": True,
			"payload": {
				"headline_summary": [
					{"label": "Posted Expenses", "value": 100},
					{"label": "Unposted Cashier Expenses", "value": 1010},
				]
			},
		}
		period = {"from_date": "2026-12-01", "to_date": "2026-12-31"}
		result = _headline_cards(owner, company="Demo", branch="HQ", period=period)
		self.assertEqual([r["value"] for r in result], [100, 1010])
		self.assertEqual([r["route_filters"]["include_unposted_cashier_expenses"] for r in result], [0, 1])
		self.assertEqual(result[1]["route_filters"]["source_type"], "Cashier / POS")
		self.assertTrue(all(r["route_filters"]["branch"] == "HQ" for r in result))

	def test_chart_unposted_only_and_no_implicit_posted_classification(self):
		rows = [{"expense_category": "Transport", "amount": 300, "is_posted_expense": 0}]
		with patch(
			"retailedge.business_hub_visuals.get_expense_register_export", return_value={"rows": rows}
		) as read:
			result = _expense_visual({"company": "Demo", "branch": "HQ"}, currency="NGN")
		self.assertEqual(result["rows"][0]["posted"], 0)
		self.assertEqual(result["rows"][0]["unposted"], 300)
		self.assertEqual(read.call_args.args[0]["branch"], "HQ")
		self.assertEqual(read.call_args.args[0]["include_unposted_cashier_expenses"], 1)
		with patch(
			"retailedge.business_hub_visuals.get_expense_register_export",
			return_value={"rows": [{"expense_category": "Transport", "amount": 300}]},
		):
			with self.assertRaises(frappe.ValidationError):
				_expense_visual({}, currency="NGN")

	def test_business_reversal_and_native_gl_still_posted_once(self):
		self.db.executescript("""
			CREATE TABLE `tabRetailEdge Business Expense` (
			name TEXT, expense_date TEXT, branch TEXT, expense_category TEXT, amount REAL,
			description TEXT, expense_account TEXT, cost_center TEXT, payment_account TEXT,
			creation TEXT, posting_reference_type TEXT, posting_reference TEXT,
			reversal_posting_date TEXT, reversal_reason TEXT, reversed_on TEXT, modified TEXT,
			reversal_reference_type TEXT, reversal_reference TEXT);
			CREATE TABLE `tabJournal Entry` (name TEXT, docstatus INT);
			CREATE TABLE `tabGL Entry` (name TEXT, posting_date TEXT, account TEXT, debit REAL,
			credit REAL, voucher_type TEXT, voucher_no TEXT, creation TEXT);
			CREATE TABLE `tabAccount` (name TEXT, account_name TEXT);
			INSERT INTO `tabJournal Entry` VALUES ('JE-2',1), ('JE-3',1);
			INSERT INTO `tabRetailEdge Business Expense` VALUES
			('BE-1','2026-12-08','HQ','Rent',800,'','Rent','','','2026-12-08',
			'Journal Entry','JE-2','2026-12-10','Reversal','2026-12-10','2026-12-10',
			'Journal Entry','JE-3');
			INSERT INTO `tabAccount` VALUES ('Rent','Rent');
			INSERT INTO `tabGL Entry` VALUES ('GL-1','2026-12-10','Rent',500,0,'Purchase Invoice','PI-1','2026-12-10');
		""")
		query = self.query(True)
		query.update(
			business_expense_where="1=1",
			business_expense_values=[],
			business_expense_reversal_where="1=1",
			business_expense_reversal_values=[],
			ledger_where="1=1",
			ledger_values=[],
			ledger_joins="",
			branch_expression="'HQ'",
			remarks_expression="''",
			cost_center_expression="''",
		)
		with patch.object(register.frappe, "db", SimpleNamespace(sql=self.sql)):
			summary = register._query_summary(query)
			rows = register._query_rows(query, limit=20, offset=0)
		self.assertEqual(summary["posted_expense_total"], 600)  # cashier 100 + 800 - 800 + GL 500
		self.assertEqual(summary["unposted_cashier_total"], 1010)
		self.assertEqual(
			{row["source_type"] for row in rows if row["is_posted_expense"]},
			{"Cashier / POS", "Business Expense", "Business Expense Reversal", "Supplier / Business"},
		)

	def test_neotex_observed_totals_awaiting_review_not_already_posting_blocked(self):
		# Synthetic amounts reproduce only the aggregate evidence, not any real record.
		self.db.execute("DELETE FROM `tabRetailEdge Cashier Expense`")
		for idx in range(217):
			self.db.execute(
				"INSERT INTO `tabRetailEdge Cashier Expense` VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
				(
					str(idx),
					"Demo",
					"HQ",
					"2026-12-30",
					"Transport",
					14000 if idx < 216 else 212000,
					"Submitted",
					"Not Applicable",
					"",
					int(idx >= 158),
					1,
					"synthetic",
					"",
					"",
					"",
					"",
					"2026-12-30",
				),
			)
		with patch.object(register.frappe, "db", SimpleNamespace(sql=self.sql)):
			summary = register._query_summary(self.query(True))
			posted_only = register._query_summary(self.query(False))
		self.assertEqual(summary["count"], 217)
		self.assertEqual(summary["unposted_cashier_total"], 3236000)
		self.assertEqual(summary["posted_expense_total"], 0)
		self.assertEqual(summary["submitted_count"], 217)
		self.assertEqual(summary["posting_not_ready_count"], 158)
		self.assertEqual(summary["posting_blocked_count"], 0)
		self.assertEqual(posted_only["count"], 0)
