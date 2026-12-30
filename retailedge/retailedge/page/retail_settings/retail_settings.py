from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt

from retailedge.stock_count_posting_settings import (
	POSTING_FIELD,
	can_manage_posting_preference,
	require_posting_preference_change,
	site_posting_override,
)


SETTINGS_DOCTYPE = "RetailEdge Settings"

PRICE_LIST_PRIORITY_OPTIONS = {
	"selling_price_list_precedence": (
		{"value": "party_default", "label": "Customer Default", "description": "Customer or Customer Group default Price List."},
		{"value": "pos_profile", "label": "POS Profile Default", "description": "Price List from the resolved POS Profile."},
		{"value": "branch_default", "label": "Branch Default", "description": "Selling Price List configured in Branch Setup."},
		{"value": "user_default", "label": "User Default", "description": "Selling Price List saved as the user's default."},
		{"value": "user_permission", "label": "User Permission Default", "description": "Default Price List from your assigned permissions."},
		{"value": "erpnext_default", "label": "Selling Settings Default", "description": "Default Selling Price List from selling settings."},
		{"value": "standard_price_list", "label": "Standard Selling", "description": "Standard Selling fallback Price List."},
	),
	"buying_price_list_precedence": (
		{"value": "party_default", "label": "Supplier Default", "description": "Supplier default Price List."},
		{"value": "branch_default", "label": "Branch Default", "description": "Buying Price List configured in Branch Setup."},
		{"value": "user_default", "label": "User Default", "description": "Buying Price List saved as the user's default."},
		{"value": "user_permission", "label": "User Permission Default", "description": "Default Price List from your assigned permissions."},
		{"value": "erpnext_default", "label": "Buying Settings Default", "description": "Default Buying Price List from buying settings."},
		{"value": "standard_price_list", "label": "Standard Buying", "description": "Standard Buying fallback Price List."},
	),
}

SETTINGS_GROUPS = (
	{
		"key": "pricing-governance",
		"label": "Price List Governance",
		"description": "Control how selling and buying Price Lists are resolved and when Branch-assigned alternatives may be selected.",
		"sections": (
			{
				"label": "Resolution Priority",
				"fields": (
					"enable_price_list_governance",
					"selling_price_list_precedence",
					"buying_price_list_precedence",
				),
			},
			{
				"label": "Switching Policy",
				"fields": (
					"enable_assigned_price_list_switching",
					"allow_price_list_switch_from_party_default",
					"allow_price_list_switch_from_pos_default",
					"allow_price_list_switch_from_branch_default",
					"allow_price_list_switch_from_user_default",
					"allow_price_list_switch_from_system_default",
				),
			},
		),
	},
	{
		"key": "sales-operations",
		"label": "Sales & Operations",
		"description": "Sales entry, posting-date controls and cost visibility.",
		"sections": (
			{
				"label": "Sales Controls",
				"fields": (
					"enable_posting_date_control",
					"allow_pos_posting_date_override",
					"posting_date_allowed_roles",
					"allow_guided_sales_update_stock_edit",
				),
			},
			{
				"label": "Cost Visibility",
				"fields": (
					"hide_cost_price_for_selected_roles",
					"cost_price_hidden_roles",
					"enable_sales_payment_audit",
				),
			},
		),
	},
	{
		"key": "inventory-controls",
		"label": "Inventory Controls",
		"description": "Control posting of approved stock count adjustments across this site.",
		"sections": (
			{
				"label": "Stock Count Reconciliation",
				"fields": (POSTING_FIELD,),
			},
		),
	},
	{
		"key": "receipt-presentation",
		"label": "Receipts & Printing",
		"description": "Control customer-facing receipt wording and optional presentation without changing transaction or accounting truth.",
		"sections": (
			{
				"label": "Receipt Content",
				"fields": (
					"show_receipt_status",
					"receipt_status_label",
					"show_receipt_payment_method",
					"receipt_payment_method_label",
					"show_receipt_amount_in_words",
					"receipt_amount_in_words_label",
					"show_receipt_footer_separator",
					"show_receipt_footer",
					"receipt_footer_message",
				),
			},
		),
	},
	{
		"key": "cashier-expenses",
		"label": "Cashier Expenses",
		"description": "Cashier expense capture, shift controls and accounting-posting readiness.",
		"sections": (
			{
				"label": "Cashier Expense Controls",
				"fields": (
					"enable_cashier_expense_workflow",
					"enable_cashier_expense_pos_integration",
					"show_cashier_expense_in_pos",
					"include_cashier_expenses_in_pos_closing",
					"require_cashier_expense_attachment",
					"include_cashier_expenses_in_variance_report",
					"require_open_shift_for_cashier_expense",
					"allow_cashier_expense_date_edit",
					"include_draft_cashier_expenses_in_cash_check",
					"include_rejected_cashier_expenses_in_cash_check",
					"allow_cashier_expense_without_cash_account",
				),
			},
			{
				"label": "Accounting Posting",
				"fields": (
					"enable_cashier_expense_accounting_posting",
					"cashier_expense_posting_mode",
					"cashier_expense_posting_document_type",
					"default_cashier_expense_payable_account",
					"allow_rejected_cashier_expense_posting",
					"cashier_expense_posting_remark_template",
				),
			},
		),
	},
	{
		"key": "cash-deposits",
		"label": "Cash Deposits",
		"description": "Choose whether cashiers submit their own deposits or require approval.",
		"sections": (
			{
				"label": "Deposit Approval",
				"fields": ("cash_deposit_approval",),
			},
		),
	},
	{
		"key": "business-expenses",
		"label": "Business Expenses",
		"description": "Direct non-POS expense capture, evidence, approval and accounting posting.",
		"sections": (
			{
				"label": "Expense Controls",
				"fields": (
					"enable_business_expenses",
					"business_expense_process",
					"require_business_expense_attachment",
					"default_business_expense_payment_account",
				),
			},
			{
				"label": "Accounting Posting",
				"fields": (
					"enable_business_expense_accounting_posting",
					"business_expense_posting_document_type",
					"business_expense_posting_workflow_state",
				),
			},
		),
	},
	{
		"key": "audit-controls",
		"label": "Audit & Branch Controls",
		"description": "Daily audit readiness, sales-audit review and branch default behaviour.",
		"sections": (
			{
				"label": "Daily Audit Readiness",
				"fields": (
					"include_draft_cashier_expenses_in_daily_audit",
					"include_submitted_cashier_expenses_in_daily_audit",
					"include_pending_ledger_cashier_expenses_in_daily_audit",
					"include_rejected_cashier_expenses_in_daily_audit",
					"exclude_cancelled_cashier_expenses_from_daily_audit",
				),
			},
			{
				"label": "Daily Sales Audit",
				"fields": (
					"enable_daily_sales_audit",
					"require_pos_closing_shift_for_daily_audit",
					"include_cashier_expenses_in_daily_sales_audit_preview",
					"include_rejected_cashier_expenses_in_daily_sales_audit_preview",
					"daily_sales_audit_variance_tolerance",
					"daily_sales_audit_reviewer_roles",
					"allow_self_review_daily_sales_audit",
				),
			},
			{
				"label": "Branch Defaults",
				"fields": (
					"enable_branch_default_application",
					"apply_branch_default_warehouse",
					"apply_branch_default_cost_center",
					"apply_branch_default_accounts",
					"apply_branch_default_pos_profile",
				),
			},
		),
	},
	{
		"key": "banking-reconciliation",
		"label": "Banking & Reconciliation",
		"description": "Bank match safeguards and controlled reconciliation execution.",
		"sections": (
			{
				"label": "Bank Matching",
				"fields": (
					"bank_auto_match_mode",
					"bank_auto_match_guidance",
					"enable_bank_auto_match",
					"auto_prepare_exact_bank_matches",
					"auto_confirm_exact_bank_matches",
					"minimum_auto_match_score",
					"require_exact_reference_for_auto_match",
					"require_same_bank_account_for_auto_match",
					"require_same_branch_for_auto_match",
					"allow_auto_match_payment_entry",
					"allow_auto_match_sales_invoice",
					"require_no_duplicate_candidate_for_auto_match",
					"require_no_active_review_for_auto_match",
				),
			},
			{
				"label": "Reconciliation Execution",
				"fields": (
					"enable_bank_reconciliation_execution",
					"require_reconciliation_dry_run_before_execution",
					"minimum_reconciliation_readiness_status",
					"allowed_reconciliation_execution_roles",
					"require_second_approval_for_reconciliation_execution",
				),
			},
		),
	},
	{
		"key": "financial-dashboard",
		"label": "Financial Dashboard",
		"description": "Presentation preferences for the financial overview. Accounting definitions and permissions remain fixed.",
		"sections": (
			{
				"label": "Dashboard Presentation",
				"fields": (
					"financial_dashboard_comparison_mode",
					"financial_dashboard_composition_dimension",
					"financial_dashboard_show_collection",
					"financial_dashboard_show_financial_health",
					"financial_dashboard_show_outstanding",
				),
			},
		),
	},
	{
		"key": "platform-integration",
		"label": "Platform Integration",
		"description": "Optional shared platform services for payments, notifications and branch context.",
		"sections": (
			{
				"label": "Platform Services",
				"fields": (
					"enable_coreedge_integration",
					"coreedge_required_for_portal",
					"enable_coreedge_payment_requests",
					"enable_coreedge_notifications",
					"enable_coreedge_branch_context",
				),
			},
		),
	},
)


def _assert_permission(ptype: str) -> None:
	if not frappe.has_permission(SETTINGS_DOCTYPE, ptype=ptype):
		frappe.throw(_("You do not have permission to manage these settings."), frappe.PermissionError)


def _fieldnames() -> set[str]:
	return {
		fieldname
		for group in SETTINGS_GROUPS
		for section in group["sections"]
		for fieldname in section["fields"]
	}


def _customer_copy(value: Any) -> str:
	return (
		str(value or "")
		.replace("RetailEdge ", "")
		.replace("RetailEdge", "")
		.replace("EdgeSuite UI", "the application")
		.replace("EdgeSuite", "the application")
		.replace("CoreEdge ", "Platform ")
		.replace("CoreEdge", "Platform")
		.replace("ERPNext ", "")
		.replace("Frappe ", "")
		.strip()
	)


def _field_schema(df, value: Any) -> dict[str, Any]:
	if df.fieldname == "cash_deposit_approval":
		from retailedge.cash_deposit_approval import normalize_cash_deposit_approval

		value = normalize_cash_deposit_approval(value)
	fieldtype = df.fieldtype
	read_only = bool(cint(df.read_only))
	if df.fieldname in PRICE_LIST_PRIORITY_OPTIONS:
		options = list(PRICE_LIST_PRIORITY_OPTIONS[df.fieldname])
		allowed = [row["value"] for row in options]
		raw = str(value or df.default or "").replace(">", "\n").replace(",", "\n")
		ordered = []
		for line in raw.splitlines():
			key = line.strip()
			if key in allowed and key not in ordered:
				ordered.append(key)
		for key in allowed:
			if key not in ordered:
				ordered.append(key)
		return {
			"fieldname": df.fieldname,
			"label": _customer_copy(df.label or df.fieldname),
			"fieldtype": "PriorityList",
			"description": _customer_copy(df.description or ""),
			"depends_on": df.depends_on or "",
			"read_only": read_only,
			"options": options,
			"link_doctype": "",
			"value": ordered,
		}
	result = {
		"fieldname": df.fieldname,
		"label": _customer_copy(df.label or df.fieldname),
		"fieldtype": fieldtype,
		"description": _customer_copy(df.description or ""),
		"depends_on": df.depends_on or "",
		"read_only": read_only,
		"options": [],
		"link_doctype": "",
		"value": _customer_copy(value) if read_only and isinstance(value, str) else value,
	}
	if df.fieldname == POSTING_FIELD:
		override = site_posting_override()
		result["value"] = int(override) if override is not None else int(cint(value) == 1)
		result["read_only"] = read_only or override is not None or not can_manage_posting_preference()
		if override is not None:
			result["description"] = _("Posting is locked by the site administrator: {0}. The setting can be changed here when that override is removed.").format(
				_("Enabled") if override else _("Disabled"),
			)
	elif fieldtype == "Select":
		result["options"] = [line.strip() for line in str(df.options or "").splitlines() if line.strip()]
	elif fieldtype == "Link":
		result["link_doctype"] = str(df.options or "")
	elif fieldtype == "Table":
		result["fieldtype"] = "RoleList"
		result["link_doctype"] = "Role"
		result["value"] = [str(row.role) for row in (value or []) if getattr(row, "role", None)]
	return result


def _serialize_settings(doc) -> list[dict[str, Any]]:
	meta = frappe.get_meta(SETTINGS_DOCTYPE)
	groups = []
	for group in SETTINGS_GROUPS:
		sections = []
		for section in group["sections"]:
			fields = []
			for fieldname in section["fields"]:
				df = meta.get_field(fieldname)
				if not df:
					continue
				fields.append(_field_schema(df, doc.get(fieldname)))
			if fields:
				sections.append({"label": section["label"], "fields": fields})
		if sections:
			groups.append(
				{
					"key": group["key"],
					"label": group["label"],
					"description": group["description"],
					"sections": sections,
				}
			)
	return groups


@frappe.whitelist()
def get_settings_context() -> dict[str, Any]:
	_assert_permission("read")
	doc = frappe.get_single(SETTINGS_DOCTYPE)
	return {
		"title": _("Settings"),
		"groups": _serialize_settings(doc),
		"can_write": bool(frappe.has_permission(SETTINGS_DOCTYPE, ptype="write")),
		"modified": str(doc.modified or ""),
	}


def _normalize_value(df, value: Any) -> Any:
	if df.fieldname in PRICE_LIST_PRIORITY_OPTIONS:
		allowed = [row["value"] for row in PRICE_LIST_PRIORITY_OPTIONS[df.fieldname]]
		values = value if isinstance(value, list) else []
		ordered = []
		for raw in values:
			key = str(raw or "").strip()
			if key not in allowed:
				frappe.throw(_("Invalid Price List priority source: {0}.").format(key))
			if key in ordered:
				frappe.throw(_("Price List priority cannot contain duplicate sources."))
			ordered.append(key)
		for key in allowed:
			if key not in ordered:
				ordered.append(key)
		return "\n".join(ordered)
	if df.fieldtype == "Check":
		return 1 if cint(value) else 0
	if df.fieldtype == "Int":
		return cint(value)
	if df.fieldtype in {"Currency", "Float", "Percent"}:
		return flt(value)
	if df.fieldtype == "Select":
		cleaned = str(value or "").strip()
		options = [line.strip() for line in str(df.options or "").splitlines() if line.strip()]
		if cleaned and cleaned not in options:
			frappe.throw(_("Invalid value for {0}.").format(df.label or df.fieldname))
		return cleaned
	if df.fieldtype in {"Data", "Small Text", "Text", "Link"}:
		return str(value or "").strip()
	return value


def _set_role_rows(doc, fieldname: str, values: Any) -> None:
	roles = []
	for value in values or []:
		role = str(value or "").strip()
		if not role or role in roles:
			continue
		if not frappe.db.exists("Role", role):
			frappe.throw(_("Role {0} does not exist.").format(role))
		roles.append(role)
	doc.set(fieldname, [{"role": role} for role in roles])


@frappe.whitelist(methods=["POST"])
def save_settings(values: dict[str, Any] | str, modified: str | None = None) -> dict[str, Any]:
	_assert_permission("write")
	if isinstance(values, str):
		values = frappe.parse_json(values)
	if not isinstance(values, dict):
		frappe.throw(_("Settings values are required."))

	doc = frappe.get_single(SETTINGS_DOCTYPE)
	meta = frappe.get_meta(SETTINGS_DOCTYPE)
	allowed = _fieldnames()
	posting_changed = False
	for fieldname, value in values.items():
		if fieldname not in allowed:
			continue
		df = meta.get_field(fieldname)
		if not df or cint(df.read_only):
			continue
		if fieldname == POSTING_FIELD:
			if value not in (0, 1, "0", "1"):
				frappe.throw(_("Select a valid stock count posting setting."))
			if cint(value) == cint(doc.get(POSTING_FIELD)):
				continue
			require_posting_preference_change()
			if modified is None or str(doc.modified or "") != str(modified):
				frappe.throw(_("Settings have changed. Refresh and review before changing stock count posting."), frappe.TimestampMismatchError)
			posting_changed = True
		if df.fieldtype == "Table":
			_set_role_rows(doc, fieldname, value)
		else:
			doc.set(fieldname, _normalize_value(df, value))

	if posting_changed:
		doc.save(ignore_version=False)
	else:
		doc.save()
	return {
		"saved": True,
		"groups": _serialize_settings(doc),
		"can_write": True,
		"modified": str(doc.modified or ""),
	}
