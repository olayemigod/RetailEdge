from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from retailedge.cash_deposit_register import (
	_build_register_filters,
	_own_deposit_actions,
	_register_reader,
	list_cash_deposits,
	search_cash_deposit_options,
)
from retailedge.edgesuite_ui import _can_open_target


class TestCashDepositRegister(unittest.TestCase):
	@patch("retailedge.cash_deposit_register.frappe.session")
	@patch("retailedge.cash_deposit_register.frappe.get_roles", return_value=["RetailEdgeCashier"])
	@patch("retailedge.cash_deposit_register.frappe.has_permission", return_value=True)
	@patch("retailedge.cash_deposit_register.require_cash_custody_fields_installed")
	@patch("retailedge.cash_deposit_register._assert_read_permission")
	@patch("retailedge.cash_deposit_register._resolve_branch_condition", return_value=("retailedge_branch", "Abuja", {}))
	def test_cashier_scope_is_own_deposits_only(self, _branch, _company, _fields, _read, _roles, session):
		session.user = "cashier@example.com"
		filters = _build_register_filters(company="Concepts", branch="Abuja", opening_shift="OPEN-1")
		self.assertEqual(filters["company"], "Concepts")
		self.assertEqual(filters["retailedge_branch"], "Abuja")
		self.assertEqual(filters["retailedge_cashier"], session.user)
		self.assertEqual(filters["retailedge_cash_custody_type"], "Cash Deposit")
		self.assertEqual(filters["payment_type"], "Internal Transfer")
		self.assertEqual(filters["retailedge_pos_opening_shift"], "OPEN-1")
		with self.assertRaises(frappe.PermissionError):
			_build_register_filters(company="Concepts", branch="Abuja", cashier="other@example.com")

	@patch("retailedge.cash_deposit_register.frappe.get_roles", return_value=["RetailEdgeBranchManager"])
	@patch("retailedge.cash_deposit_register.frappe.has_permission", return_value=False)
	def test_native_payment_entry_read_is_required_for_reviewers(self, _permission, _roles):
		with self.assertRaises(frappe.PermissionError):
			_build_register_filters(company="Concepts")

	@patch("retailedge.cash_deposit_register.frappe.session")
	@patch("retailedge.cash_deposit_register.frappe.get_roles", return_value=["RetailEdgeBranchManager"])
	@patch("retailedge.cash_deposit_register.frappe.has_permission", return_value=True)
	@patch("retailedge.cash_deposit_register.require_cash_custody_fields_installed")
	@patch("retailedge.cash_deposit_register._assert_read_permission")
	@patch("retailedge.cash_deposit_register._resolve_branch_condition", return_value=("retailedge_branch", ["in", ["Abuja", "Lagos"]], {}))
	def test_manager_scope_intersects_native_and_branch_authority(self, branch, _company, _fields, _read, _roles, session):
		session.user = "manager@example.com"
		filters = _build_register_filters(company="Concepts", cashier="cashier@example.com", bank_account="Bank-1", docstatus="draft")
		self.assertEqual(filters["retailedge_branch"], ["in", ["Abuja", "Lagos"]])
		self.assertEqual(filters["retailedge_cashier"], "cashier@example.com")
		self.assertEqual(filters["bank_account"], "Bank-1")
		self.assertEqual(filters["docstatus"], 0)
		branch.return_value = ("retailedge_branch", "__never__", {})
		filters = _build_register_filters(company="Concepts")
		self.assertEqual(filters["retailedge_branch"], "__never__")

	@patch("retailedge.cash_deposit_register._build_register_filters", return_value={"company": "Concepts", "payment_type": "Internal Transfer", "retailedge_cash_custody_type": "Cash Deposit"})
	@patch("retailedge.cash_deposit_register._register_access_mode", return_value="native")
	@patch("retailedge.cash_deposit_register.frappe.get_list")
	def test_pagination_does_not_cap_state_totals(self, get_list, _access, _scope):
		get_list.side_effect = [
			[frappe._dict(name="DEP-1", docstatus=1), frappe._dict(name="DEP-2", docstatus=0)],
			[
				frappe._dict(docstatus=0, currency="NGN", count=3, amount=6000),
				frappe._dict(docstatus=1, currency="NGN", count=1, amount=2000),
			],
		]
		result = list_cash_deposits(company="Concepts", page_size=1)
		self.assertEqual(len(result["rows"]), 1)
		self.assertTrue(result["pagination"]["has_next"])
		self.assertEqual(result["totals"]["draft"], [{"currency": "NGN", "count": 3, "amount": 6000.0}])
		self.assertEqual(result["totals"]["submitted"], [{"currency": "NGN", "count": 1, "amount": 2000.0}])
		self.assertEqual(get_list.call_args_list[0].kwargs["filters"], get_list.call_args_list[1].kwargs["filters"])

	@patch("retailedge.cash_deposit_register._build_register_filters", return_value={"company": "Concepts", "retailedge_cashier": "cashier@example.com"})
	@patch("retailedge.cash_deposit_register._register_access_mode", return_value="native")
	@patch("retailedge.cash_deposit_register.frappe.get_list")
	def test_filter_choices_cannot_overwrite_cashier_scope(self, get_list, _access, _scope):
		get_list.return_value = [frappe._dict(retailedge_cashier="cashier@example.com")]
		self.assertEqual(
			search_cash_deposit_options(company="Concepts", kind="cashier", txt="other"),
			[{"value": "cashier@example.com", "label": "cashier@example.com"}],
		)
		self.assertEqual(get_list.call_args.kwargs["filters"]["retailedge_cashier"], "cashier@example.com")
		self.assertEqual(get_list.call_args.kwargs["or_filters"], [["retailedge_cashier", "like", "%other%"]])

	@patch("retailedge.cash_deposit_register._register_access_mode", return_value="")
	def test_register_navigation_hidden_without_authority(self, _access):
		self.assertFalse(_can_open_target({"target_type": "Page", "target": "cash-deposit-register"}))

	@patch("retailedge.cash_deposit_register._register_access_mode", return_value="own")
	@patch("retailedge.edgesuite_ui._target_exists_cached", return_value=True)
	@patch("retailedge.edgesuite_ui._can_open_page_cached", return_value=True)
	def test_role_exact_cashier_navigation_does_not_require_payment_entry_read(self, _page, _exists, _access):
		self.assertTrue(_can_open_target({"target_type": "Page", "target": "cash-deposit-register"}))

	def test_page_reuses_shared_controls_and_existing_review_workflow(self):
		root = Path(__file__).resolve().parents[1]
		panel = (root / "public/js/cash_deposit_register/CashDepositRegisterPanel.vue").read_text(encoding="utf-8")
		my_work = (root / "public/js/cashier_my_work/CashierMyWork.vue").read_text(encoding="utf-8")
		page = json.loads((root / "retailedge/page/cash_deposit_register/cash_deposit_register.json").read_text(encoding="utf-8"))
		self.assertIn("RetailEdgeCashier", {role["role"] for role in page["roles"]})
		for component in ("EdgeLinkField", "EdgeDropdown", "EdgeSmartDateRange", "EdgeInput", "StandardInternalTransferCompletionDialog"):
			self.assertIn(component, panel)
		self.assertIn('type: "GET"', panel)
		self.assertIn("version !== this.requestVersion", panel)
		self.assertIn('v-if="cashDepositItem"', my_work)
		self.assertIn('frappe.set_route("cash-deposit-register")', my_work)


	@patch("retailedge.cash_deposit_register.frappe.session")
	@patch("retailedge.cash_deposit_register.frappe.get_roles", return_value=["RetailEdgeCashier"])
	@patch("retailedge.cash_deposit_register.frappe.has_permission", side_effect=lambda doctype, *a, **kw: doctype != "Payment Entry")
	@patch("retailedge.cash_deposit_register.require_cash_custody_fields_installed")
	@patch("retailedge.cash_deposit_register._assert_read_permission")
	@patch("retailedge.cash_deposit_register._resolve_branch_condition", return_value=("retailedge_branch", "Abuja", {"restricted": True}))
	@patch("retailedge.cash_deposit_register.frappe.get_list", return_value=[frappe._dict(name="OPEN-1")])
	@patch("retailedge.cash_deposit_register.frappe.db.exists", return_value=True)
	@patch("retailedge.cash_deposit_register._own_deposit_actions", return_value={})
	@patch("retailedge.cash_deposit_register.frappe.get_all")
	def test_role_exact_cashier_read_projection_is_shift_bound(self, get_all, _actions, _doctype, get_list, branch, _company, _fields, _perm, _roles, session):
		session.user = "cashier@example.com"
		get_all.side_effect = [
			[frappe._dict(name="DEP-1", docstatus=0)],
			[frappe._dict(docstatus=0, currency="NGN", count=3, amount=6000)],
		]
		result = list_cash_deposits(company="Concepts", branch="Abuja", opening_shift="OPEN-1")
		self.assertFalse(result["native_review"])
		self.assertEqual(result["rows"][0]["name"], "DEP-1")
		self.assertEqual(result["totals"]["draft"][0]["amount"], 6000)
		self.assertEqual(get_list.call_args.args[0], "POS Opening Shift")
		self.assertEqual(get_list.call_args.kwargs["filters"]["user"], session.user)
		self.assertEqual(get_list.call_args.kwargs["filters"]["company"], "Concepts")
		for call in get_all.call_args_list:
			filters = call.kwargs["filters"]
			self.assertEqual(filters["retailedge_cashier"], session.user)
			self.assertEqual(filters["retailedge_branch"], "Abuja")
			self.assertEqual(filters["retailedge_pos_opening_shift"], ["in", ["OPEN-1"]])
			self.assertEqual(filters["payment_type"], "Internal Transfer")
			self.assertEqual(filters["retailedge_cash_custody_type"], "Cash Deposit")
		self.assertNotIn("modified", get_all.call_args_list[0].kwargs["fields"])
		with self.assertRaises(frappe.PermissionError):
			list_cash_deposits(company="Concepts", branch="Abuja", cashier="other@example.com")
		get_list.return_value = []
		get_all.reset_mock()
		result = list_cash_deposits(company="Concepts", branch="Abuja", opening_shift="OTHER")
		self.assertEqual(result["rows"], [])
		get_all.assert_not_called()


	def test_register_actions_only_allow_current_owned_editable_drafts(self):
		scope = {"company": "Co", "branch": "Abuja", "cashier": "cashier", "pos_opening_shift": "OPEN-1"}
		row = {
			"company": "Co", "retailedge_branch": "Abuja", "retailedge_cashier": "cashier",
			"retailedge_pos_opening_shift": "OPEN-1", "docstatus": 0,
		}
		rows = [
			{**row, "name": "ELIGIBLE"},
			{**row, "name": "REVIEWER-OWNED"},
			{**row, "name": "SUBMITTED", "docstatus": 1},
			{**row, "name": "OTHER-SHIFT", "retailedge_pos_opening_shift": "OPEN-2"},
			{**row, "name": "OTHER-BRANCH", "retailedge_branch": "Lagos"},
			{**row, "name": "OTHER-CASHIER", "retailedge_cashier": "other"},
		]
		with (
			patch("retailedge.cashier_deposit_draft.get_own_cash_deposit_capability", return_value={"available": True, "scope": scope}),
			patch("retailedge.cashier_deposit_draft._load_owned_draft", side_effect=[frappe._dict(name="ELIGIBLE"), frappe.PermissionError]) as load,
			patch("retailedge.cashier_deposit_draft._assert_draft_permission"),
		):
			result = _own_deposit_actions(rows, company="Co", branch="Abuja", cashier="", opening_shift="")
			self.assertEqual(result["scope"], scope)
			self.assertEqual(result["editable_deposits"], ["ELIGIBLE"])
			self.assertEqual(load.call_count, 2)
			self.assertEqual(_own_deposit_actions(rows, company="Co", branch="Lagos", cashier="", opening_shift=""), {})
			self.assertEqual(_own_deposit_actions(rows, company="Co", branch="Abuja", cashier="", opening_shift="OPEN-2"), {})
			self.assertEqual(load.call_count, 2)

	def test_no_register_creation_or_edit_when_scope_unavailable(self):
		with patch("retailedge.cashier_deposit_draft.get_own_cash_deposit_capability", return_value={"available": False, "scope": {}}):
			self.assertEqual(_own_deposit_actions([], company="Co", branch="", cashier="", opening_shift=""), {})

	def test_register_actions_reuse_governed_dialog_and_refresh_exact_shift(self):
		panel = (Path(__file__).resolve().parents[1] / "public/js/cash_deposit_register/CashDepositRegisterPanel.vue").read_text()
		for token in (
			"SimpleCashDepositDialog", "New Deposit", "Edit Draft", "canEditOwn(row)",
			"result.own_actions", "editable_deposits", ':expected-shift="ownDeposit.shift"',
			':draft-name="ownDeposit.name"', "@saved=\"refreshAfterDeposit\"",
			"opening_shift: target.shift", "this.load(1)",
		):
			self.assertIn(token, panel)

	def test_own_reader_rejects_unscoped_query(self):
		with self.assertRaises(frappe.PermissionError):
			_register_reader("own", {"company": "Concepts"})

	def test_register_table_keeps_business_values_readable(self):
		panel = (Path(__file__).resolve().parents[1] / "public/js/cash_deposit_register/CashDepositRegisterPanel.vue").read_text(encoding="utf-8")
		self.assertIn("EdgeStatusBadge", panel)
		self.assertIn("deposit-nowrap", panel)
		self.assertRegex(panel, r"\.deposit-nowrap[^\{]*\{[^}]*white-space:\s*nowrap")
		self.assertRegex(panel, r"\.deposit-amount\s*\{[^}]*text-align:\s*right")
		self.assertRegex(panel, r"\.deposit-table\s*\{[^}]*min-width:")
		self.assertIn("group.count === 1", panel)
		self.assertIn("v-if=\"nativeReview\" class=\"deposit-account\"", panel)
