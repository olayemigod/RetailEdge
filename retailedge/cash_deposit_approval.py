"""Merchant deposit policy layered on native Payment Entry governance."""
from __future__ import annotations

import frappe
from frappe import _

from retailedge.workflow_readiness import _get_active_workflow

SETTINGS_DOCTYPE = "RetailEdge Settings"
FIELDNAME = "cash_deposit_approval"
REQUIRE_APPROVAL = "Require Approval"
DIRECT_SUBMISSION = "Cashier Direct Submission"


def normalize_cash_deposit_approval(value):
	return DIRECT_SUBMISSION if value == DIRECT_SUBMISSION else REQUIRE_APPROVAL


def get_cash_deposit_approval(*, for_update=False):
	if for_update:
		# A locking read avoids using an older snapshot after a concurrent
		# merchant settings change. Missing/invalid values never enable posting.
		rows = frappe.db.sql(
			"SELECT value FROM `tabSingles` WHERE doctype = %s AND field = %s FOR UPDATE",
			(SETTINGS_DOCTYPE, FIELDNAME),
		)
		value = rows[0][0] if len(rows) == 1 else None
	else:
		if not frappe.get_meta(SETTINGS_DOCTYPE).has_field(FIELDNAME):
			return REQUIRE_APPROVAL
		value = frappe.db.get_single_value(SETTINGS_DOCTYPE, FIELDNAME, cache=False)
	return normalize_cash_deposit_approval(value)


def assert_direct_submission_allowed():
	if get_cash_deposit_approval(for_update=True) != DIRECT_SUBMISSION:
		frappe.throw(_("Your cash deposit requires approval by an authorized reviewer."), frappe.PermissionError)
	if _get_active_workflow("Payment Entry"):
		frappe.throw(_("Cash deposits must follow the configured payment approval process."), frappe.PermissionError)
