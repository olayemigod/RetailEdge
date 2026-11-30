"""Cashier-only draft creation; no submission or generic accounting permission."""
from __future__ import annotations

from math import isfinite

import frappe
from frappe import _
from frappe.permissions import has_controller_permissions, has_user_permission
from frappe.utils import cint, flt, getdate, nowdate

from retailedge.bank_account_policy import BANK_ACCOUNT_DOCTYPE, BRANCH_FIELD
from retailedge.cash_custody import (
	CASH_DEPOSIT_TYPE,
	PAYMENT_ENTRY_DOCTYPE,
	_coerce_values,
	_get_account,
	get_cash_custody_snapshot,
)
from retailedge.cashier_context import resolve_cash_payment_account
from retailedge.cashier_deposit_scope import (
	_assert_shift_identity,
	_can_use_bank,
	_own_open_shift,
)
from retailedge.workflow_readiness import _get_active_workflow

INPUT_FIELDS = {"to_bank_account", "amount", "reference_no", "reference_date", "posting_date", "remarks"}


def _deposit_values(values):
	values = _coerce_values(values)
	if set(values) - INPUT_FIELDS:
		frappe.throw(_("Only deposit details may be entered. Shift and accounting fields are set automatically."))
	try:
		amount = float(values.get("amount"))
	except (TypeError, ValueError, OverflowError):
		frappe.throw(_("Enter a valid deposit amount."))
	if not isfinite(amount) or amount <= 0:
		frappe.throw(_("Deposit amount must be greater than zero."))
	bank = str(values.get("to_bank_account") or "").strip()
	reference = str(values.get("reference_no") or "").strip()
	if not bank or not reference:
		frappe.throw(_("Bank Account and Deposit Reference are required."))
	if len(bank) > 140 or len(reference) > 140:
		frappe.throw(_("Bank Account and Deposit Reference must not exceed 140 characters."))
	posting_date = getdate(values.get("posting_date") or nowdate())
	reference_date = getdate(values.get("reference_date") or posting_date)
	if posting_date != getdate(nowdate()) or reference_date > posting_date:
		frappe.throw(_("Use today's posting date and a deposit reference date no later than today."))
	return {
		"to_bank_account": bank,
		"amount": amount,
		"reference_no": reference,
		"posting_date": posting_date,
		"reference_date": reference_date,
		"remarks": str(values.get("remarks") or "").strip(),
	}


def _lock_shift(scope):
	rows = frappe.db.sql(
		"SELECT name, company, user, pos_profile, status, docstatus "
		"FROM `tabPOS Opening Shift` WHERE name = %s FOR UPDATE",
		(scope["pos_opening_shift"],),
		as_dict=True,
	)
	if len(rows) != 1:
		frappe.throw(_("Your open POS shift is unavailable."), frappe.PermissionError)
	_assert_shift_identity(
		rows[0],
		{
			"linked_pos_opening_shift": scope["pos_opening_shift"],
			"company": scope["company"],
			"pos_profile": scope["pos_profile"],
		},
		scope["cashier"],
	)


def _assert_no_duplicate(scope, bank, reference):
	# This check is serialized by the exact opening-shift lock. A repeated
	# request with the same destination and teller reference must not create
	# another draft, including when the previous HTTP response was lost.
	rows = frappe.db.sql(
		"""SELECT name FROM `tabPayment Entry`
		WHERE company = %s AND retailedge_pos_opening_shift = %s
		AND retailedge_cash_custody_type = 'Cash Deposit'
		AND payment_type = 'Internal Transfer'
		AND bank_account = %s AND reference_no = %s AND docstatus IN (0, 1)
		FOR UPDATE""",
		(scope["company"], scope["pos_opening_shift"], bank, reference),
		as_dict=True,
	)
	if rows:
		frappe.throw(_("A deposit with this bank and reference already exists for your shift. Check Cash Deposits before trying again."))


def _assert_draft_permission(doc, user):
	# Only the missing native role-level create permission is intentionally
	# substituted. Explicit user restrictions and controller denials remain.
	if not has_user_permission(doc, user=user, ptype="create") or not has_controller_permissions(
		doc, "create", user=user
	):
		frappe.throw(_("You are not permitted to save this cash deposit."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def create_own_cash_deposit_draft(expected_shift: str, values=None):
	scope = _own_open_shift()
	if not expected_shift or expected_shift != scope["pos_opening_shift"]:
		frappe.throw(_("Your POS shift changed. Reopen Deposit Cash."), frappe.PermissionError)
	details = _deposit_values(values)
	_lock_shift(scope)
	if _get_active_workflow(PAYMENT_ENTRY_DOCTYPE):
		frappe.throw(_("Cash deposits are controlled by an approval workflow. Use the authorized payment process."))
	company = scope["company"]
	bank = frappe.db.get_value(
		BANK_ACCOUNT_DOCTYPE,
		details["to_bank_account"],
		["name", "company", "account", "disabled", "is_company_account", BRANCH_FIELD],
		as_dict=True,
	)
	if not bank or not _can_use_bank(bank, scope):
		frappe.throw(_("The selected bank is not available for your shift."), frappe.PermissionError)
	from_account = resolve_cash_payment_account(
		company=company, pos_profile=scope["pos_profile"], opening_shift=scope["pos_opening_shift"],
	).get("payment_account")
	from_details = _get_account(company, from_account, expected_type="Cash")
	to_details = _get_account(company, bank["account"], expected_type="Bank")
	if from_details["account_currency"] != scope["currency"] or to_details["account_currency"] != scope["currency"]:
		frappe.throw(_("Cash deposits require company-currency accounts."))
	_assert_no_duplicate(scope, bank["name"], details["reference_no"])
	custody = get_cash_custody_snapshot(
		opening_shift=scope["pos_opening_shift"], company=company,
		pos_profile=scope["pos_profile"], cashier=scope["cashier"], for_spending_validation=True,
	)
	if not custody.get("cash_sales_verified"):
		frappe.throw(_("Shift cash receipts could not be verified. Reconcile the shift before depositing cash."))
	if details["amount"] > flt(custody.get("available_cash")):
		frappe.throw(_("Deposit amount exceeds the available shift cash."))

	doc = frappe.new_doc(PAYMENT_ENTRY_DOCTYPE)
	doc.update({
		"payment_type": "Internal Transfer",
		"company": company,
		"posting_date": details["posting_date"],
		"paid_from": from_account,
		"paid_to": bank["account"],
		"paid_amount": details["amount"],
		"received_amount": details["amount"],
		# Native ERPNext uses these fields to avoid an unnecessary generic
		# Payment Entry Read check in get_account_details. They were verified
		# server-side above, never supplied by the client.
		"paid_from_account_currency": from_details["account_currency"],
		"paid_from_account_type": from_details["account_type"],
		"paid_to_account_currency": to_details["account_currency"],
		"paid_to_account_type": to_details["account_type"],
		"bank_account": bank["name"],
		"reference_no": details["reference_no"],
		"reference_date": details["reference_date"],
		"retailedge_branch": scope["branch"],
		"retailedge_cash_custody_type": CASH_DEPOSIT_TYPE,
		"retailedge_cashier": scope["cashier"],
		"retailedge_pos_opening_shift": scope["pos_opening_shift"],
	})
	if details["remarks"]:
		doc.custom_remarks = 1
		doc.remarks = details["remarks"]
	_assert_draft_permission(doc, scope["cashier"])
	# Preserve native validation, hooks, link checks, and request rollback.
	# No elevated session, no ignore_account_permission, and no submit.
	doc.insert(ignore_permissions=True)
	_assert_draft_permission(doc, scope["cashier"])
	if (
		cint(doc.docstatus) != 0
		or doc.company != company
		or doc.payment_type != "Internal Transfer"
		or doc.paid_from != from_account
		or doc.paid_to != bank["account"]
		or doc.bank_account != bank["name"]
		or doc.retailedge_branch != scope["branch"]
		or doc.retailedge_cashier != scope["cashier"]
		or doc.retailedge_pos_opening_shift != scope["pos_opening_shift"]
		or doc.retailedge_cash_custody_type != CASH_DEPOSIT_TYPE
		or doc.owner != scope["cashier"]
	):
		frappe.throw(_("The deposit could not be saved with its original shift details."))
	return {
		"name": doc.name,
		"docstatus": 0,
		"status": _("Draft"),
		"amount": doc.paid_amount,
		"currency": scope["currency"],
		"pos_opening_shift": scope["pos_opening_shift"],
	}
