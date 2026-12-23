from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt, get_first_day, today

from retailedge.cost_visibility import should_hide_cost_price
from retailedge.reporting_batches import batched_names
from retailedge.sales_reporting import (
	SALES_CHILD_BATCH_SIZE,
	_assert_report_access,
	_coerce_filters,
	_get_permitted_invoice_headers,
	_read_sales_invoice_children,
	_validate_filters,
)

MAX_LEAKAGE_EVIDENCE_ROWS = 100


@frappe.whitelist()
def get_margin_leakage_evidence(
	item_code: str,
	filters: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
	"""Return complete selected-invoice evidence and an exact matching-invoice count."""
	item_code = str(item_code or "").strip()
	if not item_code:
		frappe.throw(_("Item is required."))
	filters = _coerce_filters(filters)
	filters.item_code = item_code
	if not filters.get("company"):
		filters.company = str(frappe.defaults.get_user_default("Company") or "").strip()
	filters.from_date = str(filters.get("from_date") or get_first_day(today()))
	filters.to_date = str(filters.get("to_date") or today())
	_validate_filters(filters)
	_assert_report_access(filters)
	if should_hide_cost_price():
		raise frappe.PermissionError(_("Your current RetailEdge cost-visibility policy does not allow margin evidence."))

	headers = _get_permitted_invoice_headers(filters)
	invoice_names = [row.name for row in headers]
	if not invoice_names:
		return _empty_response(item_code, filters)

	# Count matching authorized parents in bounded groups. A grouped query
	# returns at most one row per parent, regardless of child-line fan-out.
	item_filters = {"item_code": item_code}
	for field in ("item_group", "warehouse"):
		if filters.get(field):
			item_filters[field] = filters.get(field)
	matching = set()
	for batch in batched_names(invoice_names, SALES_CHILD_BATCH_SIZE):
		invoice_rows = frappe.get_all(
			"Sales Invoice Item",
			filters={**item_filters, "parent": ["in", batch], "parenttype": "Sales Invoice"},
			fields=["parent"],
			group_by="parent",
			order_by="parent desc",
			limit=len(batch),
		)
		matching.update(str(row.parent) for row in invoice_rows)
	matching_names = sorted(matching, reverse=True)
	evidence_invoice_names = matching_names[:MAX_LEAKAGE_EVIDENCE_ROWS]
	if not evidence_invoice_names:
		return _empty_response(item_code, filters)

	rows = _read_sales_invoice_children(
		"Sales Invoice Item",
		evidence_invoice_names,
		filters=item_filters,
		fields=[
			"parent",
			"item_code",
			"item_name",
			"qty",
			"stock_qty",
			"base_net_amount",
			"incoming_rate",
			"base_price_list_rate",
		],
	)
	header_map = {row.name: row for row in headers}
	evidence = _aggregate_invoice_evidence(rows, header_map)
	evidence.sort(key=lambda row: row["invoice"], reverse=True)

	return {
		"item_code": item_code,
		"item_name": rows[0].item_name if rows else item_code,
		"rows": evidence,
		"row_count": len(evidence),
		"matching_invoice_count": len(matching_names),
		"truncated": cint(len(matching_names) > MAX_LEAKAGE_EVIDENCE_ROWS),
		"limit": MAX_LEAKAGE_EVIDENCE_ROWS,
		"scope": {
			"company": filters.company,
			"branch": str(filters.get("branch") or ""),
			"from_date": filters.from_date,
			"to_date": filters.to_date,
		},
	}


def _aggregate_invoice_evidence(
	rows: list[frappe._dict],
	header_map: dict[str, frappe._dict],
) -> list[dict[str, Any]]:
	buckets: dict[str, dict[str, Any]] = {}
	for row in rows:
		invoice = str(row.parent)
		header = header_map.get(invoice) or frappe._dict()
		bucket = buckets.setdefault(
			invoice,
			{
				"invoice": invoice,
				"posting_date": header.get("posting_date"),
				"customer": header.get("customer_name") or header.get("customer") or "",
				"branch": header.get("branch") or "",
				"qty": 0.0,
				"net_sales": 0.0,
				"cost_of_sales": 0.0,
				"price_list_value": 0.0,
				"line_count": 0,
				"missing_recorded_cost": False,
				"route": f"/app/sales-invoice/{invoice}",
			},
		)
		qty = flt(row.stock_qty)
		net_sales = flt(row.base_net_amount)
		incoming_rate = flt(row.incoming_rate)
		bucket["qty"] += qty
		bucket["net_sales"] += net_sales
		bucket["cost_of_sales"] += incoming_rate * qty
		bucket["price_list_value"] += flt(row.base_price_list_rate) * flt(row.qty)
		bucket["line_count"] += 1
		if net_sales > 0 and incoming_rate <= 0:
			bucket["missing_recorded_cost"] = True

	evidence: list[dict[str, Any]] = []
	for bucket in buckets.values():
		net_sales = flt(bucket["net_sales"])
		profit = net_sales - flt(bucket["cost_of_sales"])
		price_list_value = flt(bucket["price_list_value"])
		bucket["gross_profit"] = profit
		bucket["gross_margin_percent"] = (profit / net_sales * 100.0) if net_sales > 0 else 0.0
		bucket["effective_discount_percent"] = (
			(price_list_value - net_sales) / abs(price_list_value) * 100.0
			if price_list_value > 0
			else None
		)
		evidence.append(bucket)
	return evidence


def _empty_response(item_code: str, filters: frappe._dict) -> dict[str, Any]:
	return {
		"item_code": item_code,
		"item_name": item_code,
		"rows": [],
		"row_count": 0,
		"matching_invoice_count": 0,
		"truncated": 0,
		"limit": MAX_LEAKAGE_EVIDENCE_ROWS,
		"scope": {
			"company": filters.company,
			"branch": str(filters.get("branch") or ""),
			"from_date": filters.from_date,
			"to_date": filters.to_date,
		},
	}
