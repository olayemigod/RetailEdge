# Copyright (c) 2026, ProcessEdge Solutions and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import cstr, flt, get_first_day, getdate, nowdate

from retailedge.branch_context import has_field
from retailedge.branch_performance import assert_can_access_branch_performance
from retailedge.operating_context import get_operational_branch_scope
from retailedge.reporting_batches import iter_named_rows
from retailedge.sales_reporting import INVOICE_BATCH_SIZE, _read_sales_invoice_children
from retailedge.sales_team_allocation import get_sales_team_allocations, resolve_sales_team_allocations

MAX_PAGE_SIZE = 100
MAX_LINK_RESULTS = 20


def _default_company() -> str:
	return cstr(
		frappe.defaults.get_user_default("Company") or frappe.defaults.get_global_default("company") or ""
	)


def _assert_company_access(company: str, *, user: str | None = None) -> None:
	if not company:
		frappe.throw(
			_("Company is required before loading Salesperson Performance."),
			frappe.ValidationError,
		)
	if not frappe.has_permission("Company", "read", doc=company, user=user or frappe.session.user):
		frappe.throw(_("You do not have access to this Company."), frappe.PermissionError)


def resolve_salesperson_performance_read_scope(filters=None, *, user: str | None = None) -> frappe._dict:
	"""Bind Salesperson Performance reads to the current reader's Company/Branch scope."""
	user = user or getattr(getattr(frappe, "session", None), "user", "Administrator")
	value = frappe.parse_json(filters) if isinstance(filters, str) else dict(filters or {})
	company = cstr(value.get("company") or _default_company()).strip()
	branch = cstr(value.get("branch") or "").strip()
	_assert_company_access(company, user=user)

	scope = get_operational_branch_scope(company, user=user)
	restricted = bool(scope.get("restricted"))
	allowed_branches = list(
		dict.fromkeys(
			cstr(candidate).strip()
			for candidate in scope.get("allowed_branches") or []
			if cstr(candidate).strip()
		)
	)
	if branch and restricted and branch not in allowed_branches:
		frappe.throw(
			_("You do not have active RetailEdge Branch access to Branch {0}.").format(branch),
			frappe.PermissionError,
		)

	value["company"] = company
	value["branch"] = branch
	value["_branch_scope_restricted"] = restricted
	value["_allowed_branches"] = allowed_branches
	value["_branch_scope_source"] = scope.get("source")
	if not branch and restricted and len(allowed_branches) == 1:
		value["branch"] = allowed_branches[0]
	return frappe._dict(value)


def _salesperson_invoice_filters(filters) -> dict[str, Any] | None:
	"""Translate validated operating scope into native Sales Invoice filters."""
	branch_field = (
		"retailedge_branch"
		if has_field("Sales Invoice", "retailedge_branch")
		else ("branch" if has_field("Sales Invoice", "branch") else None)
	)
	branch = cstr(filters.get("branch") or "").strip()
	restricted = bool(filters.get("_branch_scope_restricted"))
	allowed_branches = list(filters.get("_allowed_branches") or [])
	query = {"docstatus": 1, "company": filters.company}
	if branch:
		if not branch_field:
			return None
		query[branch_field] = branch
	elif restricted:
		if not branch_field or not allowed_branches:
			return None
		query[branch_field] = ["in", allowed_branches]
	return query


def get_salesperson_performance_branch_options(company: str = "", *, user: str | None = None) -> list[str]:
	"""Return Branch options under the same scope authority as the aggregate query."""
	user = user or getattr(getattr(frappe, "session", None), "user", "Administrator")
	scoped = resolve_salesperson_performance_read_scope({"company": company}, user=user)
	if scoped.get("_branch_scope_restricted"):
		return list(scoped.get("_allowed_branches") or [])
	if not frappe.db.exists("DocType", "Branch"):
		return []
	query_filters = {}
	if frappe.get_meta("Branch").has_field("company"):
		query_filters["company"] = scoped.get("company")
	rows = frappe.get_list(
		"Branch",
		filters=query_filters,
		fields=["name"],
		order_by="name asc",
		limit_page_length=0,
	)
	return [cstr(row.get("name")).strip() for row in rows if cstr(row.get("name")).strip()]


@frappe.whitelist()
def get_salesperson_performance(filters=None):
	return _build_salesperson_performance(filters)


def _build_salesperson_performance(filters=None, *, all_filtered: bool = False):
	"""Read the complete authorized invoice population before allocation and pagination.

	Only the governed dashboard file service requests all filtered rows; the
	whitelisted data endpoint always remains paginated.
	"""
	assert_can_access_branch_performance(frappe.session.user)
	if not frappe.has_permission("Sales Invoice", "read"):
		frappe.throw(_("You do not have permission to view Sales Invoices."), frappe.PermissionError)
	filters = frappe.parse_json(filters) if isinstance(filters, str) else dict(filters or {})

	preset = filters.get("date_range_preset")
	if preset and preset != "Custom Period":
		from retailedge.reporting.date_ranges import get_preset_dates

		preset_from, preset_to = get_preset_dates(preset)
		if preset_from and preset_to:
			filters["from_date"] = str(preset_from)
			filters["to_date"] = str(preset_to)

	from_date = filters.get("from_date") or get_first_day(nowdate())
	to_date = filters.get("to_date") or nowdate()
	if getdate(from_date) > getdate(to_date):
		frappe.throw(_("From Date cannot be after To Date."))
	filters = resolve_salesperson_performance_read_scope(filters)
	company = filters.company
	invoices = _get_permitted_performance_invoices(filters, from_date=from_date, to_date=to_date)

	invoice_names = [str(row.name) for row in invoices]
	allocations = get_sales_team_allocations(invoice_names)
	item_context = _get_invoice_item_context(
		invoice_names,
		item=cstr(filters.get("item") or "").strip(),
		item_group=cstr(filters.get("item_group") or "").strip(),
	)
	all_rows = allocate_salesperson_invoice_rows(
		invoices,
		allocations=allocations,
		item_context=item_context,
		salesperson_filter=cstr(filters.get("salesperson") or "").strip(),
	)

	summary = _salesperson_summary(all_rows)
	requested_limit = int(filters.get("limit") or 50)
	limit = len(all_rows) if all_filtered else min(max(1, requested_limit), MAX_PAGE_SIZE)
	offset = 0 if all_filtered else max(0, int(filters.get("offset") or 0))
	rows = all_rows if all_filtered else all_rows[offset : offset + limit]
	return {
		"summary": summary,
		"rows": rows,
		"limit": limit,
		"offset": offset,
		"total_rows": len(all_rows),
		"company": company,
		"metadata": {
			"sales_truth": "Submitted ERPNext Sales Invoice",
			"salesperson_truth": "ERPNext Sales Team allocation percentages",
			"item_filter_basis": "Matching invoices qualify; invoice amounts remain whole-invoice allocations.",
			"allocation_rule": "Positive percentages are respected; residual is unallocated; zero/missing allocations split evenly; invoices without Sales Team are unassigned",
		},
	}


def _get_permitted_performance_invoices(filters, *, from_date, to_date):
	query = _salesperson_invoice_filters(filters)
	if query is None:
		return []
	query["posting_date"] = ["between", [from_date, to_date]]
	if filters.get("customer"):
		query["customer"] = filters.customer
	invoices = list(
		iter_named_rows(
			lambda **kwargs: frappe.get_list("Sales Invoice", **kwargs),
			filters=query,
			fields=[
				"name", "posting_date", "creation", "customer", "grand_total",
				"discount_amount", "net_total", "outstanding_amount", "status",
			],
			batch_size=INVOICE_BATCH_SIZE,
		)
	)
	# Preserve the previous independent item and item-group membership tests.
	# The selected invoice's financial amounts are not apportioned to its lines.
	for filter_name, fieldname in (("item", "item_code"), ("item_group", "item_group")):
		if filters.get(filter_name):
			matches = _read_sales_invoice_children(
				"Sales Invoice Item",
				[row.name for row in invoices],
				fields=["parent"],
				filters={fieldname: filters.get(filter_name)},
			)
			parents = {row.parent for row in matches}
			invoices = [row for row in invoices if row.name in parents]
	invoices.sort(key=lambda row: (str(row.posting_date), str(row.creation), str(row.name)), reverse=True)
	return invoices


def _get_invoice_item_context(
	invoice_names: list[str], *, item: str = "", item_group: str = ""
) -> dict[str, dict[str, Any]]:
	if not invoice_names:
		return {}
	query_filters: dict[str, Any] = {
		"parent": ["in", invoice_names],
		"parenttype": "Sales Invoice",
	}
	if item:
		query_filters["item_code"] = item
	if item_group:
		query_filters["item_group"] = item_group
	rows = _read_sales_invoice_children(
		"Sales Invoice Item",
		invoice_names,
		filters=query_filters,
		fields=["parent", "item_code", "qty"],
	)
	context: dict[str, dict[str, Any]] = {}
	for row in rows:
		invoice = str(row.parent)
		bucket = context.setdefault(invoice, {"items": set(), "total_qty": 0.0})
		if row.get("item_code"):
			bucket["items"].add(str(row.item_code))
		bucket["total_qty"] += flt(row.get("qty"))
	return {
		invoice: {
			"items": ", ".join(sorted(bucket["items"])),
			"total_qty": flt(bucket["total_qty"]),
		}
		for invoice, bucket in context.items()
	}


def allocate_salesperson_invoice_rows(
	invoices: list[frappe._dict] | list[dict[str, Any]],
	*,
	allocations: dict[str, list[tuple[str, float]]],
	item_context: dict[str, dict[str, Any]] | None = None,
	salesperson_filter: str = "",
) -> list[dict[str, Any]]:
	"""Expand invoice amounts into salesperson rows using the shared allocation contract."""
	item_context = item_context or {}
	rows: list[dict[str, Any]] = []
	for invoice in invoices:
		invoice_name = str(invoice.get("name") or "")
		resolved_allocations = allocations.get(invoice_name)
		if resolved_allocations is None:
			resolved_allocations = resolve_sales_team_allocations([], invoice=invoice_name)
		for salesperson, weight in resolved_allocations:
			if salesperson_filter and salesperson != salesperson_filter:
				continue
			items = item_context.get(invoice_name) or {}
			rows.append(
				{
					"salesperson": salesperson,
					"sales_invoice": invoice_name,
					"posting_date": invoice.get("posting_date"),
					"customer": invoice.get("customer"),
					"items": items.get("items") or "",
					"total_qty": flt(items.get("total_qty")) * weight,
					"allocation_percentage": weight * 100.0,
					"gross_amount": flt(invoice.get("grand_total")) * weight,
					"discount": flt(invoice.get("discount_amount")) * weight,
					"net_amount": flt(invoice.get("net_total")) * weight,
					"outstanding_amount": flt(invoice.get("outstanding_amount")) * weight,
					"payment_status": invoice.get("status") or "",
				}
			)
	return rows


def _salesperson_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
	invoice_names = {str(row.get("sales_invoice") or "") for row in rows if row.get("sales_invoice")}
	gross_sales = sum(flt(row.get("gross_amount")) for row in rows)
	total_invoices = len(invoice_names)
	return {
		"gross_sales": gross_sales,
		"net_sales": sum(flt(row.get("net_amount")) for row in rows),
		"total_invoices": total_invoices,
		"total_discount": sum(flt(row.get("discount")) for row in rows),
		"total_outstanding": sum(flt(row.get("outstanding_amount")) for row in rows),
		"avg_invoice_value": gross_sales / total_invoices if total_invoices else 0.0,
	}


@frappe.whitelist()
def get_salesperson_dashboard_options():
	"""Return backward-compatible dashboard defaults without broad master preloading."""
	assert_can_access_branch_performance(frappe.session.user)
	company = _default_company() or "RetailEdge Tenant"
	branches = get_salesperson_performance_branch_options(company) if company != "RetailEdge Tenant" else []
	default_filters = {
		"company": company if company != "RetailEdge Tenant" else "",
		"date_range_preset": "This Month",
		"from_date": get_first_day(nowdate()),
		"to_date": nowdate(),
		"branch": "",
		"salesperson": "",
		"customer": "",
		"item": "",
		"limit": 50,
		"offset": 0,
	}
	user_fullname = frappe.db.get_value("User", frappe.session.user, "full_name") or frappe.session.user
	active_branch = ""
	try:
		from retailedge.branch_context import resolve_retailedge_branch_context

		branch_ctx = resolve_retailedge_branch_context(user=frappe.session.user, company=company)
		if branch_ctx and branch_ctx.get("branch"):
			active_branch = branch_ctx.get("branch")
	except (frappe.PermissionError, frappe.DoesNotExistError):
		active_branch = ""

	return {
		"branches": branches,
		"salespeople": [],
		"default_filters": default_filters,
		"tenant_name": company,
		"branch_name": active_branch or (branches[0] if branches else ""),
		"user_name": user_fullname,
	}
