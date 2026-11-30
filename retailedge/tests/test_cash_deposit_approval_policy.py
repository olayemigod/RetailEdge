from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from retailedge.cash_deposit_approval import (
	DIRECT_SUBMISSION,
	REQUIRE_APPROVAL,
	get_cash_deposit_approval,
	normalize_cash_deposit_approval,
	assert_direct_submission_allowed,
)


class TestCashDepositApprovalPolicy(unittest.TestCase):
	def test_native_self_submission_checks_approval_even_with_native_submit(self):
		from retailedge.cash_custody import validate_cash_deposit_before_submit

		doc = SimpleNamespace(
			doctype="Payment Entry", name="PE-1", company="Co", retailedge_branch="Abuja",
			retailedge_cashier="cashier", retailedge_pos_opening_shift="OPEN-1",
			retailedge_cash_custody_type="Cash Deposit", payment_type="Internal Transfer",
			paid_from="Cash GL", paid_to="Bank GL", paid_amount=2000, received_amount=2000,
		)
		with (
			patch.object(frappe, "session", SimpleNamespace(user="cashier")),
			patch("retailedge.cash_custody._validate_cash_custody_branch"),
			patch("retailedge.cash_custody.has_doctype", return_value=True),
			patch("retailedge.cash_custody.frappe.db.exists", return_value=True),
			patch("retailedge.cash_custody.frappe.db.sql", return_value=[{
				"company": "Co", "user": "cashier", "pos_profile": "POS-1", "status": "Open", "docstatus": 1,
			}]),
			patch("retailedge.cash_custody.resolve_cash_payment_account", return_value={"payment_account": "Cash GL"}),
			patch("retailedge.cash_custody._get_account"),
			patch("retailedge.cash_deposit_approval.assert_direct_submission_allowed", side_effect=frappe.PermissionError) as policy,
			patch("retailedge.cashier_deposit_draft.validate_own_cash_deposit_submission") as scoped,
			patch("retailedge.cash_custody.get_cash_custody_snapshot") as custody,
			self.assertRaises(frappe.PermissionError),
		):
			validate_cash_deposit_before_submit(doc)
		policy.assert_called_once()
		scoped.assert_not_called()
		custody.assert_not_called()

	def test_settings_and_dialog_use_same_policy_contract(self):
		root = Path(__file__).resolve().parents[1]
		import json
		schema = json.loads((root / "retailedge/doctype/retailedge_settings/retailedge_settings.json").read_text())
		field = next(row for row in schema["fields"] if row["fieldname"] == "cash_deposit_approval")
		self.assertEqual(field["default"], REQUIRE_APPROVAL)
		self.assertEqual(field["options"].splitlines(), [REQUIRE_APPROVAL, DIRECT_SUBMISSION])
		settings = (root / "retailedge/page/retail_settings/retail_settings.py").read_text()
		self.assertIn('"fields": ("cash_deposit_approval",)', settings)
		dialog = (root / "public/js/retailedge_business_hub/SimpleCashDepositDialog.vue").read_text()
		self.assertIn('v-if="canSubmitDirectly"', dialog)
		self.assertIn("this.formContext.can_submit === true", dialog)
		self.assertIn("OWN_SUBMIT_METHOD", dialog)

	def test_missing_or_unknown_setting_is_safe(self):
		for value in (None, "", "unknown", REQUIRE_APPROVAL):
			self.assertEqual(normalize_cash_deposit_approval(value), REQUIRE_APPROVAL)
		self.assertEqual(normalize_cash_deposit_approval(DIRECT_SUBMISSION), DIRECT_SUBMISSION)

	def test_pre_migration_metadata_defaults_to_approval(self):
		with patch("retailedge.cash_deposit_approval.frappe.get_meta") as meta:
			meta.return_value.has_field.return_value = False
			self.assertEqual(get_cash_deposit_approval(), REQUIRE_APPROVAL)

	def test_current_read_is_required_for_direct_submission(self):
		with patch("retailedge.cash_deposit_approval.frappe.db.sql", return_value=[(DIRECT_SUBMISSION,)]) as query:
			self.assertEqual(get_cash_deposit_approval(for_update=True), DIRECT_SUBMISSION)
		self.assertIn("FOR UPDATE", query.call_args.args[0])

	def test_direct_submission_denied_when_approval_required(self):
		with (
			patch("retailedge.cash_deposit_approval.get_cash_deposit_approval", return_value=REQUIRE_APPROVAL),
			self.assertRaises(frappe.PermissionError),
		):
			assert_direct_submission_allowed()

	def test_native_workflow_takes_precedence_over_direct_setting(self):
		with (
			patch("retailedge.cash_deposit_approval.get_cash_deposit_approval", return_value=DIRECT_SUBMISSION),
			patch("retailedge.cash_deposit_approval._get_active_workflow", return_value={"name": "Approval"}),
			self.assertRaises(frappe.PermissionError),
		):
			assert_direct_submission_allowed()

	def test_direct_mode_without_native_workflow_is_permitted_by_policy(self):
		with (
			patch("retailedge.cash_deposit_approval.get_cash_deposit_approval", return_value=DIRECT_SUBMISSION),
			patch("retailedge.cash_deposit_approval._get_active_workflow", return_value=None),
		):
			assert_direct_submission_allowed()


if __name__ == "__main__":
	unittest.main()
