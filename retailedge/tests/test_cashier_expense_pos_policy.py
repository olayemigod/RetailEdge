from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from retailedge.pos_cashier_expense import (
	apply_retailedge_cashier_expenses_to_closing_data,
	apply_retailedge_cashier_expenses_to_closing_shift,
)

APP_ROOT = Path(__file__).resolve().parents[1]


class TestCashierExpensePOSPolicyContract(unittest.TestCase):
	def read(self, relative: str) -> str:
		return (APP_ROOT / relative).read_text(encoding="utf-8")

	def test_settings_default_to_controlled_and_expose_pos_governance(self):
		doc = json.loads(
			self.read("retailedge/doctype/retailedge_settings/retailedge_settings.json")
		)
		fields = {row["fieldname"]: row for row in doc["fields"]}
		self.assertEqual(fields["cashier_expense_posting_mode"]["default"], "Controlled Posting")
		self.assertEqual(
			fields["cashier_expense_posting_mode"]["options"],
			"Controlled Posting\nDirect Posting",
		)
		self.assertEqual(fields["enable_cashier_expense_pos_integration"]["default"], "0")
		self.assertEqual(fields["show_cashier_expense_in_pos"]["default"], "1")
		self.assertEqual(fields["include_cashier_expenses_in_pos_closing"]["default"], "1")

	def test_cashier_expense_separates_cash_and_accounting_state(self):
		doc = json.loads(
			self.read(
				"retailedge/doctype/retailedge_cashier_expense/retailedge_cashier_expense.json"
			)
		)
		fields = {row["fieldname"]: row for row in doc["fields"]}
		self.assertEqual(fields["cash_movement_status"]["default"], "Not Disbursed")
		self.assertIn("Disbursed", fields["cash_movement_status"]["options"])
		self.assertEqual(fields["cash_source"]["default"], "POS Till")
		self.assertTrue(fields["client_request_id"]["unique"])
		self.assertIn("posting_mode_applied", fields)

	def test_pos_adapter_is_idempotent_and_does_not_trust_client_scope(self):
		source = self.read("pos_cashier_expense.py")
		for contract in (
			'client_request_id = str(values.get("client_request_id")',
			"_get_existing_pos_expense(client_request_id)",
			'doc.entry_source = POS_SOURCE',
			'doc.cash_source = POS_CASH_SOURCE',
			'doc.cash_movement_status = "Disbursed"',
			"doc.submit()",
			"_assert_requested_context_matches(",
		"get_current_cashier_context(user=frappe.session.user)",
		"include_cashier_expenses_in_pos_closing",
			'precision = frappe.get_cached_value("System Settings", None, "currency_precision") or 3',
			'"retailedge_cash_deposit_total"',
			"get_submitted_cash_deposits(",
			"cash_row.expected_amount = flt(base_expected - current_total - deposit_total, precision)",
		):
			self.assertIn(contract, source)
		for forbidden in (
			"doc.company =",
			"doc.branch =",
			"doc.cashier =",
			"doc.pos_profile =",
			"doc.payment_account =",
			"doc.expense_account =",
			"ignore_permissions=True",
			"frappe.db.commit()",
		):
			self.assertNotIn(forbidden, source)

	def test_accounting_posting_is_permission_aware_and_single_entry(self):
		source = self.read("cashier_expense_accounting.py")
		for contract in (
			'POSTING_DOCUMENT_TYPE = "Journal Entry"',
			'frappe.has_permission(POSTING_DOCUMENT_TYPE, "read")',
			'frappe.has_permission(POSTING_DOCUMENT_TYPE, "create")',
			'frappe.has_permission(POSTING_DOCUMENT_TYPE, "submit")',
			"get_effective_cashier_expense_posting_roles",
			"journal.insert()",
			'journal.has_permission("submit")',
			"journal.submit()",
			'"posting_reference": journal.name',
			'"ledger_status": "Posted"',
			'SELECT name FROM `tabRetailEdge Cashier Expense`',
		):
			self.assertIn(contract, source)
		self.assertNotIn("ignore_permissions=True", source)
		self.assertNotIn("frappe.db.commit()", source)

	def test_pos_closing_hook_and_custom_fields_are_registered(self):
		hooks = self.read("hooks.py")
		self.assertIn(
			"retailedge.pos_cashier_expense.apply_retailedge_cashier_expenses_to_closing_shift",
			hooks,
		)
		self.assertIn(
			"retailedge.pos_cashier_expense.ensure_pos_closing_cashier_expense_custom_fields",
			hooks,
		)

	def test_posnext_closing_preview_override_is_registered(self):
		hooks = self.read("hooks.py")
		self.assertIn(
			'"pos_next.api.shifts.get_closing_shift_data": '
			'"retailedge.pos_cashier_expense.get_posnext_closing_shift_data_with_cashier_expenses"',
			hooks,
		)

	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary", return_value={"total": 0, "count": 0})
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row_from_rows")
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_posnext_closing_preview_reduces_expected_cash_idempotently(
		self,
		mock_meta,
		mock_settings,
		mock_summary,
		mock_cash_row,
		mock_deposits,
	):
		mock_meta.return_value.has_field.return_value = True
		mock_settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=1,
			include_cashier_expenses_in_pos_closing=1,
		)
		mock_summary.return_value = {
			"total": 150,
			"count": 2,
			"pending_review": 50,
			"pending_ledger": 0,
			"posted": 100,
			"rejected": 0,
		}
		row = {"mode_of_payment": "Cash", "expected_amount": 1100, "closing_amount": None}
		mock_cash_row.return_value = row
		payload = {
			"pos_opening_shift": "OPEN-1",
			"pos_profile": "POS-1",
			"payment_reconciliation": [row],
			"retailedge_cashier_expense_total": 0,
		}

		result = apply_retailedge_cashier_expenses_to_closing_data(
			payload,
			opening_shift="OPEN-1",
		)
		self.assertIs(result, payload)
		self.assertEqual(row["expected_amount"], 950)
		self.assertEqual(payload["retailedge_cashier_expense_total"], 150)
		self.assertEqual(payload["retailedge_cashier_expense_count"], 2)

		apply_retailedge_cashier_expenses_to_closing_data(
			payload,
			opening_shift="OPEN-1",
		)
		self.assertEqual(row["expected_amount"], 950)

	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary", return_value={"total": 0, "count": 0})
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row")
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_closing_adjustment_is_repeat_save_idempotent(
		self,
		mock_meta,
		mock_settings,
		mock_summary,
		mock_cash_row,
		mock_deposits,
	):
		mock_meta.return_value.has_field.return_value = True
		mock_settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=1,
			include_cashier_expenses_in_pos_closing=1,
		)
		mock_summary.return_value = {
			"total": 150,
			"count": 2,
			"pending_review": 50,
			"pending_ledger": 0,
			"posted": 100,
			"rejected": 0,
		}
		row = frappe._dict(expected_amount=1100, closing_amount=1050)
		mock_cash_row.return_value = row
		doc = SimpleNamespace(
			doctype="POS Closing Shift",
			pos_opening_shift="OPEN-1",
			pos_profile="POS-1",
			retailedge_cashier_expense_total=100,
			retailedge_cashier_expense_count=1,
			retailedge_cashier_expense_note="old",
		)

		apply_retailedge_cashier_expenses_to_closing_shift(doc)
		self.assertEqual(row.expected_amount, 1050)
		self.assertEqual(row.difference, 0)
		self.assertEqual(doc.retailedge_cashier_expense_total, 150)

		apply_retailedge_cashier_expenses_to_closing_shift(doc)
		self.assertEqual(row.expected_amount, 1050)
		self.assertEqual(row.difference, 0)


	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary", return_value={"total": 0, "count": 0})
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row_from_rows", return_value=None)
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary", return_value={"total": 1000, "count": 1})
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_preview_rejects_till_expenses_when_cash_reconciliation_row_is_missing(
		self, meta, settings, _summary, _cash_row, _deposit_summary
	):
		meta.return_value.has_field.return_value = True
		settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=1,
			include_cashier_expenses_in_pos_closing=1,
		)
		payload = {
			"pos_opening_shift": "OPEN-NO-CASH",
			"pos_profile": "POS-1",
			"payment_reconciliation": [],
			"retailedge_cashier_expense_total": 0,
			"retailedge_cash_deposit_total": 0,
		}
		with self.assertRaises(frappe.ValidationError):
			apply_retailedge_cashier_expenses_to_closing_data(payload)

	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary", return_value={"total": 0, "count": 0})
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row", return_value=None)
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary", return_value={"total": 1000, "count": 1})
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_native_close_rejects_till_expenses_when_cash_reconciliation_row_is_missing(
		self, meta, settings, _summary, _cash_row, _deposit_summary
	):
		meta.return_value.has_field.return_value = True
		settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=1,
			include_cashier_expenses_in_pos_closing=1,
		)
		doc = SimpleNamespace(
			doctype="POS Closing Shift", pos_opening_shift="OPEN-NO-CASH",
			pos_profile="POS-1", retailedge_cashier_expense_total=0,
			retailedge_cash_deposit_total=0,
		)
		with self.assertRaises(frappe.ValidationError):
			apply_retailedge_cashier_expenses_to_closing_shift(doc)

	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary")
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row_from_rows")
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_preview_reconciles_submitted_deposit_and_expense_once(
		self, meta, settings, expense_summary, cash_row, deposit_summary
	):
		meta.return_value.has_field.return_value = True
		settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=1,
			include_cashier_expenses_in_pos_closing=1,
		)
		expense_summary.return_value = {"total": 1000, "count": 1}
		deposit_summary.return_value = {"total": 2000, "count": 1}
		row = {"mode_of_payment": "Cash", "expected_amount": 13000, "closing_amount": 10000}
		cash_row.return_value = row
		payload = {
			"pos_opening_shift": "POSA-OS-26-0000009", "pos_profile": "POS-1",
			"payment_reconciliation": [row],
			"retailedge_cashier_expense_total": 0, "retailedge_cash_deposit_total": 0,
		}
		for _ in range(3):
			apply_retailedge_cashier_expenses_to_closing_data(payload)
			self.assertEqual(row["expected_amount"], 10000)
			self.assertEqual(row["difference"], 0)
		self.assertEqual(payload["retailedge_cash_deposit_count"], 1)
		self.assertEqual(payload["retailedge_cash_deposit_total"], 2000)
		deposit_summary.assert_called_with("POSA-OS-26-0000009")

	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary")
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row")
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_native_closing_validation_reconciles_deposit_once(
		self, meta, settings, expense_summary, cash_row, deposit_summary
	):
		meta.return_value.has_field.return_value = True
		settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=1,
			include_cashier_expenses_in_pos_closing=1,
		)
		expense_summary.return_value = {"total": 1000, "count": 1}
		deposit_summary.return_value = {"total": 2000, "count": 1}
		row = frappe._dict(expected_amount=13000, closing_amount=10000)
		cash_row.return_value = row
		doc = SimpleNamespace(
			doctype="POS Closing Shift", pos_opening_shift="POSA-OS-26-0000009",
			pos_profile="POS-1", retailedge_cashier_expense_total=0,
			retailedge_cash_deposit_total=0,
		)
		for _ in range(3):
			apply_retailedge_cashier_expenses_to_closing_shift(doc)
			self.assertEqual(row.expected_amount, 10000)
			self.assertEqual(row.difference, 0)
		self.assertEqual(doc.retailedge_cash_deposit_total, 2000)

	@patch("retailedge.pos_cashier_expense.get_submitted_cash_deposits")
	@patch("retailedge.pos_cashier_expense.frappe.db.get_value")
	def test_submitted_deposits_are_exact_shift_company_cashier_scoped(self, get_value, deposits):
		from retailedge.pos_cashier_expense import _get_submitted_shift_deposit_summary
		get_value.return_value = {"company": "RetailEdge Upgrade CI", "user": "browser-cashier@example.com"}
		deposits.return_value = [{"paid_amount": 2000}]
		result = _get_submitted_shift_deposit_summary("POSA-OS-26-0000009")
		self.assertEqual(result, {"total": 2000, "count": 1})
		deposits.assert_called_once_with(
			opening_shift="POSA-OS-26-0000009",
			company="RetailEdge Upgrade CI",
			cashier="browser-cashier@example.com",
		)


	@patch("retailedge.pos_cashier_expense.frappe.get_cached_value", return_value=3)
	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary", return_value={"total": 1, "count": 1})
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row")
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row_from_rows")
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_preview_deposits_match_validation_when_expense_integration_is_disabled(
		self, meta, settings, expenses, preview_cash_row, native_cash_row, deposits, _precision
	):
		meta.return_value.has_field.return_value = True
		for flags in ((1, 0, 0), (0, 1, 1), (1, 0, 1), (1, 1, 0)):
			with self.subTest(expense_settings=flags):
				settings.return_value = SimpleNamespace(
					enable_cashier_expense_workflow=flags[0],
					enable_cashier_expense_pos_integration=flags[1],
					include_cashier_expenses_in_pos_closing=flags[2],
				)
				row = {"mode_of_payment": "Cash", "expected_amount": 10, "closing_amount": 9}
				bank = {"mode_of_payment": "Bank", "expected_amount": 0, "closing_amount": 0}
				preview_cash_row.return_value = row
				payload = {
					"pos_opening_shift": "OPEN-1",
					"pos_profile": "POS-1",
					"payment_reconciliation": [row, bank],
					"retailedge_cashier_expense_total": 0,
					"retailedge_cash_deposit_total": 0,
				}
				native_row = frappe._dict(expected_amount=10, closing_amount=9)
				native_cash_row.return_value = native_row
				doc = SimpleNamespace(
					doctype="POS Closing Shift",
					pos_opening_shift="OPEN-1",
					pos_profile="POS-1",
					retailedge_cashier_expense_total=0,
					retailedge_cash_deposit_total=0,
				)
				for _ in range(2):
					apply_retailedge_cashier_expenses_to_closing_data(payload)
					apply_retailedge_cashier_expenses_to_closing_shift(doc)
					self.assertEqual(row["expected_amount"], 9)
					self.assertEqual(row["expected_amount"], native_row.expected_amount)
					self.assertEqual(row["difference"], 0)
					self.assertEqual(native_row.difference, 0)
					self.assertEqual(payload["retailedge_cash_deposit_total"], 1)
					self.assertEqual(doc.retailedge_cash_deposit_total, 1)
					self.assertEqual(payload["retailedge_cash_deposit_count"], 1)
					self.assertEqual(payload["retailedge_cashier_expense_total"], 0)
					self.assertEqual(bank["expected_amount"], 0)
		expenses.assert_not_called()
		deposits.assert_called_with("OPEN-1")

	@patch("retailedge.pos_cashier_expense.frappe.get_cached_value", return_value=3)
	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary")
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row_from_rows")
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_preview_restores_previous_expense_adjustment_when_disabled(
		self, meta, settings, expenses, cash_row, deposits, _precision
	):
		meta.return_value.has_field.return_value = True
		settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=0,
			include_cashier_expenses_in_pos_closing=0,
		)
		deposits.return_value = {"total": 1, "count": 1}
		row = {"mode_of_payment": "Cash", "expected_amount": 7, "closing_amount": 9}
		cash_row.return_value = row
		payload = {
			"pos_opening_shift": "OPEN-1",
			"pos_profile": "POS-1",
			"payment_reconciliation": [row],
			"retailedge_cashier_expense_total": 2,
			"retailedge_cash_deposit_total": 1,
		}
		for _ in range(2):
			apply_retailedge_cashier_expenses_to_closing_data(payload)
			self.assertEqual(row["expected_amount"], 9)
			self.assertEqual(payload["retailedge_cashier_expense_total"], 0)
			self.assertEqual(payload["retailedge_cash_deposit_total"], 1)

		deposits.return_value = {"total": 0, "count": 0}
		for _ in range(2):
			apply_retailedge_cashier_expenses_to_closing_data(payload)
			self.assertEqual(row["expected_amount"], 10)
			self.assertEqual(payload["retailedge_cash_deposit_total"], 0)
			self.assertEqual(payload["retailedge_cash_deposit_count"], 0)
		expenses.assert_not_called()

	@patch("retailedge.pos_cashier_expense._get_submitted_shift_deposit_summary", return_value={"total": 1, "count": 1})
	@patch("retailedge.pos_cashier_expense._find_cash_reconciliation_row_from_rows", return_value=None)
	@patch("retailedge.pos_cashier_expense._build_pos_closing_cashier_expense_summary")
	@patch("retailedge.pos_cashier_expense.get_retailedge_settings")
	@patch("retailedge.pos_cashier_expense.frappe.get_meta")
	def test_preview_rejects_deposit_without_cash_row_when_expenses_disabled(
		self, meta, settings, expenses, _cash_row, _deposits
	):
		meta.return_value.has_field.return_value = True
		settings.return_value = SimpleNamespace(
			enable_cashier_expense_workflow=1,
			enable_cashier_expense_pos_integration=0,
			include_cashier_expenses_in_pos_closing=0,
		)
		payload = {
			"pos_opening_shift": "OPEN-1",
			"pos_profile": "POS-1",
			"payment_reconciliation": [],
		}
		with self.assertRaises(frappe.ValidationError):
			apply_retailedge_cashier_expenses_to_closing_data(payload)
		expenses.assert_not_called()


if __name__ == "__main__":
	unittest.main()
