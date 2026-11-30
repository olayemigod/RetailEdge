from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from retailedge.cashier_deposit_draft import (
	_assert_no_duplicate,
	_deposit_values,
	create_own_cash_deposit_draft,
)


class TestCashierDepositDraft(unittest.TestCase):
	def test_create_rejects_changed_shift_before_lock_or_insert(self):
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value={"pos_opening_shift": "OPEN-1"}),
			patch("retailedge.cashier_deposit_draft._lock_shift") as lock,
			patch("retailedge.cashier_deposit_draft.frappe.new_doc") as new_doc,
			self.assertRaises(frappe.PermissionError),
		):
			create_own_cash_deposit_draft("OPEN-2", {})
		lock.assert_not_called()
		new_doc.assert_not_called()

	def test_active_workflow_blocks_cashier_exception(self):
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value={"pos_opening_shift": "OPEN-1"}),
			patch("retailedge.cashier_deposit_draft._lock_shift") as lock,
			patch("retailedge.cashier_deposit_draft._get_active_workflow", return_value={"name": "Approval"}),
			patch("retailedge.cashier_deposit_draft.frappe.new_doc") as new_doc,
			self.assertRaises(frappe.ValidationError),
		):
			create_own_cash_deposit_draft("OPEN-1", {"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "T1"})
		lock.assert_called_once()
		new_doc.assert_not_called()

	def test_native_draft_insert_is_the_only_mutation(self):
		scope = dict(company="Co", branch="Abuja", cashier="cashier", pos_profile="POS-1",
			pos_opening_shift="OPEN-1", currency="NGN")
		bank = dict(name="BANK-1", account="Bank GL")
		doc = SimpleNamespace(name="PE-1", docstatus=0, owner="cashier")
		doc.update = lambda values: doc.__dict__.update(values)
		doc.insert = Mock()
		doc.submit = Mock()
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._lock_shift") as lock,
			patch("retailedge.cashier_deposit_draft._get_active_workflow", return_value=None),
			patch("retailedge.cashier_deposit_draft.frappe.db.get_value", return_value=bank),
			patch("retailedge.cashier_deposit_draft._can_use_bank", return_value=True),
			patch("retailedge.cashier_deposit_draft.resolve_cash_payment_account", return_value={"payment_account": "Cash GL"}),
			patch("retailedge.cashier_deposit_draft._get_account", side_effect=[
				{"account_currency": "NGN", "account_type": "Cash"},
				{"account_currency": "NGN", "account_type": "Bank"},
			]),
			patch("retailedge.cashier_deposit_draft._assert_no_duplicate") as duplicate,
			patch("retailedge.cashier_deposit_draft.get_cash_custody_snapshot", return_value={
				"cash_sales_verified": True, "available_cash": 26000,
			}) as custody,
			patch("retailedge.cashier_deposit_draft._assert_draft_permission") as permission,
			patch("retailedge.cashier_deposit_draft.frappe.new_doc", return_value=doc),
		):
			result = create_own_cash_deposit_draft("OPEN-1", {
				"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "T1",
			})
		lock.assert_called_once_with(scope)
		duplicate.assert_called_once_with(scope, "BANK-1", "T1")
		self.assertTrue(custody.call_args.kwargs["for_spending_validation"])
		self.assertEqual(permission.call_count, 2)
		doc.insert.assert_called_once_with(ignore_permissions=True)
		doc.submit.assert_not_called()
		self.assertEqual(doc.paid_from, "Cash GL")
		self.assertEqual(doc.paid_to, "Bank GL")
		self.assertEqual(doc.retailedge_cashier, "cashier")
		self.assertEqual(doc.retailedge_pos_opening_shift, "OPEN-1")
		self.assertEqual(result["docstatus"], 0)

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
