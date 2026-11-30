from __future__ import annotations

import unittest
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
