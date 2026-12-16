"""Own-shift deposit lifecycle, with merchant-controlled direct submission."""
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
from retailedge.cash_deposit_approval import (
	DIRECT_SUBMISSION,
	assert_direct_submission_allowed,
	get_cash_deposit_approval,
)
from retailedge.cashier_context import resolve_cash_payment_account
from retailedge.cashier_deposit_scope import (
	_assert_shift_identity,
	_can_use_bank,
	_own_open_shift,
)
from retailedge.workflow_readiness import _get_active_workflow

INPUT_FIELDS = {"to_bank_account", "amount", "reference_no", "reference_date", "posting_date", "remarks"}


def _deposit_values(values, *, original_posting_date=None):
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
	allowed_posting_date = getdate(original_posting_date or nowdate())
	posting_date = getdate(values.get("posting_date") or allowed_posting_date)
	reference_date = getdate(values.get("reference_date") or posting_date)
	if posting_date != allowed_posting_date or reference_date > posting_date:
		frappe.throw(_("Keep the deposit posting date and use a reference date no later than that date."))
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


def _assert_no_duplicate(scope, bank, reference, *, exclude_name=None):
	# This check is serialized by the exact opening-shift lock. A repeated
	# request with the same destination and teller reference must not create
	# another draft, including when the previous HTTP response was lost.
	query = """SELECT name FROM `tabPayment Entry`
		WHERE company = %s AND retailedge_pos_opening_shift = %s
		AND retailedge_cash_custody_type = 'Cash Deposit'
		AND payment_type = 'Internal Transfer'
		AND bank_account = %s AND reference_no = %s AND docstatus IN (0, 1)
		"""
	params = (scope["company"], scope["pos_opening_shift"], bank, reference)
	if exclude_name:
		query += " AND name != %s"
		params += (exclude_name,)
	rows = frappe.db.sql(query + " FOR UPDATE", params, as_dict=True)
	if rows:
		frappe.throw(_("A deposit with this bank and reference already exists for your shift. Check Cash Deposits before trying again."))


def _assert_draft_permission(doc, user, ptype="create"):
	# Only the missing native role-level permission is intentionally
	# substituted. Explicit user restrictions and controller denials remain.
	if not has_user_permission(doc, user=user, ptype=ptype) or not has_controller_permissions(
		doc, ptype, user=user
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
	return _save_deposit(scope, details)


@frappe.whitelist(methods=["GET"])
def get_own_cash_deposit_capability():
	"""Quiet, fail-closed availability for the cashier's work surface."""
	from retailedge.edgesuite_ui import _quiet_boolean_probe

	scope = {}
	def probe():
		scope.update(_own_open_shift())
		return not _get_active_workflow(PAYMENT_ENTRY_DOCTYPE)

	available = _quiet_boolean_probe(probe)
	return {"available": available, "scope": scope if available else {}}


@frappe.whitelist(methods=["GET"])
def get_own_cash_deposit_context():
	scope = _own_open_shift()
	editable = not _get_active_workflow(PAYMENT_ENTRY_DOCTYPE)
	approval = get_cash_deposit_approval()
	snapshot = get_cash_custody_snapshot(
		opening_shift=scope["pos_opening_shift"], company=scope["company"],
		pos_profile=scope["pos_profile"], cashier=scope["cashier"],
	)
	return {
		"title": _("Deposit Cash"),
		"subtitle": (
			_("Save or submit your cash deposit.") if editable and approval == DIRECT_SUBMISSION
			else _("Save a cash deposit for authorized review.") if editable
			else _("Cash deposits require an authorized approval process.")
		),
		"approval_mode": approval,
		"can_submit": editable and approval == DIRECT_SUBMISSION and bool(snapshot.get("cash_sales_verified")),
		"editable": editable and bool(snapshot.get("cash_sales_verified")),
		"submit_label": _("Save Draft"),
		"defaults": {
			**scope, "posting_date": nowdate(), "reference_date": nowdate(),
		},
		"custody": {
			key: snapshot.get(key)
			for key in ("opening_cash", "cash_sales", "cashier_expenses", "submitted_deposits", "available_cash")
		},
	}


def _assert_owned_draft(doc, scope):
	if (
		cint(doc.get("docstatus")) != 0
		or doc.get("owner") != scope["cashier"]
		or doc.get("retailedge_cashier") != scope["cashier"]
		or doc.get("company") != scope["company"]
		or doc.get("retailedge_branch") != scope["branch"]
		or doc.get("retailedge_pos_opening_shift") != scope["pos_opening_shift"]
		or doc.get("retailedge_cash_custody_type") != CASH_DEPOSIT_TYPE
		or doc.get("payment_type") != "Internal Transfer"
		or doc.get("party")
		or doc.get("party_type")
		or doc.get("references")
		or doc.get("deductions")
		or doc.get("taxes")
		or doc.get("amended_from")
		or flt(doc.get("paid_amount")) != flt(doc.get("received_amount"))
	):
		frappe.throw(_("This deposit is not an editable draft for your open shift."), frappe.PermissionError)


def _load_owned_draft(name, scope, *, for_update=False):
	# The same minimal denial is returned for foreign and nonexistent records.
	filters = {
		"name": name,
		"company": scope["company"],
		"retailedge_branch": scope["branch"],
		"retailedge_cashier": scope["cashier"],
		"retailedge_pos_opening_shift": scope["pos_opening_shift"],
		"retailedge_cash_custody_type": CASH_DEPOSIT_TYPE,
		"payment_type": "Internal Transfer",
		"owner": scope["cashier"],
		"docstatus": 0,
	}
	if not name or not frappe.db.exists(PAYMENT_ENTRY_DOCTYPE, filters):
		frappe.throw(_("This deposit is not an editable draft for your open shift."), frappe.PermissionError)
	doc = frappe.get_doc(PAYMENT_ENTRY_DOCTYPE, name, for_update=for_update)
	_assert_owned_draft(doc, scope)
	_assert_draft_permission(doc, scope["cashier"], "read")
	return doc


def _assert_expected_modified(doc, expected_modified):
	if not expected_modified or str(expected_modified) != str(doc.get("modified")):
		frappe.throw(_("This deposit changed. Reopen it before saving."), frappe.TimestampMismatchError)


@frappe.whitelist(methods=["GET"])
def get_own_cash_deposit_draft(name: str):
	scope = _own_open_shift()
	doc = _load_owned_draft(name, scope)
	editable = (
		not _get_active_workflow(PAYMENT_ENTRY_DOCTYPE)
		and has_user_permission(doc, user=scope["cashier"], ptype="write")
		and has_controller_permissions(doc, "write", user=scope["cashier"])
	)
	return {
		"name": doc.name,
		"modified": str(doc.modified),
		"docstatus": 0,
		"editable": editable,
		"can_submit": editable and get_cash_deposit_approval() == DIRECT_SUBMISSION
		and has_user_permission(doc, user=scope["cashier"], ptype="submit")
		and has_controller_permissions(doc, "submit", user=scope["cashier"]),
		"scope": scope,
		"values": {
			"to_bank_account": doc.bank_account,
			"amount": doc.paid_amount,
			"posting_date": str(doc.posting_date),
			"reference_no": doc.reference_no,
			"reference_date": str(doc.reference_date or doc.posting_date),
			"remarks": doc.remarks if doc.custom_remarks else "",
		},
	}


@frappe.whitelist(methods=["POST"])
def update_own_cash_deposit_draft(name: str, expected_shift: str, expected_modified: str, values=None):
	scope = _own_open_shift()
	if not expected_shift or expected_shift != scope["pos_opening_shift"]:
		frappe.throw(_("Your POS shift changed. Reopen Deposit Cash."), frappe.PermissionError)
	_lock_shift(scope)
	if _get_active_workflow(PAYMENT_ENTRY_DOCTYPE):
		frappe.throw(_("Cash deposits are controlled by an approval workflow. Use the authorized payment process."))
	doc = _load_owned_draft(name, scope, for_update=True)
	_assert_expected_modified(doc, expected_modified)
	_assert_draft_permission(doc, scope["cashier"], "write")
	details = _deposit_values(values, original_posting_date=doc.posting_date)
	return _save_deposit(scope, details, doc=doc)


@frappe.whitelist(methods=["POST"])
def submit_own_cash_deposit(expected_shift: str, values=None, name: str = "", expected_modified: str = ""):
	"""Save and submit as one transaction. A failed submit rolls back the save."""
	scope = _own_open_shift()
	if not expected_shift or expected_shift != scope["pos_opening_shift"]:
		frappe.throw(_("Your POS shift changed. Reopen Deposit Cash."), frappe.PermissionError)
	_lock_shift(scope)
	assert_direct_submission_allowed()
	if name:
		doc = _load_owned_draft(name, scope, for_update=True)
		_assert_expected_modified(doc, expected_modified)
		_assert_draft_permission(doc, scope["cashier"], "write")
		details = _deposit_values(values, original_posting_date=doc.posting_date)
	else:
		details = _deposit_values(values)
		doc = None
	saved = _save_deposit(scope, details, doc=doc)
	payment = _load_owned_draft(saved["name"], scope, for_update=True)
	_assert_draft_permission(payment, scope["cashier"], "submit")
	# Narrow exception to the native role permission; before_submit repeats
	# policy, ownership, amount and bank checks. Native GL posting is unchanged.
	previous = payment.flags.ignore_permissions
	try:
		payment.flags.ignore_permissions = True
		payment.submit()
	finally:
		payment.flags.ignore_permissions = previous
	if cint(payment.docstatus) != 1:
		frappe.throw(_("The cash deposit was not submitted. Refresh and try again."))
	payment.add_comment("Info", _("Cash deposit submitted directly under the merchant's cash deposit approval setting."))
	return {**saved, "docstatus": 1, "status": _("Submitted"), "modified": str(payment.modified)}


def validate_own_cash_deposit_submission(doc, shift):
	"""Revalidate exact selected bank for self-submission, including native calls."""
	scope = _own_open_shift()
	if (
		doc.retailedge_cashier != scope["cashier"]
		or doc.owner != scope["cashier"]
		or doc.company != scope["company"]
		or doc.retailedge_branch != scope["branch"]
		or doc.retailedge_pos_opening_shift != scope["pos_opening_shift"]
		or shift.get("pos_profile") != scope["pos_profile"]
	):
		frappe.throw(_("You may submit only a deposit belonging to your own open shift."), frappe.PermissionError)
	# Validate the submitted shape using the same constraints as a draft.
	shape = doc.as_dict()
	shape["docstatus"] = 0
	_assert_owned_draft(shape, scope)
	_assert_draft_permission(doc, scope["cashier"], "submit")
	bank = frappe.db.get_value(
		BANK_ACCOUNT_DOCTYPE, doc.bank_account,
		["name", "company", "account", "disabled", "is_company_account", BRANCH_FIELD],
		as_dict=True,
	)
	if not bank or bank.get("account") != doc.paid_to or not _can_use_bank(bank, scope):
		frappe.throw(_("The selected bank is not available for your shift."), frappe.PermissionError)
	_get_account(scope["company"], doc.paid_from, expected_type="Cash")
	if not str(doc.reference_no or "").strip():
		frappe.throw(_("Deposit Reference is required."))
	_assert_no_duplicate(scope, bank["name"], doc.reference_no, exclude_name=doc.name)


def _save_deposit(scope, details, *, doc=None):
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
	if doc is None:
		_assert_no_duplicate(scope, bank["name"], details["reference_no"])
	else:
		if doc.paid_from != from_account:
			frappe.throw(_("The original till account no longer matches your shift. Ask an authorized reviewer."))
		_assert_no_duplicate(scope, bank["name"], details["reference_no"], exclude_name=doc.name)
	custody = get_cash_custody_snapshot(
		opening_shift=scope["pos_opening_shift"], company=company,
		pos_profile=scope["pos_profile"], cashier=scope["cashier"], for_spending_validation=True,
	)
	if not custody.get("cash_sales_verified"):
		frappe.throw(_("Shift cash receipts could not be verified. Reconcile the shift before depositing cash."))
	if details["amount"] > flt(custody.get("available_cash")):
		frappe.throw(_("Deposit amount exceeds the available shift cash."))

	is_new = doc is None
	if is_new:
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
	doc.custom_remarks = int(bool(details["remarks"]))
	doc.remarks = details["remarks"] or None
	if is_new:
		_assert_draft_permission(doc, scope["cashier"])
	else:
		_assert_draft_permission(doc, scope["cashier"], "write")
	# Preserve native validation, hooks, link checks, and request rollback.
	# No elevated session, no ignore_account_permission, and no submit.
	if is_new:
		doc.insert(ignore_permissions=True)
		_assert_draft_permission(doc, scope["cashier"])
	else:
		doc.save(ignore_permissions=True)
		_assert_draft_permission(doc, scope["cashier"], "write")
		_assert_owned_draft(doc, scope)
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
		"modified": str(getattr(doc, "modified", "") or ""),
		"docstatus": 0,
		"status": _("Draft"),
		"amount": doc.paid_amount,
		"currency": scope["currency"],
		"pos_opening_shift": scope["pos_opening_shift"],
	}
