from __future__ import annotations

from collections import defaultdict
from math import ceil
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from retailedge.branch_context import (
	BRANCH_FIELD_CANDIDATES,
	has_field,
	resolve_branch_from_warehouse,
)
from retailedge.operating_context import get_operational_branch_scope, validate_operating_branch
from retailedge.reporting_batches import batched_names, iter_named_rows
from retailedge.reporting_capabilities import require_report_view_access
from retailedge.stock_movement_filters import branch_query, warehouse_query

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
MAX_LINK_RESULTS = 20
INVOICE_BATCH_SIZE = 500
# Retained for legacy consumers with their own ceilings until those are migrated.
MAX_INVOICE_SCAN_ROWS = 2000
SALES_CHILD_BATCH_SIZE = 500
MAX_ITEM_SCAN_ROWS = 10000
MAX_SALES_TEAM_ROWS = 5000
MAX_VISUAL_TREND_ROWS = 800
MAX_VISUAL_BRANCH_ROWS = 500
NO_BRANCH_SCOPE_SENTINEL = "__never__"


def _report_context_defaults() -> dict[str, Any]:
	user = frappe.session.user
	company = str(frappe.defaults.get_user_default("Company") or "").strip()
	branch = ""
	if company and frappe.has_permission("Company", "read", doc=company):
		candidate = str(
			frappe.defaults.get_user_default("RetailEdge Branch")
			or frappe.defaults.get_user_default("Branch")
			or ""
		).strip()
		branch = _resolve_context_branch(company=company, candidate=candidate, user=user)

	today = nowdate()
	return {
		"company": company,
		"from_date": f"{today[:7]}-01",
		"to_date": today,
		"branch": branch,
		"customer": "",
		"item_code": "",
		"item_group": "",
		"salesperson": "",
		"warehouse": "",
		"status": "",
		"invoice_kind": "All",
		"page_size": DEFAULT_PAGE_SIZE,
	}


@frappe.whitelist()
def get_sales_reporting_context() -> dict[str, Any]:
	"""Return compact defaults shared by RetailEdge sales reporting pages."""
	require_report_view_access("sales-invoice-register")
	defaults = _report_context_defaults()
	user = frappe.session.user
	company = defaults.get("company")
	return {
		"default_filters": defaults,
		"tenant_name": company,
		"branch_name": defaults.get("branch"),
		"user_name": frappe.db.get_value("User", user, "full_name") or user,
		"company_currency": _company_currency(company) if company else "",
		"limits": {
			"invoice_batch_size": INVOICE_BATCH_SIZE,
			"item_batch_size": SALES_CHILD_BATCH_SIZE,
			"page_size": MAX_PAGE_SIZE,
			"link_results": MAX_LINK_RESULTS,
		},
	}


@frappe.whitelist()
def search_sales_reporting_options(
	kind: str,
	txt: str = "",
	company: str = "",
	branch: str = "",
	item_group: str = "",
	from_date: str = "",
	to_date: str = "",
) -> list[dict[str, str]]:
	"""Permission-aware, bounded Link searches for Sales reporting pages."""
	require_report_view_access("sales-invoice-register")
	kind = str(kind or "").strip().lower()
	txt = str(txt or "").strip()
	company = str(company or frappe.defaults.get_user_default("Company") or "").strip()
	branch = str(branch or "").strip()
	item_group = str(item_group or "").strip()
	from_date = str(from_date or "").strip()
	to_date = str(to_date or "").strip()

	if kind == "branch":
		rows = branch_query("Branch", txt, "name", 0, MAX_LINK_RESULTS, {"company": company})
		return [{"value": row[0], "label": row[0]} for row in rows]
	if kind == "warehouse":
		rows = warehouse_query(
			"Warehouse",
			txt,
			"name",
			0,
			MAX_LINK_RESULTS,
			{"company": company, "branch": branch},
		)
		return [{"value": row[0], "label": row[0]} for row in rows]
	if kind == "company":
		return _search_named("Company", txt)
	if kind == "mode_of_payment":
		return _search_named("Mode of Payment", txt)
	if kind in {"customer", "salesperson"}:
		if not company:
			return []
		scope_filters = _sales_option_invoice_filters(
			company=company,
			branch=branch,
			from_date=from_date,
			to_date=to_date,
		)
		if kind == "customer":
			return _search_sales_customers(txt, scope_filters)
		return _search_salespeople(txt, scope_filters)
	if kind == "item_group":
		return _search_named("Item Group", txt)
	if kind == "item":
		item_filters: dict[str, Any] = {"disabled": 0}
		if item_group:
			item_filters["item_group"] = item_group
		rows = frappe.get_list(
			"Item",
			filters=item_filters,
			or_filters={"name": ["like", f"%{txt}%"], "item_name": ["like", f"%{txt}%"]},
			fields=["name", "item_name", "item_group", "stock_uom"],
			order_by="name asc",
			limit=MAX_LINK_RESULTS,
		)
		return [
			{
				"value": row.name,
				"label": row.item_name or row.name,
				"description": " · ".join(
					value for value in (row.name, row.item_group, row.stock_uom) if value
				),
				"item_group": row.item_group or "",
			}
			for row in rows
		]
	frappe.throw(_("Unsupported Sales reporting search type."))


def _sales_option_invoice_filters(
	*,
	company: str,
	branch: str = "",
	from_date: str = "",
	to_date: str = "",
) -> dict[str, Any]:
	"""Return permission-safe Sales Invoice scope shared by Customer/Salesperson selectors."""
	_assert_named_read("Company", company)
	scope = frappe._dict({"company": company, "branch": branch})
	branch_field, branch_condition = _invoice_branch_scope(scope)
	filters: dict[str, Any] = {"docstatus": 1, "company": company}
	if bool(from_date) != bool(to_date):
		frappe.throw(_("From Date and To Date must both be supplied for scoped Sales options."))
	if from_date and to_date:
		if getdate(from_date) > getdate(to_date):
			frappe.throw(_("From Date cannot be after To Date."))
		filters["posting_date"] = ["between", [from_date, to_date]]
	if branch_field and branch_condition is not None:
		filters[branch_field] = branch_condition
	return filters


def _search_sales_customers(txt: str, invoice_filters: dict[str, Any]) -> list[dict[str, str]]:
	"""Search only Customers visible through permission-filtered submitted Sales Invoices."""
	rows = frappe.get_list(
		"Sales Invoice",
		filters=invoice_filters,
		or_filters={
			"customer": ["like", f"%{txt}%"],
			"customer_name": ["like", f"%{txt}%"],
		},
		fields=["customer", "customer_name"],
		group_by="customer, customer_name",
		order_by="customer_name asc, customer asc",
		limit=MAX_LINK_RESULTS,
	)
	names = [str(row.customer or "").strip() for row in rows if row.get("customer")]
	if not names:
		return []
	customer_rows = frappe.get_list(
		"Customer",
		filters={"name": ["in", names]},
		fields=["name", "customer_name", "customer_group"],
		order_by="customer_name asc, name asc",
		limit=MAX_LINK_RESULTS,
	)
	permitted = {row.name: row for row in customer_rows}
	result: list[dict[str, str]] = []
	for row in rows:
		customer = str(row.customer or "").strip()
		master = permitted.get(customer)
		if not master:
			continue
		label = master.customer_name or row.customer_name or customer
		result.append(
			{
				"value": customer,
				"label": label,
				"description": " · ".join(value for value in (customer, master.customer_group) if value),
			}
		)
	return result[:MAX_LINK_RESULTS]


def _search_salespeople(txt: str, invoice_filters: dict[str, Any]) -> list[dict[str, str]]:
	"""Search Sales Team members only after permission-filtered Sales Invoice parents are known."""
	invoice_names = [
		row.name
		for row in iter_named_rows(
			lambda **kwargs: frappe.get_list("Sales Invoice", **kwargs),
			filters=invoice_filters,
			fields=["name"],
			batch_size=INVOICE_BATCH_SIZE,
		)
	]
	candidates = set()
	for batch in batched_names(invoice_names, INVOICE_BATCH_SIZE):
		for row in iter_named_rows(
			lambda **kwargs: frappe.get_all("Sales Team", **kwargs),
			filters={
				"parenttype": "Sales Invoice",
				"parent": ["in", batch],
				"sales_person": ["like", f"%{txt}%"],
			},
			fields=["name", "sales_person"],
			batch_size=INVOICE_BATCH_SIZE,
		):
			if row.get("sales_person"):
				candidates.add(str(row.sales_person).strip())

	# Limit the returned Link choices, not the invoice membership or the
	# candidate set before native Sales Person permissions are applied.
	salespeople = set()
	for batch in batched_names(sorted(candidates), INVOICE_BATCH_SIZE):
		rows = frappe.get_list(
			"Sales Person",
			filters=[
				["Sales Person", "name", "in", batch],
				["Sales Person", "enabled", "=", 1],
			],
			fields=["name"],
			order_by="name asc",
			limit_page_length=0,
		)
		salespeople.update(row.name for row in rows)
	return [
		{"value": name, "label": name}
		for name in sorted(salespeople, key=lambda name: (name.casefold(), name))[:MAX_LINK_RESULTS]
	]


def get_sales_visual_aggregates(filters: dict[str, Any] | str | None = None) -> dict[str, Any]:
	"""Return compact permission-aware sales aggregates for dashboard visualisation."""
	filters = _coerce_filters(filters)
	_validate_filters(filters)
	_assert_report_access(filters)
	branch_field, branch_condition = _invoice_branch_scope(filters)
	query_filters: dict[str, Any] = {
		"docstatus": 1,
		"company": filters.company,
		"posting_date": ["between", [filters.from_date, filters.to_date]],
	}
	if branch_field and branch_condition is not None:
		query_filters[branch_field] = branch_condition

	trend_rows = frappe.get_list(
		"Sales Invoice",
		filters=query_filters,
		fields=[
			"posting_date",
			"is_return",
			{"SUM": "base_net_total", "as": "net_total"},
			{"COUNT": "name", "as": "transactions"},
		],
		group_by="posting_date, is_return",
		order_by="posting_date asc",
		limit_page_length=MAX_VISUAL_TREND_ROWS + 1,
	)
	if len(trend_rows) > MAX_VISUAL_TREND_ROWS:
		frappe.throw(
			_("Sales trend is too large to load safely. Narrow the date range or add filters."),
			frappe.ValidationError,
		)
	trend = [
		{
			"posting_date": row.posting_date,
			"net_sales": -abs(flt(row.net_total)) if cint(row.is_return) else flt(row.net_total),
			"transactions": cint(row.transactions),
		}
		for row in trend_rows
	]

	branch_mix: list[dict[str, Any]] = []
	if not filters.get("branch") and branch_field:
		mix_rows = frappe.get_list(
			"Sales Invoice",
			filters=query_filters,
			fields=[
				branch_field,
				"is_return",
				{"SUM": "base_net_total", "as": "net_total"},
			],
			group_by=f"{branch_field}, is_return",
			order_by=f"{branch_field} asc",
			limit_page_length=MAX_VISUAL_BRANCH_ROWS + 1,
		)
		if len(mix_rows) > MAX_VISUAL_BRANCH_ROWS:
			frappe.throw(
				_("Branch sales mix is too large to load safely. Narrow the scope or select a Branch."),
				frappe.ValidationError,
			)
		aggregated: dict[str, float] = defaultdict(float)
		for row in mix_rows:
			label = str(row.get(branch_field) or _("Unattributed")).strip() or _("Unattributed")
			value = -abs(flt(row.net_total)) if cint(row.is_return) else flt(row.net_total)
			aggregated[label] += value
		branch_mix = [
			{"branch": label, "net_sales": value}
			for label, value in sorted(aggregated.items(), key=lambda item: (-item[1], item[0]))
		]

	return {
		"trend": trend,
		"branch_mix": branch_mix,
		"branch_mix_supported": bool(branch_field),
		"company_currency": _company_currency(filters.company),
		"scan": {
			"trend_rows": len(trend_rows),
			"trend_limit": MAX_VISUAL_TREND_ROWS,
			"branch_rows": len(mix_rows) if not filters.get("branch") and branch_field else 0,
			"branch_limit": MAX_VISUAL_BRANCH_ROWS,
		},
	}


@frappe.whitelist()
def get_sales_financial_summary(
	filters: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
	"""Return compact tax-inclusive Sales Invoice summary for financial dashboards."""
	filters = _coerce_filters(filters)
	_validate_filters(filters)
	_assert_report_access(filters)
	branch_field, branch_condition = _invoice_branch_scope(filters)
	query_filters: dict[str, Any] = {
		"docstatus": 1,
		"company": filters.company,
		"posting_date": ["between", [filters.from_date, filters.to_date]],
	}
	if filters.get("customer"):
		query_filters["customer"] = filters.customer
	if filters.get("status"):
		query_filters["status"] = filters.status
	invoice_kind = str(filters.get("invoice_kind") or "All").strip()
	if invoice_kind == "Sales":
		query_filters["is_return"] = 0
	elif invoice_kind == "Returns":
		query_filters["is_return"] = 1
	if branch_field and branch_condition is not None:
		query_filters[branch_field] = branch_condition

	rows = frappe.get_list(
		"Sales Invoice",
		filters=query_filters,
		fields=[
			"is_return",
			{"SUM": "base_grand_total", "as": "grand_total"},
			{"COUNT": "name", "as": "invoice_count"},
		],
		group_by="is_return",
		order_by="is_return asc",
		limit_page_length=3,
	)
	if len(rows) > 2:
		frappe.throw(
			_("Sales Invoice summary returned an unexpected aggregate shape."),
			frappe.ValidationError,
		)

	net_invoiced = sum(_signed_for_return(row.grand_total, cint(row.is_return)) for row in rows)
	invoice_count = sum(cint(row.invoice_count) for row in rows)
	return {
		"summary": [
			{"label": _("Net Invoiced"), "value": net_invoiced, "datatype": "Currency"},
			{"label": _("Invoices"), "value": invoice_count, "datatype": "Int"},
		],
		"company_currency": _company_currency(filters.company),
		"scan": {
			"aggregate_groups": len(rows),
			"group_limit": 2,
		},
	}


@frappe.whitelist()
def get_sales_by_item(
	filters: dict[str, Any] | str | None = None,
	page: int | str = 1,
	page_size: int | str = DEFAULT_PAGE_SIZE,
	sort: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
	from retailedge.report_sorting import apply_materialized_report_sort

	filters = _coerce_filters(filters)
	dataset = _build_sales_by_item_dataset(filters)
	apply_materialized_report_sort(dataset, sort, "sales-by-item")
	return _page_response(dataset, page=page, page_size=page_size)


@frappe.whitelist()
def get_sales_by_item_export(filters: dict[str, Any] | str | None = None) -> dict[str, Any]:
	filters = _coerce_filters(filters)
	dataset = _build_sales_by_item_dataset(filters)
	return _export_response(dataset)


@frappe.whitelist()
def get_sales_invoice_register(
	filters: dict[str, Any] | str | None = None,
	page: int | str = 1,
	page_size: int | str = DEFAULT_PAGE_SIZE,
	sort: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
	from retailedge.report_sorting import apply_materialized_report_sort

	filters = _coerce_filters(filters)
	dataset = _build_sales_invoice_register_dataset(filters)
	apply_materialized_report_sort(dataset, sort, "sales-invoice-register")
	return _page_response(dataset, page=page, page_size=page_size)


@frappe.whitelist()
def get_sales_invoice_register_export(filters: dict[str, Any] | str | None = None) -> dict[str, Any]:
	filters = _coerce_filters(filters)
	dataset = _build_sales_invoice_register_dataset(filters)
	return _export_response(dataset)


def _build_sales_by_item_dataset(filters: frappe._dict) -> dict[str, Any]:
	_validate_filters(filters)
	_assert_report_access(filters)
	headers = _get_permitted_invoice_headers(filters)
	headers = _filter_headers_by_salesperson(headers, filters.get("salesperson"))
	header_map = {row.name: row for row in headers}
	items = _get_invoice_items(list(header_map), filters)

	aggregated: dict[str, dict[str, Any]] = {}
	for row in items:
		header = header_map.get(row.parent)
		if not header:
			continue
		item_code = row.item_code
		bucket = aggregated.setdefault(
			item_code,
			{
				"item_code": item_code,
				"item_name": row.item_name or item_code,
				"item_group": row.item_group or "",
				"brand": row.brand or "",
				"stock_uom": row.stock_uom or "",
				"sold_qty": 0.0,
				"returned_qty": 0.0,
				"net_qty": 0.0,
				"sales_value": 0.0,
				"returns_value": 0.0,
				"net_sales": 0.0,
				"_invoices": set(),
			},
		)
		qty = flt(row.qty)
		value = flt(row.base_net_amount)
		is_return = cint(header.is_return)
		if is_return:
			bucket["returned_qty"] += abs(qty)
			bucket["returns_value"] += abs(value)
			bucket["net_qty"] -= abs(qty)
			bucket["net_sales"] -= abs(value)
		else:
			bucket["sold_qty"] += max(qty, 0)
			bucket["sales_value"] += value
			bucket["net_qty"] += qty
			bucket["net_sales"] += value
		bucket["_invoices"].add(row.parent)

	rows: list[dict[str, Any]] = []
	for bucket in aggregated.values():
		net_qty = flt(bucket["net_qty"])
		bucket["invoice_count"] = len(bucket.pop("_invoices"))
		bucket["average_selling_price"] = flt(bucket["net_sales"]) / net_qty if net_qty else 0.0
		rows.append(bucket)
	rows.sort(key=lambda row: (-flt(row.get("net_sales")), str(row.get("item_code") or "")))

	currency = _company_currency(filters.company)
	summary = [
		{
			"label": _("Net Sales"),
			"value": sum(flt(row["net_sales"]) for row in rows),
			"datatype": "Currency",
		},
		{
			"label": _("Sold Quantity"),
			"value": sum(flt(row["sold_qty"]) for row in rows),
			"datatype": "Float",
		},
		{
			"label": _("Returned Quantity"),
			"value": sum(flt(row["returned_qty"]) for row in rows),
			"datatype": "Float",
		},
		{"label": _("Net Quantity"), "value": sum(flt(row["net_qty"]) for row in rows), "datatype": "Float"},
		{"label": _("Items"), "value": len(rows), "datatype": "Int"},
	]
	return {
		"columns": _sales_by_item_columns(currency),
		"rows": rows,
		"summary": summary,
		"company_currency": currency,
		"scan": {
			"invoices": len(headers),
			"item_rows": len(items),
			"invoice_batch_size": INVOICE_BATCH_SIZE,
			"item_batch_size": SALES_CHILD_BATCH_SIZE,
		},
	}


def _matching_payment_amount(summary, mode):
	return sum(
		flt(payment["amount"])
		for payment in summary.get("payment_breakdown", [])
		if payment["mode_of_payment"] == mode
	)


def _build_sales_invoice_register_dataset(filters: frappe._dict) -> dict[str, Any]:
	_validate_filters(filters)
	_assert_report_access(filters)
	headers = _get_permitted_invoice_headers(filters)
	headers = _filter_headers_by_salesperson(headers, filters.get("salesperson"))

	if any(filters.get(field) for field in ("item_code", "item_group", "warehouse")):
		matching_items = _get_invoice_items([row.name for row in headers], filters)
		matching_parents = {row.parent for row in matching_items}
		headers = [row for row in headers if row.name in matching_parents]

	from retailedge.invoice_payment_summary import payment_columns, summaries_for_authorized_names

	payment_summaries = summaries_for_authorized_names([row.name for row in headers])
	mode = str(filters.get("mode_of_payment") or "").strip()
	if mode and not frappe.has_permission("Mode of Payment", "read", doc=mode):
		frappe.throw(_("You do not have access to this Mode of Payment."), frappe.PermissionError)
	matching = {name: _matching_payment_amount(summary, mode) for name, summary in payment_summaries.items()}
	if mode:
		headers = [row for row in headers if matching.get(row.name)]
	team_map = _salespeople_by_invoice([row.name for row in headers])
	currency = _company_currency(filters.company)
	outstanding_is_base = _outstanding_is_company_currency()
	rows = []
	for row in headers:
		is_return = cint(row.is_return)
		outstanding = flt(row.outstanding_amount)
		if not outstanding_is_base:
			outstanding *= flt(row.conversion_rate) or 1.0
		if payment_summaries.get(row.name, {}).get("outstanding_company_amount") is not None:
			outstanding = payment_summaries[row.name]["outstanding_company_amount"]
		if is_return and outstanding > 0:
			outstanding = -abs(outstanding)
		rows.append(
			{
				"invoice": row.name,
				**payment_columns(payment_summaries.get(row.name, {})),
				"matching_payment_amount": matching.get(row.name) if mode else None,
				"posting_date": row.posting_date,
				"customer": row.customer,
				"customer_name": row.customer_name or row.customer,
				"branch": row.get("branch") or "",
				"salespeople": ", ".join(team_map.get(row.name, [])),
				"invoice_type": _("Return") if is_return else _("Sale"),
				"transaction_currency": row.currency,
				"net_amount": _signed_for_return(row.base_net_total, is_return),
				"tax_amount": _signed_for_return(row.base_total_taxes_and_charges, is_return),
				"grand_total": _signed_for_return(row.base_grand_total, is_return),
				"outstanding": outstanding,
				"status": row.status or "",
				"return_against": row.return_against or "",
			}
		)
	rows.sort(
		key=lambda row: (str(row.get("posting_date") or ""), str(row.get("invoice") or "")), reverse=True
	)

	returns = [row for row in rows if row.get("invoice_type") == _("Return")]
	summary = [
		{
			"label": _("Net Sales"),
			"value": sum(flt(row["net_amount"]) for row in rows),
			"datatype": "Currency",
		},
		{
			"label": _("Net Invoiced"),
			"value": sum(flt(row["grand_total"]) for row in rows),
			"datatype": "Currency",
		},
		{"label": _("Invoices"), "value": len(rows), "datatype": "Int"},
		{
			"label": _("Returns"),
			"value": sum(abs(flt(row["grand_total"])) for row in returns),
			"datatype": "Currency",
		},
		{"label": _("Return Count"), "value": len(returns), "datatype": "Int"},
		{
			"label": _("Net Outstanding"),
			"value": sum(flt(row["outstanding"]) for row in rows),
			"datatype": "Currency",
		},
	]
	if mode:
		summary.append({"label": _("Matching Payment Amount"), "value": sum(flt(row["matching_payment_amount"]) for row in rows), "datatype": "Currency"})
	columns = _invoice_register_columns(currency)
	if mode:
		columns.append({"fieldname": "matching_payment_amount", "label": _("Matching Payment Amount"), "fieldtype": "Currency", "options": currency})
	return {
		"columns": columns,
		"rows": rows,
		"summary": summary,
		"company_currency": currency,
		"scan": {"invoices": len(headers), "invoice_batch_size": INVOICE_BATCH_SIZE},
	}


def _get_permitted_invoice_headers(filters: frappe._dict) -> list[frappe._dict]:
	branch_field, branch_condition = _invoice_branch_scope(filters)
	query_filters: dict[str, Any] = {
		"docstatus": 1,
		"company": filters.company,
		"posting_date": ["between", [filters.from_date, filters.to_date]],
	}
	if filters.get("customer"):
		query_filters["customer"] = filters.customer
	if filters.get("status"):
		query_filters["status"] = filters.status
	invoice_kind = str(filters.get("invoice_kind") or "All").strip()
	if invoice_kind == "Sales":
		query_filters["is_return"] = 0
	elif invoice_kind == "Returns":
		query_filters["is_return"] = 1
	if branch_field and branch_condition is not None:
		query_filters[branch_field] = branch_condition

	fields = [
		"name",
		"posting_date",
		"customer",
		"customer_name",
		"currency",
		"conversion_rate",
		"base_net_total",
		"base_total_taxes_and_charges",
		"base_grand_total",
		"outstanding_amount",
		"status",
		"is_return",
		"return_against",
	]
	if branch_field:
		fields.append(branch_field)
	rows = list(
		iter_named_rows(
			lambda **kwargs: frappe.get_list("Sales Invoice", **kwargs),
			filters=query_filters,
			fields=fields,
			batch_size=INVOICE_BATCH_SIZE,
		)
	)
	rows.sort(key=lambda row: (str(row.posting_date or ""), row.name), reverse=True)
	for row in rows:
		row["branch"] = row.get(branch_field) if branch_field else ""
	return rows


def _read_sales_invoice_children(doctype, invoice_names, *, fields, filters=None):
	"""Complete native child reads restricted to already-authorized invoice parents."""
	if doctype not in ("Sales Invoice Item", "Sales Team"):
		raise ValueError("Unsupported sales invoice child table")
	query = {**(filters or {}), "parenttype": "Sales Invoice"}
	projection = list(dict.fromkeys([*fields, "name", "parent", "idx"]))
	rows = [
		row
		for batch in batched_names(sorted(set(invoice_names)), SALES_CHILD_BATCH_SIZE)
		for row in iter_named_rows(
			lambda **kwargs: frappe.get_all(doctype, **kwargs),
			filters={**query, "parent": ["in", batch]},
			fields=projection,
			batch_size=SALES_CHILD_BATCH_SIZE,
		)
	]
	rows.sort(key=lambda row: (str(row.get("parent") or ""), cint(row.get("idx")), str(row.get("name") or "")))
	# Preserve the existing caller projection; paging identity is internal.
	return [frappe._dict({field: row.get(field) for field in fields}) for row in rows]


def _get_invoice_items(invoice_names: list[str], filters: frappe._dict) -> list[frappe._dict]:
	if not invoice_names:
		return []
	query_filters: dict[str, Any] = {}
	if filters.get("item_code"):
		query_filters["item_code"] = filters.item_code
	if filters.get("item_group"):
		query_filters["item_group"] = filters.item_group
	if filters.get("warehouse"):
		query_filters["warehouse"] = filters.warehouse
	return _read_sales_invoice_children(
		"Sales Invoice Item",
		invoice_names,
		filters=query_filters,
		fields=[
			"parent",
			"item_code",
			"item_name",
			"item_group",
			"brand",
			"stock_uom",
			"qty",
			"stock_qty",
			"base_net_amount",
			"warehouse",
		],
	)


def _filter_headers_by_salesperson(
	headers: list[frappe._dict], salesperson: str | None
) -> list[frappe._dict]:
	salesperson = str(salesperson or "").strip()
	if not salesperson or not headers:
		return headers
	rows = _read_sales_invoice_children(
		"Sales Team",
		[row.name for row in headers],
		filters={"sales_person": salesperson},
		fields=["parent"],
	)
	parents = {row.parent for row in rows}
	return [row for row in headers if row.name in parents]


def _salespeople_by_invoice(invoice_names: list[str]) -> dict[str, list[str]]:
	if not invoice_names:
		return {}
	rows = _read_sales_invoice_children(
		"Sales Team",
		invoice_names,
		fields=["parent", "sales_person", "idx"],
	)
	result: dict[str, list[str]] = defaultdict(list)
	for row in rows:
		if row.sales_person and row.sales_person not in result[row.parent]:
			result[row.parent].append(row.sales_person)
	return dict(result)


def _invoice_branch_scope(filters: frappe._dict) -> tuple[str | None, Any]:
	fieldname = _sales_invoice_branch_field()
	branch = str(filters.get("branch") or "").strip()
	user = frappe.session.user
	scope = get_operational_branch_scope(filters.company, user=user)
	restricted = bool(scope.get("restricted"))
	allowed = _allowed_scope_branches(scope)
	if branch:
		_validate_sales_branch(
			company=filters.company,
			branch=branch,
			user=user,
			scope=scope,
		)
		if not fieldname:
			frappe.throw(
				_(
					"Sales Invoice branch attribution is unavailable; this Branch filter cannot be applied safely."
				)
			)
		return fieldname, branch
	if not restricted:
		return fieldname, None
	if not fieldname:
		frappe.throw(
			_(
				"Sales Invoice branch attribution is unavailable; branch-restricted reporting cannot be applied safely."
			),
			frappe.PermissionError,
		)
	if not allowed:
		return fieldname, NO_BRANCH_SCOPE_SENTINEL
	if len(allowed) == 1:
		return fieldname, allowed[0]
	return fieldname, ["in", allowed]


def _resolve_context_branch(*, company: str, candidate: str, user: str) -> str:
	scope = get_operational_branch_scope(company, user=user)
	allowed = _allowed_scope_branches(scope)
	candidate = str(candidate or "").strip()
	if candidate:
		try:
			_validate_sales_branch(
				company=company,
				branch=candidate,
				user=user,
				scope=scope,
			)
			return candidate
		except (frappe.PermissionError, frappe.ValidationError):
			pass
	if scope.get("restricted") and len(allowed) == 1:
		return allowed[0]
	return ""


def _validate_sales_branch(
	*,
	company: str,
	branch: str,
	user: str,
	scope: dict[str, Any] | None = None,
) -> None:
	scope = scope or get_operational_branch_scope(company, user=user)
	if scope.get("restricted") and branch not in _allowed_scope_branches(scope):
		frappe.throw(
			_("You do not have active RetailEdge Branch access to Branch {0}.").format(branch),
			frappe.PermissionError,
		)
	validate_operating_branch(company=company, branch=branch, user=user, throw=True)


def _allowed_scope_branches(scope: dict[str, Any]) -> list[str]:
	return sorted(
		str(branch).strip()
		for branch in dict.fromkeys(scope.get("allowed_branches") or [])
		if str(branch or "").strip()
	)


def _sales_invoice_branch_field() -> str | None:
	seen: set[str] = set()
	for candidate in ("retailedge_branch", *BRANCH_FIELD_CANDIDATES):
		if candidate in seen:
			continue
		seen.add(candidate)
		if has_field("Sales Invoice", candidate):
			return candidate
	return None


def _assert_report_access(filters: frappe._dict) -> None:
	require_report_view_access("sales-invoice-register")
	if not frappe.has_permission("Sales Invoice", "read"):
		frappe.throw(_("You do not have permission to view Sales Invoices."), frappe.PermissionError)
	_assert_named_read("Company", filters.company)
	for doctype, fieldname in (
		("Customer", "customer"),
		("Item", "item_code"),
		("Item Group", "item_group"),
		("Sales Person", "salesperson"),
		("Warehouse", "warehouse"),
	):
		if filters.get(fieldname):
			_assert_named_read(doctype, filters.get(fieldname))
	branch = str(filters.get("branch") or "").strip()
	if branch:
		_validate_sales_branch(
			company=filters.company,
			branch=branch,
			user=frappe.session.user,
		)
	warehouse = str(filters.get("warehouse") or "").strip()
	if warehouse:
		warehouse_company = frappe.db.get_value("Warehouse", warehouse, "company")
		if warehouse_company != filters.company:
			frappe.throw(
				_("Warehouse {0} does not belong to Company {1}.").format(warehouse, filters.company)
			)
		resolved = resolve_branch_from_warehouse(warehouse, company=filters.company)
		resolved_branch = str(resolved.get("branch") or "").strip()
		if resolved_branch:
			_validate_sales_branch(
				company=filters.company,
				branch=resolved_branch,
				user=frappe.session.user,
			)
			if branch and resolved_branch != branch:
				frappe.throw(_("Warehouse {0} does not belong to Branch {1}.").format(warehouse, branch))
		elif branch:
			rows = warehouse_query(
				"Warehouse",
				warehouse,
				"name",
				0,
				MAX_LINK_RESULTS,
				{"company": filters.company, "branch": branch},
			)
			if not any(row and row[0] == warehouse for row in rows):
				frappe.throw(
					_("Warehouse {0} is outside Branch {1} scope.").format(warehouse, branch),
					frappe.PermissionError,
				)


def _assert_named_read(doctype: str, name: str) -> None:
	if not frappe.db.exists(doctype, name):
		frappe.throw(_("{0} {1} does not exist.").format(doctype, name))
	if not frappe.has_permission(doctype, "read", doc=name):
		frappe.throw(
			_("You do not have permission to use {0} {1}.").format(doctype, name), frappe.PermissionError
		)


def _validate_filters(filters: frappe._dict) -> None:
	for fieldname, label in (
		("company", _("Company")),
		("from_date", _("From Date")),
		("to_date", _("To Date")),
	):
		if not filters.get(fieldname):
			frappe.throw(_("{0} is required.").format(label))
	if getdate(filters.from_date) > getdate(filters.to_date):
		frappe.throw(_("From Date cannot be after To Date."))
	invoice_kind = str(filters.get("invoice_kind") or "All").strip()
	if invoice_kind not in {"All", "Sales", "Returns"}:
		frappe.throw(_("Invoice Type must be All, Sales, or Returns."))


def _page_response(dataset: dict[str, Any], *, page: int | str, page_size: int | str) -> dict[str, Any]:
	rows = list(dataset.get("rows") or [])
	resolved_page_size = _page_size(page_size)
	resolved_page = max(cint(page), 1)
	total_rows = len(rows)
	total_pages = max(1, ceil(total_rows / resolved_page_size))
	resolved_page = min(resolved_page, total_pages)
	start = (resolved_page - 1) * resolved_page_size
	end = start + resolved_page_size
	return {
		**dataset,
		"rows": rows[start:end],
		"pagination": {
			"page": resolved_page,
			"page_size": resolved_page_size,
			"total_rows": total_rows,
			"total_pages": total_pages,
			"has_previous": resolved_page > 1,
			"has_next": resolved_page < total_pages,
		},
	}


def _export_response(dataset: dict[str, Any]) -> dict[str, Any]:
	return {
		"columns": dataset.get("columns") or [],
		"rows": dataset.get("rows") or [],
		"summary": dataset.get("summary") or [],
		"company_currency": dataset.get("company_currency") or "",
		"scan": dataset.get("scan") or {},
	}


def _sales_by_item_columns(currency: str) -> list[dict[str, Any]]:
	return [
		{"fieldname": "item_code", "label": _("Item Code"), "fieldtype": "Link", "options": "Item"},
		{"fieldname": "item_name", "label": _("Item Name"), "fieldtype": "Data"},
		{"fieldname": "item_group", "label": _("Item Group"), "fieldtype": "Link", "options": "Item Group"},
		{"fieldname": "stock_uom", "label": _("UOM"), "fieldtype": "Link", "options": "UOM"},
		{"fieldname": "sold_qty", "label": _("Sold Qty"), "fieldtype": "Float"},
		{"fieldname": "returned_qty", "label": _("Returned Qty"), "fieldtype": "Float"},
		{"fieldname": "net_qty", "label": _("Net Qty"), "fieldtype": "Float"},
		{"fieldname": "sales_value", "label": _("Sales Value"), "fieldtype": "Currency", "options": currency},
		{
			"fieldname": "returns_value",
			"label": _("Returns Value"),
			"fieldtype": "Currency",
			"options": currency,
		},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "options": currency},
		{"fieldname": "invoice_count", "label": _("Invoices"), "fieldtype": "Int"},
		{
			"fieldname": "average_selling_price",
			"label": _("Avg Selling Price"),
			"fieldtype": "Currency",
			"options": currency,
		},
	]


def _invoice_register_columns(currency: str) -> list[dict[str, Any]]:
	return [
		{"fieldname": "invoice", "label": _("Invoice"), "fieldtype": "Link", "options": "Sales Invoice"},
		{"fieldname": "posting_date", "label": _("Posting Date"), "fieldtype": "Date"},
		{"fieldname": "customer", "label": _("Customer"), "fieldtype": "Link", "options": "Customer"},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data"},
		{"fieldname": "branch", "label": _("Branch"), "fieldtype": "Data"},
		{"fieldname": "salespeople", "label": _("Salespeople"), "fieldtype": "Data"},
		{"fieldname": "invoice_type", "label": _("Type"), "fieldtype": "Data"},
		{
			"fieldname": "transaction_currency",
			"label": _("Invoice Currency"),
			"fieldtype": "Link",
			"options": "Currency",
		},
		{"fieldname": "net_amount", "label": _("Net Amount"), "fieldtype": "Currency", "options": currency},
		{"fieldname": "tax_amount", "label": _("Tax"), "fieldtype": "Currency", "options": currency},
		{"fieldname": "grand_total", "label": _("Grand Total"), "fieldtype": "Currency", "options": currency},
		{"fieldname": "outstanding", "label": _("Outstanding"), "fieldtype": "Currency", "options": currency},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data"},
		{"fieldname": "payment_methods", "label": _("Payment Methods"), "fieldtype": "Data"},
		{"fieldname": "payment_status", "label": _("Payment Status"), "fieldtype": "Data"},
		{"fieldname": "payment_breakdown_text", "label": _("Payment Breakdown"), "fieldtype": "Data"},
		{
			"fieldname": "return_against",
			"label": _("Return Against"),
			"fieldtype": "Link",
			"options": "Sales Invoice",
		},
	]


def _signed_for_return(value: Any, is_return: int | bool) -> float:
	amount = flt(value)
	return -abs(amount) if is_return else amount


def _outstanding_is_company_currency() -> bool:
	field = frappe.get_meta("Sales Invoice").get_field("outstanding_amount")
	options = str(getattr(field, "options", "") or "")
	return options.startswith("Company:") or "company:default_currency" in options.lower()


def _company_currency(company: str) -> str:
	if not company:
		return ""
	return str(frappe.get_cached_value("Company", company, "default_currency") or "")


def _search_named(doctype: str, txt: str) -> list[dict[str, str]]:
	rows = frappe.get_list(
		doctype,
		filters={"name": ["like", f"%{txt}%"]},
		fields=["name"],
		order_by="name asc",
		limit=MAX_LINK_RESULTS,
	)
	return [{"value": row.name, "label": row.name} for row in rows]


def _coerce_filters(filters: dict[str, Any] | str | None) -> frappe._dict:
	if isinstance(filters, str):
		filters = frappe.parse_json(filters)
	return frappe._dict(filters or {})


def _page_size(value: Any) -> int:
	resolved = cint(value) or DEFAULT_PAGE_SIZE
	return max(25, min(resolved, MAX_PAGE_SIZE))

