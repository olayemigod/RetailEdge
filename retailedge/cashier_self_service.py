from __future__ import annotations

from collections import defaultdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import flt, getdate, nowdate

from retailedge.cash_custody import get_cash_custody_snapshot
from retailedge.cashier_context import get_current_cashier_context
from retailedge.invoice_payment_summary import collect_payment_breakdown, invoice_payment_summaries
from retailedge.operating_context import get_operating_context, resolve_operational_branch
from retailedge.pos_cashier_expense import _build_pos_closing_cashier_expense_summary
from retailedge.setup_roles import user_has_retailedge_role

RECENT_ACTIVITY_LIMIT = 50


def _assert_cashier_self_service_access() -> str:
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Please sign in to view your work activity."), frappe.PermissionError)
	if not user_has_retailedge_role("RetailEdgeCashier", user=user):
		frappe.throw(_("This page is available to RetailEdge cashiers."), frappe.PermissionError)
	return user


def _has_field(doctype: str, fieldname: str) -> bool:
	try:
		return bool(frappe.get_meta(doctype).has_field(fieldname))
	except Exception:
		return False


def _field_if_present(doctype: str, fieldname: str, fields: list[str]) -> None:
	if _has_field(doctype, fieldname):
		fields.append(fieldname)


def _safe_operating_context() -> dict[str, Any]:
	try:
		return get_operating_context() or {}
	except Exception:
		return {}


def _resolve_work_date(work_date: str = "") -> str:
	"""Resolve a cashier-selected business day without permitting future activity."""
	today = getdate(nowdate())
	try:
		selected = getdate(work_date) if str(work_date or "").strip() else today
	except Exception:
		frappe.throw(_("Choose a valid work date."), frappe.ValidationError)
		return str(today)
	if selected > today:
		frappe.throw(_("Work date cannot be in the future."), frappe.ValidationError)
	return str(selected)


def _invoices_for_date(
	*,
	user: str,
	work_date: str,
	company: str = "",
	branch: str = "",
	doctype: str = "Sales Invoice",
) -> list[dict[str, Any]]:
	if not frappe.db.exists("DocType", doctype):
		return []

	filters: dict[str, Any] = {
		"docstatus": 1,
		"owner": user,
		"posting_date": work_date,
	}
	if not company or not branch or not _has_field(doctype, "company"):
		frappe.throw(_("Your work requires a valid company and branch."), frappe.PermissionError)
	filters["company"] = company
	branch_field = "retailedge_branch" if _has_field(doctype, "retailedge_branch") else ""
	if not branch_field and _has_field(doctype, "branch"):
		branch_field = "branch"
	if not branch_field:
		frappe.throw(
			_("Sales branch information is unavailable. Contact your administrator."), frappe.PermissionError
		)
	filters[branch_field] = branch

	fields = ["name", "posting_date", "creation", "owner", "docstatus"]
	for fieldname in (
		"posting_time",
		"company",
		"debit_to",
		"conversion_rate",
		"party_account_currency",
		"change_amount",
		"base_change_amount",
		"account_for_change_amount",
		"rounding_adjustment",
		"customer",
		"customer_name",
		"grand_total",
		"rounded_total",
		"paid_amount",
		"outstanding_amount",
		"status",
		"is_return",
		"return_against",
		"currency",
		"pos_profile",
		"is_consolidated",
		"consolidated_invoice",
	):
		_field_if_present(doctype, fieldname, fields)
	if branch_field and branch_field not in fields:
		fields.append(branch_field)

	# A single cashier business day is deliberately loaded completely so the KPI
	# totals are authoritative. Only the presentation list is capped afterwards.
	return frappe.get_all(
		doctype,
		filters=filters,
		fields=list(dict.fromkeys(fields)),
		order_by="creation desc",
		limit_page_length=0,
	)


def _invoice_rate(row: dict[str, Any]) -> float:
	return flt(row.get("conversion_rate")) or 1.0


def _outstanding_in_company_currency(row: dict[str, Any]) -> float:
	# ERPNext stores outstanding in the receivable account currency. Its
	# native payment schedule converts it only when that equals invoice currency.
	outstanding = flt(row.get("outstanding_amount"))
	if not row.get("party_account_currency") or row.get("party_account_currency") == row.get("currency"):
		outstanding *= _invoice_rate(row)
	return outstanding


def _outstanding_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
	balances = [
		_outstanding_in_company_currency(row)
		for row in rows
		if not row.get("is_return") and not row.get("return_against")
	]
	return {
		"outstanding_total": sum(amount for amount in balances if amount > 0),
		"outstanding_count": sum(1 for amount in balances if amount > 0),
	}


def _shift_outstanding(
	*, user: str, company: str, branch: str, opening_shift: str, include_invoice_statuses: bool = False
) -> dict[str, Any]:
	# Reject incomplete identity before even resolving DocType metadata.
	unknown = {"outstanding_total": None, "outstanding_count": None}
	if include_invoice_statuses:
		unknown["invoice_statuses"] = None
	if not (user and company and branch and opening_shift):
		return unknown
	# Do not substitute a day or POS Profile for the exact opening-shift link.
	shift_field = next(
		(
			field
			for field in ("posa_pos_opening_shift", "pos_opening_shift", "opening_shift")
			if _has_field("Sales Invoice", field)
		),
		None,
	)
	branch_field = next(
		(field for field in ("retailedge_branch", "branch") if _has_field("Sales Invoice", field)), None
	)
	if not (shift_field and branch_field):
		return unknown
	fields = [
		"name",
		"outstanding_amount",
		"currency",
		"party_account_currency",
		"conversion_rate",
		"is_return",
		"return_against",
	]
	if include_invoice_statuses:
		fields.append("status")
	rows = frappe.get_all(
		"Sales Invoice",
		filters={
			"docstatus": 1,
			"owner": user,
			"company": company,
			branch_field: branch,
			shift_field: opening_shift,
		},
		fields=fields,
		limit_page_length=0,
	)
	result = _outstanding_summary(rows)
	if include_invoice_statuses:
		# Exact shift, not the capped daily display. No customer or ledger details.
		result["invoice_statuses"] = [
			{
				"reference": row["name"],
				"status": row.get("status") or "Submitted",
				"outstanding_amount": _outstanding_in_company_currency(row),
			}
			for row in rows
		]
	return result


def _payment_breakdown(invoice_rows):
	"""Compatibility with existing aggregate KPI consumers."""
	return collect_payment_breakdown(invoice_rows)[:3]


def _normalize_activity(
	rows: list[dict[str, Any]],
	payments_by_invoice: dict[str, float] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
	sales_count = 0
	returns_count = 0
	gross_sales = 0.0
	returns_total = 0.0
	net_sales = 0.0
	activity: list[dict[str, Any]] = []

	for row in rows:
		grand_total = flt(row.get("grand_total"))
		if (row.get("rounding_adjustment") or not grand_total) and row.get("rounded_total") not in (None, ""):
			grand_total = flt(row.get("rounded_total"))
		grand_total *= _invoice_rate(row)
		is_return = bool(row.get("is_return")) or bool(row.get("return_against")) or grand_total < 0
		if is_return:
			returns_count += 1
			returns_total += abs(grand_total)
		else:
			sales_count += 1
			gross_sales += grand_total
		net_sales += grand_total
		activity.append(
			{
				"reference": row.get("name"),
				"type": "Return" if is_return else "Sale",
				"posting_date": row.get("posting_date"),
				"posting_time": row.get("posting_time"),
				"customer": row.get("customer_name") or row.get("customer") or "",
				"total": grand_total,
				"paid_amount": (
					payments_by_invoice.get(row.get("name"), 0.0)
					if payments_by_invoice is not None
					else (flt(row.get("paid_amount")) - flt(row.get("change_amount"))) * _invoice_rate(row)
				),
				"outstanding_amount": _outstanding_in_company_currency(row),
				"status": row.get("status") or "Submitted",
				"currency": row.get("currency") or "",
			}
		)

	return (
		{
			"transaction_count": len(rows),
			"sales_count": sales_count,
			"gross_sales": gross_sales,
			"returns_count": returns_count,
			"returns_total": returns_total,
			"net_sales": net_sales,
			**_outstanding_summary(rows),
		},
		activity,
	)


def _current_shift_payload(*, cashier_context: dict[str, Any], company: str, user: str) -> dict[str, Any]:
	shift: dict[str, Any] = {
		"available": True,
		"open": False,
		"opening_shift": cashier_context.get("linked_pos_opening_shift"),
		"status": cashier_context.get("opening_shift_status"),
		"pos_profile": cashier_context.get("pos_profile"),
		"opening_cash": 0.0,
		"cash_sales": 0.0,
		"prior_expenses": 0.0,
		"disbursed_expenses": 0.0,
		"reserved_expenses": 0.0,
		"expected_physical_cash": None,
		"cash_policy_difference": False,
		"cash_deposits": 0.0,
		"available_cash": 0.0,
		"message": cashier_context.get("message"),
	}
	if not cashier_context.get("linked_pos_opening_shift"):
		return shift

	snapshot = get_cash_custody_snapshot(
		opening_shift=cashier_context.get("linked_pos_opening_shift"),
		company=company or None,
		pos_profile=cashier_context.get("pos_profile"),
		cashier=user,
	)
	# Reuse the physical disbursement definition used at POS closing, independently
	# of the draft/rejected expense spending settings. Only expose shift totals.
	disbursed = flt(_build_pos_closing_cashier_expense_summary(shift["opening_shift"])["total"])
	reserved = flt(snapshot.get("reserved_expenses"))
	available = flt(snapshot.get("available_cash"))
	physical = None
	if snapshot.get("cash_sales_verified") and str(snapshot.get("source") or "").startswith("opening_shift."):
		physical = (
			flt(snapshot.get("opening_cash"))
			+ flt(snapshot.get("cash_sales"))
			- disbursed
			- flt(snapshot.get("submitted_deposits"))
		)
	shift.update(
		{
			"open": True,
			"opening_cash": flt(snapshot.get("opening_cash")),
			"cash_sales": flt(snapshot.get("cash_sales")),
			"prior_expenses": flt(snapshot.get("cashier_expenses")),
			"disbursed_expenses": disbursed,
			"reserved_expenses": reserved,
			"expected_physical_cash": physical,
			"cash_policy_difference": physical is not None and abs(available - (physical - reserved)) > 0.005,
			"cash_deposits": flt(snapshot.get("submitted_deposits")),
			"available_cash": flt(snapshot.get("available_cash")),
			"message": snapshot.get("message") or shift.get("message"),
		}
	)
	return shift


def _cashier_scope(user):
	operating_context = _safe_operating_context()
	company = str(operating_context.get("company") or "").strip()
	cashier_context = get_current_cashier_context(user=user, company=company or None)
	company = str(cashier_context.get("company") or company or "").strip()
	branch = str(cashier_context.get("branch") or operating_context.get("branch") or "").strip()

	if not company or not branch:
		frappe.throw(
			_("Choose your working company and branch before viewing your activity."), frappe.PermissionError
		)
	branch = resolve_operational_branch(company, branch, user=user)["branch"]
	return company, branch, cashier_context


@frappe.whitelist(methods=["GET"])
def get_my_invoice_details(name: str, doctype: str = "Sales Invoice") -> dict[str, Any]:
	"""Read-only presentation scoped to the current cashier, company and branch."""
	user = _assert_cashier_self_service_access()
	if doctype not in ("Sales Invoice", "POS Invoice") or not name:
		frappe.throw(_("Invoice is unavailable."), frappe.PermissionError)
	company, branch, _context = _cashier_scope(user)
	branch_field = next(
		(field for field in ("retailedge_branch", "branch") if _has_field(doctype, field)), None
	)
	if not branch_field:
		frappe.throw(_("Invoice is unavailable."), frappe.PermissionError)
	if not frappe.db.exists(
		doctype, {"name": name, "owner": user, "company": company, branch_field: branch, "docstatus": 1}
	):
		frappe.throw(_("Invoice is unavailable."), frappe.PermissionError)
	doc = frappe.get_doc(doctype, name)
	if (
		doc.owner != user
		or doc.company != company
		or doc.get(branch_field) != branch
		or doc.docstatus != 1
		or (doctype == "Sales Invoice" and doc.get("is_consolidated"))
	):
		frappe.throw(_("Invoice is unavailable."), frappe.PermissionError)
	summary = invoice_payment_summaries([doc], doctype=doctype)[doc.name]
	return {
		"name": doc.name,
		"doctype": doctype,
		"customer": doc.get("customer_name") or doc.get("customer"),
		"posting_date": doc.get("posting_date"),
		"currency": doc.get("currency"),
		"grand_total": flt(doc.get("grand_total")),
		"rounded_total": flt(doc.get("rounded_total")),
		"payable_total": flt(
			doc.get("rounded_total") if doc.get("rounding_adjustment") else doc.get("grand_total")
		),
		"net_total": flt(doc.get("net_total")),
		"taxes": flt(doc.get("total_taxes_and_charges")),
		"is_return": bool(doc.get("is_return")),
		"return_against": doc.get("return_against") or "",
		"items": [
			{
				key: item.get(key)
				for key in ("item_code", "item_name", "qty", "uom", "stock_qty", "stock_uom", "rate", "amount")
			}
			for item in (doc.get("items") or [])
		],
		"payment_summary": summary,
	}


@frappe.whitelist()
def get_my_cashier_activity(
	work_date: str = "", include_shift_invoice_statuses: bool = False
) -> dict[str, Any]:
	"""Return the signed-in cashier's own operational activity for one selected day.

	The provider deliberately does not grant Sales Invoice or Payment Entry read access.
	It returns a bounded presentation of submitted invoices owned by the current session
	user while calculating the selected day's totals from the complete matching set.
	Current-shift cash position is intentionally shown only for today; a historical date
	must never be labelled with the user's present open-shift values.
	"""
	user = _assert_cashier_self_service_access()
	selected_date = _resolve_work_date(work_date)
	today = str(getdate(nowdate()))
	is_today = selected_date == today

	company, branch, cashier_context = _cashier_scope(user)
	currency = frappe.get_cached_value("Company", company, "default_currency") or ""

	rows = _invoices_for_date(
		user=user,
		work_date=selected_date,
		company=company,
		branch=branch,
	)
	# Native POS Invoice is the individual receipt; its consolidated Sales Invoice
	# is an accounting aggregate, not another cashier transaction.
	native = []
	if frappe.db.exists("DocType", "POS Invoice") and any(
		_has_field("POS Invoice", field) for field in ("retailedge_branch", "branch")
	):
		native = _invoices_for_date(
			user=user, work_date=selected_date, company=company, branch=branch, doctype="POS Invoice"
		)
	rows = [row for row in rows if not row.get("is_consolidated")]
	all_activity = []
	summary = {}
	payment_mix = defaultdict(float)
	for doctype, invoices in (("Sales Invoice", rows), ("POS Invoice", native)):
		payments_total, payment_breakdown, payments_by_invoice, invoice_modes = collect_payment_breakdown(
			invoices, doctype=doctype, include_money=True
		)
		payment_summaries = invoice_payment_summaries(invoices, doctype=doctype, breakdown=invoice_modes)
		if doctype == "POS Invoice":
			payments_by_invoice = {
				name: value["net_payment_amount"] for name, value in payment_summaries.items()
			}
			payments_total = sum(payments_by_invoice.values())
			native_mix = defaultdict(float)
			for value in payment_summaries.values():
				for payment in value["payment_breakdown"]:
					native_mix[payment["mode_of_payment"]] += payment["amount"]
			payment_breakdown = [
				{"mode_of_payment": mode, "amount": amount} for mode, amount in native_mix.items()
			]
		totals, activity = _normalize_activity(invoices, payments_by_invoice)
		if doctype == "POS Invoice":
			balances = [
				payment_summaries[row["name"]]["outstanding_company_amount"]
				for row in invoices
				if not row.get("is_return")
			]
			totals["outstanding_total"] = sum(value for value in balances if value is not None and value > 0)
			totals["outstanding_count"] = sum(value is not None and value > 0 for value in balances)
			totals["outstanding_unavailable_count"] = sum(value is None for value in balances)
		totals["payments_total"] = payments_total
		for key, value in totals.items():
			summary[key] = summary.get(key, 0) + value
		for payment in payment_breakdown:
			payment_mix[payment["mode_of_payment"]] += payment["amount"]
		for item, invoice in zip(activity, invoices, strict=True):
			item.update(payment_summaries[item["reference"]])
			item["currency"] = currency
			item["outstanding_amount"] = item["outstanding_company_amount"]
			item["doctype"] = doctype
			item["creation"] = invoice.get("creation")
		all_activity.extend(activity)
	all_activity.sort(key=lambda row: str(row.get("creation") or ""), reverse=True)
	for item in all_activity:
		item.pop("creation", None)
	payment_breakdown = [
		{"mode_of_payment": mode, "amount": amount}
		for mode, amount in sorted(payment_mix.items(), key=lambda item: item[0].lower())
	]

	if is_today:
		shift = _current_shift_payload(cashier_context=cashier_context, company=company, user=user)
		if shift.get("open"):
			shift.update(
				_shift_outstanding(
					user=user,
					company=company,
					branch=branch,
					opening_shift=shift["opening_shift"],
					include_invoice_statuses=include_shift_invoice_statuses is True,
				)
			)
	else:
		shift = {
			"available": False,
			"open": False,
			"opening_shift": "",
			"status": "",
			"pos_profile": "",
			"opening_cash": 0.0,
			"cash_sales": 0.0,
			"prior_expenses": 0.0,
			"disbursed_expenses": 0.0,
			"reserved_expenses": 0.0,
			"expected_physical_cash": None,
			"cash_policy_difference": False,
			"cash_deposits": 0.0,
			"available_cash": 0.0,
			"message": _("Shift position is available for today only."),
		}

	recent_activity = all_activity[:RECENT_ACTIVITY_LIMIT]
	return {
		"date": selected_date,
		"today": today,
		"is_today": is_today,
		"user": user,
		"company": company,
		"branch": branch,
		"currency": currency,
		"summary": summary,
		"shift": shift,
		"payment_breakdown": payment_breakdown,
		"recent_activity": recent_activity,
		"activity_total": len(all_activity),
		"activity_limit": RECENT_ACTIVITY_LIMIT,
		"activity_truncated": len(all_activity) > RECENT_ACTIVITY_LIMIT,
		"empty": not bool(all_activity),
		"empty_message": _("No sales or returns were recorded by you on this day.")
		if not all_activity
		else "",
	}
