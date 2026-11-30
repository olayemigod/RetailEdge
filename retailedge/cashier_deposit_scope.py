"""Read-only operational scope for cashier cash deposits.

Native Bank Account and Payment Entry permissions are not expanded. This
projection exposes only deposit destinations for the user's own open shift.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.permissions import (
	get_allowed_docs_for_doctype,
	get_user_permissions,
	has_controller_permissions,
	has_user_permission,
)
from frappe.utils import cint

from retailedge.bank_account_policy import BANK_ACCOUNT_DOCTYPE, BRANCH_FIELD
from retailedge.branch_context import has_field, resolve_branch_from_opening_shift
from retailedge.cash_custody import MAX_LINK_RESULTS, _get_account, require_cash_custody_fields_installed
from retailedge.cashier_context import get_current_cashier_context
from retailedge.operating_context import resolve_operational_branch


def _assert_shift_identity(shift, context, user):
	if (
		shift.get("name") != context.get("linked_pos_opening_shift")
		or shift.get("company") != context.get("company")
		or shift.get("pos_profile") != context.get("pos_profile")
		or shift.get("user") != user
		or shift.get("status") != "Open"
		or cint(shift.get("docstatus")) != 1
	):
		frappe.throw(_("Your open POS shift could not be verified."), frappe.PermissionError)


def _own_open_shift():
	user = frappe.session.user
	if user == "Guest" or "RetailEdgeCashier" not in frappe.get_roles(user):
		frappe.throw(_("You do not have access to cashier cash deposits."), frappe.PermissionError)
	require_cash_custody_fields_installed()
	rows = frappe.get_list(
		"POS Opening Shift",
		filters={"user": user, "docstatus": 1, "status": "Open"},
		fields=["name", "company", "pos_profile", "user", "status", "docstatus"],
		limit_page_length=2,
	)
	if len(rows) != 1:
		frappe.throw(_("Exactly one accessible open POS shift is required."), frappe.PermissionError)
	shift = rows[0]
	company = shift.get("company")
	if not company or not shift.get("pos_profile") or not frappe.has_permission(
		"Company", "read", doc=company, print_logs=False
	):
		frappe.throw(_("Your shift company or POS profile is unavailable."), frappe.PermissionError)
	context = get_current_cashier_context(user=user, company=company)
	_assert_shift_identity(shift, context, user)
	attribution = resolve_branch_from_opening_shift(shift["name"], company=company)
	branch = str(attribution.get("branch") or "").strip()
	if (
		not branch
		or attribution.get("company") != company
		or branch != context.get("branch")
		or resolve_operational_branch(company, branch, user=user).get("branch") != branch
	):
		frappe.throw(_("Your shift branch could not be verified."), frappe.PermissionError)
	currency = frappe.db.get_value("Company", company, "default_currency")
	if not currency or not context.get("payment_account"):
		frappe.throw(_("Your shift cash account or currency is unavailable."), frappe.PermissionError)
	if _get_account(company, context["payment_account"], expected_type="Cash")["account_currency"] != currency:
		frappe.throw(_("Cash deposits require a company-currency till account."))
	return {
		"company": company,
		"branch": branch,
		"cashier": user,
		"pos_profile": shift.get("pos_profile"),
		"pos_opening_shift": shift.get("name"),
		"currency": currency,
	}


def _is_eligible_bank(bank, ledger, company, branch, currency):
	return bool(
		bank
		and ledger
		and bank.get("company") == company
		and cint(bank.get("is_company_account")) == 1
		and not cint(bank.get("disabled"))
		and bank.get("account")
		and str(bank.get(BRANCH_FIELD) or "").strip() in {"", branch}
		and ledger.get("company") == company
		and ledger.get("account_type") == "Bank"
		and not cint(ledger.get("is_group"))
		and not cint(ledger.get("disabled"))
		and ledger.get("account_currency") == currency
	)


def _matches_bank_search(row, txt):
	terms = str(txt or "").casefold().split()
	haystack = " ".join(
		str(row.get(key) or "").casefold()
		for key in ("name", "account_name", "bank", BRANCH_FIELD)
	)
	return all(term in haystack for term in terms)


def _can_use_bank(bank, scope):
	user = scope["cashier"]
	doc = frappe.get_doc(BANK_ACCOUNT_DOCTYPE, bank["name"])
	# Apply the framework's user restrictions and controller denials even
	# when the role has no generic Bank Account read/select permission.
	if not has_user_permission(doc, user=user, ptype="read"):
		return False
	if not has_controller_permissions(doc, "read", user=user):
		return False
	account = bank.get("account")
	# Bank/ledger restrictions scoped specifically to Payment Entry must also
	# constrain this operational selector, not just restrictions on Bank Account.
	permissions = get_user_permissions(user)
	for doctype, value in ((BANK_ACCOUNT_DOCTYPE, bank["name"]), ("Account", account)):
		allowed = get_allowed_docs_for_doctype(permissions.get(doctype, []), "Payment Entry")
		if allowed and value not in allowed:
			return False
	if not account or not (
		frappe.has_permission("Account", "select", doc=account, print_logs=False)
		or frappe.has_permission("Account", "read", doc=account, print_logs=False)
	):
		return False
	fields = ["company", "is_group", "account_type", "account_currency"]
	if has_field("Account", "disabled"):
		fields.append("disabled")
	ledger = frappe.db.get_value("Account", account, fields, as_dict=True)
	return _is_eligible_bank(bank, ledger, scope["company"], scope["branch"], scope["currency"])


@frappe.whitelist(methods=["GET"])
def get_own_cash_deposit_scope():
	"""Resolve context without creating any document or granting native access."""
	return _own_open_shift()


@frappe.whitelist(methods=["GET"])
def search_own_cash_deposit_banks(txt="", limit=MAX_LINK_RESULTS):
	scope = _own_open_shift()
	if not has_field(BANK_ACCOUNT_DOCTYPE, BRANCH_FIELD):
		frappe.throw(_("Bank deposit branch setup is incomplete."))
	limit = max(1, min(cint(limit) or MAX_LINK_RESULTS, MAX_LINK_RESULTS))
	fields = [
		"name", "account_name", "bank", "company", "account",
		"disabled", "is_company_account", BRANCH_FIELD,
	]
	# The query is strictly bound to the server-derived company. The role
	# exception is read-only; only minimal destination labels leave this API.
	rows = frappe.get_all(
		BANK_ACCOUNT_DOCTYPE,
		filters={"company": scope["company"], "is_company_account": 1, "disabled": 0},
		fields=fields,
		order_by="account_name asc, name asc",
		limit_page_length=0,
	)
	result = []
	for row in rows:
		if str(row.get(BRANCH_FIELD) or "").strip() not in {"", scope["branch"]}:
			continue
		if not _matches_bank_search(row, txt) or not _can_use_bank(row, scope):
			continue
		result.append({
			"value": row["name"],
			"label": row.get("account_name") or row["name"],
			"description": " · ".join(filter(None, [row.get("bank"), row.get(BRANCH_FIELD) or _("All Branches")])),
		})
		if len(result) == limit:
			break
	return result
