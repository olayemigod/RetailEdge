from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from retailedge.cashier_deposit_draft import (
	_assert_no_duplicate,
	_assert_owned_draft,
	_assert_expected_modified,
	update_own_cash_deposit_draft,
	_deposit_values,
	get_own_cash_deposit_draft,
	get_own_cash_deposit_context,
	submit_own_cash_deposit,
	create_own_cash_deposit_draft,
)


class TestCashierDepositDraft(unittest.TestCase):
	def test_direct_submission_denied_before_draft_mutation(self):
		scope = {"pos_opening_shift": "OPEN-1", "cashier": "cashier"}
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._lock_shift") as lock,
			patch("retailedge.cashier_deposit_draft.assert_direct_submission_allowed", side_effect=frappe.PermissionError),
			patch("retailedge.cashier_deposit_draft._save_deposit") as save,
			self.assertRaises(frappe.PermissionError),
		):
			submit_own_cash_deposit("OPEN-1", {"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "T1"})
		lock.assert_called_once_with(scope)
		save.assert_not_called()

	def test_direct_submission_calls_native_submit_and_restores_permissions_flag(self):
		scope = {"pos_opening_shift": "OPEN-1", "cashier": "cashier"}
		payment = SimpleNamespace(name="PE-1", modified="new", docstatus=0, flags=SimpleNamespace(ignore_permissions=False))
		payment.submit = Mock(side_effect=lambda: setattr(payment, "docstatus", 1))
		payment.add_comment = Mock()
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._lock_shift"),
			patch("retailedge.cashier_deposit_draft.assert_direct_submission_allowed") as policy,
			patch("retailedge.cashier_deposit_draft._save_deposit", return_value={"name": "PE-1", "docstatus": 0}) as save,
			patch("retailedge.cashier_deposit_draft._load_owned_draft", return_value=payment),
			patch("retailedge.cashier_deposit_draft._assert_draft_permission") as permission,
		):
			result = submit_own_cash_deposit("OPEN-1", {"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "T1"})
		policy.assert_called_once()
		save.assert_called_once()
		permission.assert_called_once_with(payment, "cashier", "submit")
		payment.submit.assert_called_once()
		payment.add_comment.assert_called_once()
		self.assertFalse(payment.flags.ignore_permissions)
		self.assertEqual(result["docstatus"], 1)

	def test_own_context_returns_cash_policy_without_account_details(self):
		scope = dict(company="Co", branch="Abuja", cashier="cashier", pos_profile="POS-1",
			pos_opening_shift="OPEN-1", currency="NGN")
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._get_active_workflow", return_value=None),
			patch("retailedge.cashier_deposit_draft.get_cash_deposit_approval", return_value="Require Approval"),
			patch("retailedge.cashier_deposit_draft.get_cash_custody_snapshot", return_value={
				"opening_cash": 0, "cash_sales": 63000, "cashier_expenses": 35000,
				"submitted_deposits": 2000, "available_cash": 26000, "cash_sales_verified": True,
				"paid_from": "Private ledger",
			}),
		):
			result = get_own_cash_deposit_context()
		self.assertTrue(result["editable"])
		self.assertFalse(result["can_submit"])
		self.assertEqual(result["defaults"]["pos_opening_shift"], "OPEN-1")
		self.assertEqual(result["custody"]["available_cash"], 26000)
		self.assertNotIn("paid_from", result["custody"])

	def test_dialog_and_my_work_bind_own_shift_and_hide_native_fallback(self):
		root = Path(__file__).resolve().parents[1] / "public/js"
		dialog = (root / "retailedge_business_hub/SimpleCashDepositDialog.vue").read_text()
		work = (root / "cashier_my_work/CashierMyWork.vue").read_text()
		for token in (
			"OWN_CONTEXT_METHOD", "OWN_SEARCH_METHOD", "OWN_CREATE_METHOD", "OWN_UPDATE_METHOD",
			"OWN_RESUME_METHOD", "expected_shift: this.expectedShift",
			"expected_modified: this.modified", 'v-if="!ownShift"',
			"version !== this.contextVersion", "EdgeTextarea", "EdgeLinkField",
		):
			self.assertIn(token, dialog)
		for token in (
			'v-if="canDepositCash"', ':own-shift="true"', ':expected-shift="depositShift"',
			"get_own_cash_deposit_capability", "this.depositShift === this.shift.opening_shift",
			"this.depositScope.company === this.company", "this.depositScope.branch === this.branch",
			"depositSaved(result)", "this.load()",
		):
			self.assertIn(token, work)

	def test_edit_scope_requires_exact_owned_simple_draft(self):
		scope = dict(company="Co", branch="Abuja", cashier="cashier", pos_opening_shift="OPEN-1")
		doc = frappe._dict(
			company="Co", retailedge_branch="Abuja", owner="cashier",
			retailedge_cashier="cashier", retailedge_pos_opening_shift="OPEN-1",
			retailedge_cash_custody_type="Cash Deposit", payment_type="Internal Transfer",
			docstatus=0, paid_amount=2000, received_amount=2000,
		)
		_assert_owned_draft(doc, scope)
		for key, value in (
			("docstatus", 1), ("docstatus", 2), ("owner", "other"),
			("retailedge_cashier", "other"), ("company", "Other"),
			("retailedge_branch", "Lagos"), ("retailedge_pos_opening_shift", "OPEN-2"),
			("payment_type", "Receive"), ("retailedge_cash_custody_type", ""),
			("references", [{"name": "ref"}]), ("deductions", [{"name": "fee"}]),
		):
			with self.subTest(key=key), self.assertRaises(frappe.PermissionError):
				_assert_owned_draft(frappe._dict({**doc, key: value}), scope)

	def test_edit_requires_exact_modified_token(self):
		doc = frappe._dict(modified="2026-11-27 10:00:00.123456")
		_assert_expected_modified(doc, doc.modified)
		for token in ("", None, "2026-11-27 10:00:00"):
			with self.subTest(token=token), self.assertRaises(frappe.TimestampMismatchError):
				_assert_expected_modified(doc, token)

	def test_edit_cannot_reuse_a_reference_from_another_draft(self):
		scope = {"company": "Co", "pos_opening_shift": "OPEN-1"}
		with patch("retailedge.cashier_deposit_draft.frappe.db.sql", return_value=[{"name": "PE-2"}]) as query:
			with self.assertRaises(frappe.ValidationError):
				_assert_no_duplicate(scope, "BANK-1", "T1", exclude_name="PE-1")
		self.assertIn("name != %s", query.call_args.args[0])
		self.assertEqual(query.call_args.args[1], ("Co", "OPEN-1", "BANK-1", "T1", "PE-1"))

	def test_update_refuses_stale_draft_before_any_save(self):
		scope = {"pos_opening_shift": "OPEN-1", "cashier": "cashier"}
		doc = frappe._dict(modified="new")
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._lock_shift"),
			patch("retailedge.cashier_deposit_draft._get_active_workflow", return_value=None),
			patch("retailedge.cashier_deposit_draft._load_owned_draft", return_value=doc),
			patch("retailedge.cashier_deposit_draft._save_deposit") as save,
			self.assertRaises(frappe.TimestampMismatchError),
		):
			update_own_cash_deposit_draft("PE-1", "OPEN-1", "old", {})
		save.assert_not_called()

	def test_existing_posting_date_is_preserved(self):
		values = {"to_bank_account": "BANK-1", "amount": 2000, "reference_no": "T1"}
		details = _deposit_values(values, original_posting_date="2026-11-27")
		self.assertEqual(str(details["posting_date"]), "2026-11-27")
		with self.assertRaises(frappe.ValidationError):
			_deposit_values({**values, "posting_date": "2026-11-28"}, original_posting_date="2026-11-27")

	def test_resume_returns_business_fields_only(self):
		scope = {"pos_opening_shift": "OPEN-1", "cashier": "cashier"}
		doc = frappe._dict(
			name="PE-1", modified="version", bank_account="BANK-1", paid_amount=2000,
			posting_date="2026-11-27", reference_no="T1", reference_date="2026-11-27",
			custom_remarks=0, remarks="Generated internal remarks", paid_from="Cash GL",
		)
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._load_owned_draft", return_value=doc),
			patch("retailedge.cashier_deposit_draft._get_active_workflow", return_value={"name": "Approval"}),
		):
			result = get_own_cash_deposit_draft("PE-1")
		self.assertFalse(result["editable"])
		self.assertEqual(result["modified"], "version")
		self.assertEqual(result["values"], {
			"to_bank_account": "BANK-1", "amount": 2000, "posting_date": "2026-11-27",
			"reference_no": "T1", "reference_date": "2026-11-27", "remarks": "",
		})

	def test_update_saves_same_native_draft_without_insert_or_submit(self):
		scope = dict(company="Co", branch="Abuja", cashier="cashier", pos_profile="POS-1",
			pos_opening_shift="OPEN-1", currency="NGN")
		doc = frappe._dict(
			name="PE-1", modified="version", docstatus=0, owner="cashier", company="Co",
			retailedge_branch="Abuja", retailedge_cashier="cashier", retailedge_pos_opening_shift="OPEN-1",
			retailedge_cash_custody_type="Cash Deposit", payment_type="Internal Transfer",
			paid_from="Cash GL", paid_to="Old Bank", paid_amount=2000, received_amount=2000,
			posting_date="2026-11-27", save=Mock(), insert=Mock(), submit=Mock(),
		)
		with (
			patch("retailedge.cashier_deposit_draft._own_open_shift", return_value=scope),
			patch("retailedge.cashier_deposit_draft._lock_shift") as lock,
			patch("retailedge.cashier_deposit_draft._get_active_workflow", return_value=None),
			patch("retailedge.cashier_deposit_draft._load_owned_draft", return_value=doc) as load,
			patch("retailedge.cashier_deposit_draft.frappe.db.get_value", return_value={"name": "BANK-1", "account": "Bank GL"}),
			patch("retailedge.cashier_deposit_draft._can_use_bank", return_value=True),
			patch("retailedge.cashier_deposit_draft.resolve_cash_payment_account", return_value={"payment_account": "Cash GL"}),
			patch("retailedge.cashier_deposit_draft._get_account", side_effect=[
				{"account_currency": "NGN", "account_type": "Cash"},
				{"account_currency": "NGN", "account_type": "Bank"},
			]),
			patch("retailedge.cashier_deposit_draft._assert_no_duplicate") as duplicate,
			patch("retailedge.cashier_deposit_draft.get_cash_custody_snapshot", return_value={
				"cash_sales_verified": True, "available_cash": 26000,
			}),
			patch("retailedge.cashier_deposit_draft._assert_draft_permission"),
			patch("retailedge.cashier_deposit_draft.frappe.new_doc") as new_doc,
		):
			result = update_own_cash_deposit_draft("PE-1", "OPEN-1", "version", {
				"to_bank_account": "BANK-1", "amount": 2500, "reference_no": "T1",
			})
		lock.assert_called_once_with(scope)
		load.assert_called_once_with("PE-1", scope, for_update=True)
		duplicate.assert_called_once_with(scope, "BANK-1", "T1", exclude_name="PE-1")
		doc.save.assert_called_once_with(ignore_permissions=True)
		doc.insert.assert_not_called()
		doc.submit.assert_not_called()
		new_doc.assert_not_called()
		self.assertEqual(result["name"], "PE-1")
		self.assertEqual(doc.paid_amount, 2500)
		self.assertEqual(doc.received_amount, 2500)
		self.assertEqual(str(doc.posting_date), "2026-11-27")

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
