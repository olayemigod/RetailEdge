"""Internal, read-only historical stock evidence foundation for Stock Count."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Sequence

import frappe
from erpnext.stock.doctype.inventory_dimension.inventory_dimension import get_inventory_dimensions
from erpnext.stock.utils import get_stock_balance
from frappe import _
from frappe.model import get_permitted_fields
from frappe.utils import cint, get_datetime, now_datetime

from retailedge.cost_visibility import should_hide_cost_price
from retailedge.guided_entry_context import (
	resolve_guided_branch,
	resolve_guided_company,
	validate_guided_branch_warehouse,
)


def resolve_count_cutoff(as_at_date: date | str) -> datetime:
	"""Use one site-local cutoff, with no caller-supplied posting time."""
	if isinstance(as_at_date, datetime):
		frappe.throw(_("Enter an As at Date without a time."))
	try:
		if isinstance(as_at_date, date):
			business_date = as_at_date
		elif isinstance(as_at_date, str):
			business_date = date.fromisoformat(as_at_date)
			if business_date.isoformat() != as_at_date:
				raise ValueError
		else:
			raise ValueError
	except ValueError:
		frappe.throw(_("Enter a valid As at Date."))
	now = now_datetime()
	if business_date > now.date():
		frappe.throw(_("As at Date cannot be in the future."))
	if business_date == now.date():
		return now
	return datetime.combine(business_date, time.max)


def _require_read(doctype: str, name: str | None = None) -> None:
	if not frappe.has_permission(doctype, "read", doc=name):
		frappe.throw(_("You do not have permission to read {0}.").format(doctype), frappe.PermissionError)


def _prepare_scope(company, branch, warehouse, as_at_date, item_codes, frozen_cutoff):
	cutoff = resolve_count_cutoff(as_at_date)
	if frozen_cutoff is not None:
		stored_cutoff = get_datetime(frozen_cutoff)
		if stored_cutoff.date() != cutoff.date() or stored_cutoff > cutoff:
			frappe.throw(_("The saved stock balance cutoff is invalid. Start a new recount."))
		cutoff = stored_cutoff
	if not all(isinstance(v, str) and v.strip() for v in (company, branch, warehouse)):
		frappe.throw(_("Company, Branch and Warehouse are required."))
	company, branch, warehouse = company.strip(), branch.strip(), warehouse.strip()
	if not isinstance(item_codes, (list, tuple)) or not item_codes:
		frappe.throw(_("Select at least one item to count."))
	if not all(isinstance(code, str) and code.strip() for code in item_codes):
		frappe.throw(_("Select valid items to count."))
	codes = [code.strip() for code in item_codes]
	if len(set(codes)) != len(codes):
		frappe.throw(_("An item can appear only once in this count."))

	ledger_fields = _validate_location(company, branch, warehouse)
	return company, branch, warehouse, cutoff, codes, ledger_fields


def _validate_location(company, branch, warehouse):
	user = frappe.session.user
	if resolve_guided_company(company, user=user) != company:
		frappe.throw(_("Select your operating Company."), frappe.PermissionError)
	_require_read("Company", company)
	if resolve_guided_branch(company, branch, user=user, allow_blank_unrestricted=False) != branch:
		frappe.throw(_("Select a permitted Branch."), frappe.PermissionError)
	_require_read("Warehouse", warehouse)
	location = frappe.db.get_value("Warehouse", warehouse, ["company", "is_group", "disabled"], as_dict=True)
	if not location or location.get("company") != company or cint(location.get("is_group")) or cint(location.get("disabled")):
		frappe.throw(_("Select an enabled stock Warehouse in the selected Company."))
	validate_guided_branch_warehouse(company=company, branch=branch, warehouse=warehouse, user=user)
	_require_read("Stock Ledger Entry")
	ledger_fields = set(get_permitted_fields("Stock Ledger Entry", user=user, permission_type="read"))
	if "qty_after_transaction" not in ledger_fields:
		frappe.throw(_("You do not have permission to view stock quantities."), frappe.PermissionError)
	if get_inventory_dimensions():
		frappe.throw(_("Stock Count for configured inventory dimensions is not yet supported."))
	return ledger_fields


def _read_items(codes, *, batch_only=False, serial_only=False):
	# Validate every selected identity before fetching any native balances.
	user = frappe.session.user
	item_fields = set(get_permitted_fields("Item", user=user, permission_type="read"))
	if not {"item_name", "stock_uom"}.issubset(item_fields):
		frappe.throw(_("You do not have permission to view item names and stock units."), frappe.PermissionError)
	items = []
	for code in codes:
		_require_read("Item", code)
		item = frappe.db.get_value(
			"Item", code, ["item_name", "stock_uom", "is_stock_item", "disabled", "has_batch_no", "has_serial_no"],
			as_dict=True,
		)
		if not item or not cint(item.get("is_stock_item")) or cint(item.get("disabled")) or not item.get("stock_uom"):
			frappe.throw(_("Item {0} is not an enabled stock item with a stock unit.").format(code))
		if batch_only:
			if not cint(item.get("has_batch_no")) or cint(item.get("has_serial_no")):
				frappe.throw(_("Item {0} is not a batch-only stock item.").format(code))
		elif serial_only:
			if not cint(item.get("has_serial_no")):
				frappe.throw(_("Item {0} does not require a serial count.").format(code))
		elif cint(item.get("has_batch_no")) or cint(item.get("has_serial_no")):
			frappe.throw(_("Item {0} requires a serial or batch count.").format(code))
		items.append({"item_code": code, "item_name": item.get("item_name") or code, "stock_uom": item["stock_uom"]})

	return items


def read_count_baseline(
	*, company: str, branch: str, warehouse: str, as_at_date: date | str, item_codes: Sequence[str],
	frozen_cutoff: datetime | str | None = None,
	include_costs: bool = True,
) -> dict:
	"""Read selected ordinary items at one cutoff; not an RPC or posting API.

	The caller must separately enforce the eventual count document's lifecycle,
	scope, and permissions. Do not use this helper to claim a complete warehouse
	inventory, resolve serial/batch/dimension identities, or authorize adjustment.
	"""
	company, branch, warehouse, cutoff, codes, ledger_fields = _prepare_scope(
		company, branch, warehouse, as_at_date, item_codes, frozen_cutoff,
	)
	show_costs = include_costs and "valuation_rate" in ledger_fields and not should_hide_cost_price(user=frappe.session.user)
	items = _read_items(codes)

	posting_date, posting_time = cutoff.date().isoformat(), cutoff.time().isoformat()
	for row in items:
		balance = get_stock_balance(
			row["item_code"], warehouse, posting_date, posting_time, with_valuation_rate=show_costs,
		)
		if show_costs:
			row["system_qty"], row["valuation_rate"] = balance
		else:
			row["system_qty"] = balance

	return {
		"company": company,
		"branch": branch,
		"warehouse": warehouse,
		"as_at_date": posting_date,
		"cutoff": cutoff.isoformat(),
		"show_costs": show_costs,
		"items": items,
	}
