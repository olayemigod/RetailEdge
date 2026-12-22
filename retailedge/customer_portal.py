from __future__ import annotations

from typing import Any
from urllib.parse import quote

import frappe
from erpnext.controllers.website_list_for_contact import get_parents_for_user
from frappe import _
from frappe.utils import flt, getdate, today
from frappe.utils.user import is_website_user

from retailedge.customer_portal_collaboration import (
	get_quotation_activity_states,
	quotation_response_allowed,
)
from retailedge.customer_portal_financial import get_customer_advance_summary
from retailedge.customer_project_updates import get_customer_project_update_states

MAX_PORTAL_ROWS = 200
PORTAL_DOWNLOAD_DOCTYPES = {"Quotation", "Sales Order", "Sales Invoice", "Delivery Note"}
PORTAL_PAYMENT_REQUEST_STATUSES = {"Requested", "Initiated", "Partially Paid", "Failed"}

PORTAL_SECTIONS: tuple[dict[str, str], ...] = (
	{"key": "quotations", "doctype": "Quotation", "route": "/quotations", "label": "Quotations"},
	{"key": "orders", "doctype": "Sales Order", "route": "/orders", "label": "Orders"},
	{"key": "invoices", "doctype": "Sales Invoice", "route": "/invoices", "label": "Invoices"},
	{"key": "shipments", "doctype": "Delivery Note", "route": "/shipments", "label": "Shipments"},
	{"key": "projects", "doctype": "Project", "route": "/project", "label": "Projects"},
)


def _assert_customer_portal_user() -> list[str]:
	if frappe.session.user == "Guest" or not is_website_user():
		frappe.throw(_("Please sign in with your customer account."), frappe.PermissionError)
	if "Customer" not in frappe.get_roles(frappe.session.user):
		frappe.throw(_("Customer Portal access requires the Customer role."), frappe.PermissionError)
	customers = [str(name) for name in get_parents_for_user("Customer") if name]
	if not customers:
		frappe.throw(_("Your account is not linked to a Customer record."), frappe.PermissionError)
	return customers


def _customer_filter(doctype: str, customers: list[str]) -> dict[str, Any]:
	filters: dict[str, Any] = {}
	if doctype == "Quotation":
		filters.update({"quotation_to": "Customer", "party_name": ["in", customers]})
	else:
		filters["customer"] = ["in", customers]
	return filters


def _safe_list(
	doctype: str,
	customers: list[str],
	*,
	fields: list[str],
	filters: dict[str, Any] | None = None,
	order_by: str = "modified desc",
	limit: int = MAX_PORTAL_ROWS,
) -> list[Any]:
	if not frappe.db.exists("DocType", doctype):
		return []
	merged = _customer_filter(doctype, customers)
	merged.update(filters or {})
	# ERPNext's website transaction controller uses the same customer boundary
	# before bypassing Desk permissions for Website Users. Keep this query
	# strictly server-derived from Portal User -> Customer links.
	return frappe.get_list(
		doctype,
		filters=merged,
		fields=fields,
		order_by=order_by,
		limit_page_length=max(1, min(int(limit or MAX_PORTAL_ROWS), MAX_PORTAL_ROWS)),
		ignore_permissions=True,
	)


def _portal_download_url(doctype: str, name: str) -> str:
	if doctype not in PORTAL_DOWNLOAD_DOCTYPES:
		return ""
	return (
		"/api/method/retailedge.customer_portal_download.download_customer_document_pdf"
		f"?doctype={quote(doctype, safe='')}&name={quote(str(name), safe='')}"
	)


def _payment_request_states(invoice_names: list[str]) -> dict[str, dict[str, Any]]:
	if not invoice_names or not frappe.db.exists("DocType", "Payment Request"):
		return {}
	rows = frappe.get_list(
		"Payment Request",
		filters={
			"reference_doctype": "Sales Invoice",
			"reference_name": ["in", invoice_names],
			"docstatus": 1,
			"status": ["in", sorted(PORTAL_PAYMENT_REQUEST_STATUSES)],
		},
		fields=["name", "reference_name", "status", "outstanding_amount", "currency", "creation"],
		order_by="creation desc",
		limit_page_length=MAX_PORTAL_ROWS,
		ignore_permissions=True,
	)
	states: dict[str, dict[str, Any]] = {}
	for row in rows:
		invoice_name = str(row.reference_name or "")
		if not invoice_name or invoice_name in states:
			continue
		states[invoice_name] = {
			"name": row.name,
			"status": row.status or "",
			"outstanding_amount": flt(row.outstanding_amount),
			"currency": row.currency or "",
		}
	return states


def _recent_rows(doctype: str, customers: list[str], limit: int = 5) -> list[dict[str, Any]]:
	meta = frappe.get_meta(doctype)
	fields = ["name", "modified"]
	for fieldname in (
		"docstatus",
		"is_return",
		"status",
		"transaction_date",
		"posting_date",
		"due_date",
		"valid_till",
		"grand_total",
		"currency",
		"outstanding_amount",
		"project_name",
		"percent_complete",
		"expected_start_date",
		"expected_end_date",
	):
		if meta.has_field(fieldname):
			fields.append(fieldname)
	filters: dict[str, Any] = {}
	if meta.has_field("docstatus") and doctype not in {"Project"}:
		filters["docstatus"] = ["<", 2]
	rows = _safe_list(doctype, customers, fields=fields, filters=filters, limit=limit)
	payment_states = _payment_request_states([row.name for row in rows]) if doctype == "Sales Invoice" else {}
	from retailedge.invoice_payment_summary import payment_columns, summaries_for_authorized_names

	payments = (
		summaries_for_authorized_names([row.name for row in rows]) if doctype == "Sales Invoice" else {}
	)
	quotation_states = (
		get_quotation_activity_states([row.name for row in rows], customers) if doctype == "Quotation" else {}
	)
	project_states = (
		get_customer_project_update_states([row.name for row in rows], customers)
		if doctype == "Project"
		else {}
	)
	result = []
	for row in rows:
		outstanding = flt(getattr(row, "outstanding_amount", 0))
		due_date = getattr(row, "due_date", None)
		is_overdue = bool(
			doctype == "Sales Invoice"
			and outstanding > 0
			and due_date
			and getdate(due_date) < getdate(today())
		)
		payment_state = payment_states.get(row.name, {})
		quotation_state = quotation_states.get(row.name, {})
		project_state = project_states.get(row.name, {})
		can_pay_online = bool(
			doctype == "Sales Invoice"
			and int(getattr(row, "docstatus", 0) or 0) == 1
			and not int(getattr(row, "is_return", 0) or 0)
			and outstanding > 0
		)
		result.append(
			{
				"name": row.name,
				**(payment_columns(payments.get(row.name, {})) if doctype == "Sales Invoice" else {}),
				"outstanding_currency": payments.get(row.name, {}).get("outstanding_currency")
				if doctype == "Sales Invoice"
				else None,
				"status": getattr(row, "status", "") or "",
				"date": getattr(row, "transaction_date", None) or getattr(row, "posting_date", None),
				"due_date": due_date,
				"valid_till": getattr(row, "valid_till", None),
				"is_overdue": is_overdue,
				"grand_total": flt(getattr(row, "grand_total", 0)),
				"outstanding_amount": outstanding,
				"currency": getattr(row, "currency", "") or "",
				"project_name": getattr(row, "project_name", "") or "",
				"percent_complete": flt(getattr(row, "percent_complete", 0)),
				"expected_start_date": getattr(row, "expected_start_date", None),
				"expected_end_date": getattr(row, "expected_end_date", None),
				"download_url": _portal_download_url(doctype, row.name),
				"can_pay_online": can_pay_online,
				"payment_request_status": payment_state.get("status", ""),
				"payment_action_label": _("Continue Payment") if payment_state else _("Pay Invoice"),
				"quotation_response": quotation_state.get("response", ""),
				"quotation_response_on": quotation_state.get("response_on"),
				"quotation_response_note": quotation_state.get("response_note", ""),
				"quotation_message_count": int(quotation_state.get("message_count") or 0),
				"can_respond_to_quotation": bool(doctype == "Quotation" and quotation_response_allowed(row)),
				"can_message_quotation": bool(
					doctype == "Quotation" and int(getattr(row, "docstatus", 0) or 0) == 1
				),
				"project_update_count": int(project_state.get("count") or 0),
				"latest_project_update": project_state.get("latest_summary", ""),
				"latest_project_update_on": project_state.get("latest_on"),
				"project_updates_url": (
					f"/customer_project_updates?project={quote(str(row.name), safe='')}"
					if doctype == "Project"
					else ""
				),
			}
		)
	return result


def _invoice_summary(customers: list[str]) -> dict[str, Any]:
	rows = _safe_list(
		"Sales Invoice",
		customers,
		fields=["name", "grand_total", "outstanding_amount", "currency", "status", "due_date"],
		filters={"docstatus": 1, "is_return": 0},
	)
	today_date = getdate(today())
	overdue_rows = [
		row
		for row in rows
		if flt(row.outstanding_amount) > 0 and row.due_date and getdate(row.due_date) < today_date
	]
	return {
		"count": len(rows),
		"outstanding": sum(flt(row.outstanding_amount) for row in rows),
		"overdue_count": len(overdue_rows),
		"overdue_amount": sum(flt(row.outstanding_amount) for row in overdue_rows),
		"billed": sum(flt(row.grand_total) for row in rows),
		"currency": next((str(row.currency or "") for row in rows if row.currency), ""),
		"overdue_basis": "Submitted Sales Invoice due date plus positive outstanding amount.",
	}


def _payment_summary(customers: list[str]) -> dict[str, Any]:
	if not frappe.db.exists("DocType", "Payment Entry"):
		return {"count": 0, "received": 0.0, "recent": []}
	rows = frappe.get_list(
		"Payment Entry",
		filters={
			"docstatus": 1,
			"payment_type": "Receive",
			"party_type": "Customer",
			"party": ["in", customers],
		},
		fields=[
			"name",
			"posting_date",
			"company",
			"party",
			"mode_of_payment",
			"reference_no",
			"base_received_amount",
			"received_amount",
		],
		order_by="posting_date desc, name desc",
		limit_page_length=MAX_PORTAL_ROWS,
		ignore_permissions=True,
	)
	company_currency: dict[str, str] = {}
	for row in rows:
		company = str(row.company or "")
		if company and company not in company_currency:
			company_currency[company] = str(
				frappe.get_cached_value("Company", company, "default_currency") or ""
			)

	recent = []
	for row in rows[:5]:
		recent.append(
			{
				"name": row.name,
				"posting_date": row.posting_date,
				"party": row.party or "",
				"mode_of_payment": row.mode_of_payment or "",
				"reference_no": row.reference_no or "",
				"amount": flt(row.base_received_amount or row.received_amount),
				"currency": company_currency.get(str(row.company or ""), ""),
			}
		)
	return {
		"count": len(rows),
		"received": sum(flt(row.base_received_amount or row.received_amount) for row in rows),
		"recent": recent,
		"scope_note": _(
			"Submitted incoming payments linked to your Customer account. Amounts are shown in each "
			"Payment Entry Company's base currency. This is payment history, not a wallet balance."
		),
	}


def _document_count(doctype: str, customers: list[str], submitted_only: bool = False) -> int:
	meta = frappe.get_meta(doctype)
	filters: dict[str, Any] = {}
	if submitted_only and meta.has_field("docstatus"):
		filters["docstatus"] = 1
	return len(_safe_list(doctype, customers, fields=["name"], filters=filters))


def get_customer_portal_context() -> dict[str, Any]:
	customers = _assert_customer_portal_user()
	invoice_summary = _invoice_summary(customers)
	payment_summary = _payment_summary(customers)
	advance_summary = get_customer_advance_summary(customers)
	sections = []
	for spec in PORTAL_SECTIONS:
		doctype = spec["doctype"]
		sections.append(
			{
				**spec,
				"count": _document_count(doctype, customers, submitted_only=doctype != "Project"),
				"recent": _recent_rows(doctype, customers),
			}
		)
	return {
		"customer_names": customers,
		"customer_label": customers[0] if len(customers) == 1 else _("Your Accounts"),
		"user": frappe.session.user,
		"user_full_name": frappe.get_user().get_fullname(),
		"invoice_summary": invoice_summary,
		"payment_summary": payment_summary,
		"advance_summary": advance_summary,
		"sections": sections,
		"routes": {
			"quotations": "/quotations",
			"orders": "/orders",
			"invoices": "/invoices",
			"shipments": "/shipments",
			"projects": "/project",
			"project_updates": "/customer_project_updates",
			"account_statement": "/customer_account_statement",
		},
		"security": {
			"customer_source": "ERPNext Portal User links",
			"customer_filter_server_derived": True,
			"native_document_pages": True,
			"portal_pdf_uses_website_permission": True,
			"portal_pdf_print_format_browser_selectable": False,
			"payment_history_read_only": True,
			"payment_history_base_currency": True,
			"payment_request_native_erpnext": True,
			"payment_gateway_browser_selectable": False,
			"payment_entry_created_by_portal": False,
			"advance_source": "Payment Entry.unallocated_amount",
			"advance_cross_currency_total": False,
			"account_statement_source": "Payment Ledger Entry",
			"quotation_activity_append_only": True,
			"quotation_submitted_document_mutated": False,
			"quotation_customer_server_derived": True,
			"project_update_source": "Project Update",
			"project_update_publication_required": True,
			"project_update_internal_users_exposed": False,
			"project_costing_exposed": False,
			"cross_customer_selection": False,
		},
	}
