from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge.cashier_deposit_draft import (
	_assert_no_duplicate,
	_deposit_values,
)


class TestCashierDepositDraft(unittest.TestCase):
	def test_allowlist_rejects_accounting_and_attribution_overrides(self):
		values = {"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "TELLER-1"}
		self.assertEqual(_deposit_values(values)["amount"], 2000)
		for key in ("company", "branch", "cashier", "paid_from", "docstatus", "payment_type", "references"):
			with self.subTest(key=key), self.assertRaises(frappe.ValidationError):
				_deposit_values({**values, key: "tampered"})

	def test_invalid_amounts_and_empty_reference_are_rejected(self):
		values = {"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "TELLER-1"}
		for amount in (0, -1, "NaN", "Infinity", "bad"):
			with self.subTest(amount=amount), self.assertRaises(frappe.ValidationError):
				_deposit_values({**values, "amount": amount})
		with self.assertRaises(frappe.ValidationError):
			_deposit_values({**values, "reference_no": " "})

	def test_existing_draft_or_submitted_reference_is_rejected_under_shift_lock(self):
		scope = {"company": "Co", "pos_opening_shift": "OPEN-1", "cashier": "cashier"}
		with patch("retailedge.cashier_deposit_draft.frappe.db.sql", return_value=[{"name": "PE-1"}]) as query:
			with self.assertRaises(frappe.ValidationError):
				_assert_no_duplicate(scope, "BANK-1", "TELLER-1")
		self.assertIn("FOR UPDATE", query.call_args.args[0])
		self.assertIn("docstatus IN (0, 1)", query.call_args.args[0])
		self.assertEqual(query.call_args.args[1], ("Co", "OPEN-1", "BANK-1", "TELLER-1"))


if __name__ == "__main__":
	unittest.main()
