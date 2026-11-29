from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from retailedge.cashier_deposit_scope import (
	_assert_shift_identity,
	_is_eligible_bank,
	_matches_bank_search,
)


class TestCashierDepositScope(unittest.TestCase):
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
