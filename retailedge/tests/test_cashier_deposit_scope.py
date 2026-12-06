from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from retailedge.cashier_deposit_scope import (
	_assert_shift_identity,
	_can_use_bank,
	_own_open_shift,
	search_own_cash_deposit_banks,
	_is_eligible_bank,
	_matches_bank_search,
)


class TestCashierDepositScope(unittest.TestCase):
	def test_non_cashier_cannot_read_scope(self):
		with (
			patch.object(frappe, "session", SimpleNamespace(user="other")),
			patch("retailedge.cashier_deposit_scope.frappe.get_roles", return_value=["Desk User"]),
			patch("retailedge.cashier_deposit_scope.frappe.get_list") as query,
			self.assertRaises(frappe.PermissionError),
		):
			_own_open_shift()
		query.assert_not_called()

	def test_ambiguous_open_shifts_fail_closed(self):
		with (
			patch.object(frappe, "session", SimpleNamespace(user="cashier")),
			patch("retailedge.cashier_deposit_scope.frappe.get_roles", return_value=["RetailEdgeCashier"]),
			patch("retailedge.cashier_deposit_scope.require_cash_custody_fields_installed"),
			patch("retailedge.cashier_deposit_scope.frappe.get_list", return_value=[{}, {}]) as query,
			self.assertRaises(frappe.PermissionError),
		):
			_own_open_shift()
		self.assertEqual(query.call_args.kwargs["filters"], {"user": "cashier", "docstatus": 1, "status": "Open"})

	def test_own_shift_uses_supported_native_permission_signature(self):
		shift = dict(name="OPEN-1", company="Co", user="cashier", pos_profile="POS-1",
			status="Open", docstatus=1)
		context = dict(linked_pos_opening_shift="OPEN-1", company="Co", pos_profile="POS-1",
			branch="Abuja", payment_account="Cash GL")
		with (
			patch.object(frappe, "session", SimpleNamespace(user="cashier")),
			patch("retailedge.cashier_deposit_scope.frappe.get_roles", return_value=["RetailEdgeCashier"]),
			patch("retailedge.cashier_deposit_scope.require_cash_custody_fields_installed"),
			patch("retailedge.cashier_deposit_scope.frappe.get_list", return_value=[shift]),
			patch("retailedge.cashier_deposit_scope.frappe.has_permission", autospec=True, return_value=True) as native,
			patch("retailedge.cashier_deposit_scope.get_current_cashier_context", return_value=context),
			patch("retailedge.cashier_deposit_scope.resolve_branch_from_opening_shift", return_value={"branch": "Abuja", "company": "Co"}),
			patch("retailedge.cashier_deposit_scope.resolve_operational_branch", return_value={"branch": "Abuja"}),
			patch("retailedge.cashier_deposit_scope.frappe.db.get_value", return_value="NGN"),
			patch("retailedge.cashier_deposit_scope._get_account", return_value={"account_currency": "NGN"}),
		):
			self.assertEqual(_own_open_shift()["pos_opening_shift"], "OPEN-1")
			native.assert_called_once_with("Company", "read", doc="Co", throw=False)
			native.return_value = False
			with self.assertRaises(frappe.PermissionError):
				_own_open_shift()

	def test_eligible_bank_checks_native_select_then_read_with_supported_signature(self):
		bank = dict(name="BANK-1", company="Co", is_company_account=1,
			disabled=0, account="Bank GL", retailedge_branch="Abuja")
		ledger = dict(company="Co", is_group=0, disabled=0, account_type="Bank", account_currency="NGN")
		scope = dict(cashier="cashier", company="Co", branch="Abuja", currency="NGN")
		with (
			patch("retailedge.cashier_deposit_scope.frappe.get_doc"),
			patch("retailedge.cashier_deposit_scope.has_user_permission", return_value=True),
			patch("retailedge.cashier_deposit_scope.has_controller_permissions", return_value=True),
			patch("retailedge.cashier_deposit_scope.get_user_permissions", return_value={}),
			patch("retailedge.cashier_deposit_scope.frappe.has_permission", autospec=True) as native,
			patch("retailedge.cashier_deposit_scope.has_field", return_value=True),
			patch("retailedge.cashier_deposit_scope.frappe.db.get_value", return_value=ledger),
		):
			for select, read, expected in ((True, False, True), (False, True, True), (False, False, False)):
				with self.subTest(select=select, read=read):
					native.reset_mock()
					native.side_effect = [select, read]
					self.assertEqual(_can_use_bank(bank, scope), expected)
					native.assert_any_call("Account", "select", doc="Bank GL", throw=False)
					if not select:
						native.assert_any_call("Account", "read", doc="Bank GL", throw=False)

	def test_bank_restricted_by_payment_entry_user_permission_is_not_exposed(self):
		bank = dict(name="BANK-1", account="Bank GL")
		scope = dict(cashier="cashier", company="Co", branch="Abuja", currency="NGN")
		with (
			patch("retailedge.cashier_deposit_scope.frappe.get_doc"),
			patch("retailedge.cashier_deposit_scope.has_user_permission", return_value=True),
			patch("retailedge.cashier_deposit_scope.has_controller_permissions", return_value=True),
			patch("retailedge.cashier_deposit_scope.get_user_permissions", return_value={
				"Bank Account": [{"doc": "BANK-2", "applicable_for": "Payment Entry"}],
			}),
			patch("retailedge.cashier_deposit_scope.frappe.has_permission") as native,
		):
			self.assertFalse(_can_use_bank(bank, scope))
		native.assert_not_called()

	def test_search_returns_only_minimal_options_and_filters_before_limit(self):
		scope = dict(cashier="cashier", company="Co", branch="Abuja", currency="NGN")
		rows = [
			dict(name="FOREIGN", retailedge_branch="Lagos", account_name="Bank"),
			dict(name="DENIED", retailedge_branch="Abuja", account_name="Bank"),
			dict(name="ALLOWED", retailedge_branch="Abuja", account_name="Bank", bank="Bank",
				account="Sensitive GL", bank_account_no="1234567890"),
		]
		with (
			patch("retailedge.cashier_deposit_scope._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_scope.has_field", return_value=True),
			patch("retailedge.cashier_deposit_scope.frappe.get_all", return_value=rows) as query,
			patch("retailedge.cashier_deposit_scope._can_use_bank", side_effect=[False, True]),
		):
			result = search_own_cash_deposit_banks(limit=1)
		self.assertEqual(result, [{"value": "ALLOWED", "label": "Bank", "description": "Bank · Abuja"}])
		self.assertEqual(query.call_args.kwargs["filters"]["company"], "Co")

	def test_shift_identity_requires_exact_submitted_open_owned_shift(self):
		shift = dict(name="OPEN-1", company="Co", user="cashier", pos_profile="POS-1",
			status="Open", docstatus=1)
		context = dict(linked_pos_opening_shift="OPEN-1", company="Co", pos_profile="POS-1")
		self.assertIsNone(_assert_shift_identity(shift, context, "cashier"))
		for key, value in (
			("name", "OPEN-2"), ("company", "Other"), ("user", "other"),
			("pos_profile", "POS-2"), ("status", "Closed"), ("docstatus", 0),
		):
			with self.subTest(key=key), self.assertRaises(frappe.PermissionError):
				_assert_shift_identity({**shift, key: value}, context, "cashier")

	def test_bank_requires_exact_company_branch_and_currency(self):
		bank = dict(name="BANK-1", company="Co", is_company_account=1,
			disabled=0, account="Bank GL", retailedge_branch="Abuja")
		ledger = dict(company="Co", is_group=0, disabled=0, account_type="Bank", account_currency="NGN")
		self.assertTrue(_is_eligible_bank(bank, ledger, "Co", "Abuja", "NGN"))
		self.assertTrue(_is_eligible_bank({**bank, "retailedge_branch": ""}, ledger, "Co", "Abuja", "NGN"))
		for key, value in (
			("company", "Other"), ("retailedge_branch", "Lagos"),
			("disabled", 1), ("is_company_account", 0), ("account", ""),
		):
			with self.subTest(key=key):
				self.assertFalse(_is_eligible_bank({**bank, key: value}, ledger, "Co", "Abuja", "NGN"))
		for key, value in (
			("company", "Other"), ("account_type", "Cash"), ("is_group", 1),
			("disabled", 1), ("account_currency", "USD"),
		):
			with self.subTest(key=key):
				self.assertFalse(_is_eligible_bank(bank, {**ledger, key: value}, "Co", "Abuja", "NGN"))

	def test_search_does_not_use_bank_numbers_or_ledger_names(self):
		row = dict(name="BANK-1", account_name="Moniepoint Abuja", bank="Moniepoint",
			bank_account_no="1234567890", account="Hidden ledger", retailedge_branch="Abuja")
		self.assertTrue(_matches_bank_search(row, "moniepoint abuja"))
		self.assertFalse(_matches_bank_search(row, "1234567890"))
		self.assertFalse(_matches_bank_search(row, "hidden ledger"))


if __name__ == "__main__":
	unittest.main()
