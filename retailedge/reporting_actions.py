from __future__ import annotations

from collections.abc import Callable
from typing import Any

import frappe
from frappe import _
from frappe.utils import cstr

from retailedge.report_sorting import apply_materialized_report_sort, normalise_report_sort
from retailedge.reporting_capabilities import require_report_action
from retailedge.reporting_scope import constrain_report_filters


def _coerce_filters(filters: dict[str, Any] | str | None) -> frappe._dict:
	if isinstance(filters, str):
		filters = frappe.parse_json(filters)
	return frappe._dict(filters or {})


def _export_handler(report_key: str) -> Callable[..., dict[str, Any]]:
	key = cstr(report_key or "").strip().lower()
	if key == "sales-by-item":
		from retailedge.operating_report_defaults import get_sales_by_item_export

		return get_sales_by_item_export
	if key == "sales-analysis":
		from retailedge.operating_report_defaults import get_sales_analysis_export

		return get_sales_analysis_export
	if key == "sales-invoice-register":
		from retailedge.operating_report_defaults import get_sales_invoice_register_export

		return get_sales_invoice_register_export
	if key == "customer-receivables":
		from retailedge.customer_receivables import get_customer_receivables_export

		return get_customer_receivables_export
	if key == "purchase-analysis":
		from retailedge.operating_report_defaults import get_purchase_analysis_export

		return get_purchase_analysis_export
	if key == "supplier-performance":
		from retailedge.operating_report_defaults import get_supplier_performance_export

		return get_supplier_performance_export
	if key == "purchase-register":
		from retailedge.operating_report_defaults import get_purchase_register_export

		return get_purchase_register_export
	if key == "supplier-payables":
		from retailedge.operating_report_defaults import get_governed_supplier_payables_export

		return get_governed_supplier_payables_export
	if key == "stock-position":
		from retailedge.operating_report_defaults import get_stock_position_export

		return get_stock_position_export
	if key == "stock-movement-history":
		from retailedge.stock_movement_page import get_stock_movement_export

		return get_stock_movement_export
	if key == "stock-accounting-integrity":
		from retailedge.stock_accounting_integrity import get_stock_accounting_integrity_export

		return get_stock_accounting_integrity_export
	if key == "expense-analysis":
		from retailedge.expense_analysis import get_expense_analysis_export

		return get_expense_analysis_export
	if key == "expense-register":
		from retailedge.expense_register import get_expense_register_export

		return get_expense_register_export
	if key == "expense-review":
		from retailedge.expense_review import get_expense_review_export

		return get_expense_review_export
	if key == "cash-shift-verification":
		from retailedge.cash_shift_verification import get_cash_shift_verification_export

		return get_cash_shift_verification_export
	if key == "daily-sales-audit":
		from retailedge.daily_sales_audit_page import get_daily_sales_audit_page_export

		return get_daily_sales_audit_page_export
	if key == "payment-settlement-analysis":
		from retailedge.payment_settlement_analysis import get_payment_settlement_analysis_export

		return get_payment_settlement_analysis_export
	if key == "cash-movement":
		from retailedge.cash_movement import get_cash_movement_export

		return get_cash_movement_export
	if key == "cash-flow-outlook":
		from retailedge.cash_flow_outlook import get_cash_flow_outlook_export

		return get_cash_flow_outlook_export
	frappe.throw(_("Unsupported RetailEdge report export scope."))


def get_report_dataset(
	report_key: str,
	filters: dict[str, Any] | str | None = None,
	sort: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
	"""Return the existing report-owned bounded dataset after caller authorization."""
	resolved_filters = _coerce_filters(filters)
	handler = _export_handler(report_key)
	key = cstr(report_key or "").strip().lower()
	normalized = normalise_report_sort(sort, key)
	if not normalized:
		return handler(filters=resolved_filters)
	# Query-paginated reports must use exactly the same database ordering as
	# the visible page (including tie-breakers); materialized reports reuse
	# their existing complete-dataset ordering and visible-column allowlist.
	if key in {"cash-movement", "expense-register"}:
		return handler(filters=resolved_filters, sort=normalized)
	dataset = handler(filters=resolved_filters)
	apply_materialized_report_sort(dataset, normalized, key, visible_only=True)
	return dataset


@frappe.whitelist()
def get_report_export_data(
	report_key: str,
	filters: dict[str, Any] | str | None = None,
	sort: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
	"""Return a permission-checked bounded export dataset for one RetailEdge report."""
	resolved_filters = frappe._dict(
		constrain_report_filters(
			_coerce_filters(filters),
			require_branch_when_restricted=True,
		)
	)
	company = cstr(resolved_filters.get("company") or "").strip()
	branch = cstr(resolved_filters.get("branch") or "").strip()
	require_report_action(report_key, action="export", company=company, branch=branch)
	return get_report_dataset(report_key, resolved_filters, sort=sort)


@frappe.whitelist()
def get_report_print_capabilities(report_key: str, company: str = "", branch: str = "") -> dict[str, object]:
	"""Revalidate print authorization immediately before a print workflow starts."""
	return require_report_action(report_key, action="print", company=company, branch=branch)
