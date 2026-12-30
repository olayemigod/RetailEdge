"""Site-scoped operational preference and optional deployment override."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from retailedge.utils.settings import RETAILEDGE_SETTINGS_DOCTYPE

POSTING_FIELD = "enable_stock_count_reconciliation_posting"
POSTING_CONFIG = "retailedge_stock_count_posting_enabled"


def site_posting_override() -> bool | None:
	# An explicit deployment setting is authoritative, including explicit OFF.
	# Do not edit site_config.json from a business settings request.
	if POSTING_CONFIG not in frappe.conf:
		return None
	return frappe.conf.get(POSTING_CONFIG) in (1, "1")


def posting_preference_enabled(*, lock: bool = False) -> bool:
	override = site_posting_override()
	if override is not None:
		return override
	# Missing schema during an upgrade is disabled, not implicitly authorized.
	if not frappe.get_meta(RETAILEDGE_SETTINGS_DOCTYPE).has_field(POSTING_FIELD):
		return False
	return cint(frappe.db.get_single_value(
		RETAILEDGE_SETTINGS_DOCTYPE, POSTING_FIELD, cache=False, for_update=lock,
	)) == 1


def can_manage_posting_preference() -> bool:
	return (
		(frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles())
		and frappe.has_permission(RETAILEDGE_SETTINGS_DOCTYPE, "write", ignore_share_permissions=True)
	)


def require_posting_preference_change() -> None:
	if not can_manage_posting_preference():
		frappe.throw(_("Only an authorized system administrator can change stock count posting."), frappe.PermissionError)
	if site_posting_override() is not None:
		frappe.throw(_("Stock count posting is controlled by the site administrator and cannot be changed here."))


def validate_posting_preference(doc) -> None:
	previous = doc.get_doc_before_save()
	old = cint(previous.get(POSTING_FIELD)) if previous else 0
	new = cint(doc.get(POSTING_FIELD))
	if new not in (0, 1):
		frappe.throw(_("Select a valid stock count posting setting."))
	if old != new:
		require_posting_preference_change()
