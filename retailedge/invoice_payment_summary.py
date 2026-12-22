"""Read-only payment summaries for invoices already authorized by a calling surface.

No whitelisted endpoint accepts arbitrary invoice names. ERPNext tender rows and
live receivable Payment Ledger Entry allocations remain the authoritative sources.
"""

from collections import defaultdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt

from retailedge.reporting_batches import batched_names


def _read_identifier_batches(doctype, identifier_field, identifiers, *, filters, **kwargs):
	"""Bound identifier predicates; retain all matching native rows in each batch."""
	for batch in batched_names(identifiers, 500):
		query = {**filters, identifier_field: ["in", batch]}
		yield from frappe.get_all(doctype, filters=query, **kwargs)


def _invoice_rate(row):
	return flt(row.get("conversion_rate")) or 1.0


def collect_payment_breakdown(
	invoice_rows: list[dict[str, Any]],
	*,
	doctype: str = "Sales Invoice",
	include_money: bool = False,
) -> tuple[float, list[dict[str, Any]], dict[str, float], dict[str, list[dict[str, Any]]]]:
	"""Aggregate net tender and native Payment Entry allocations on scoped invoices.

	Only invoice identifiers already authorized by the caller enter these queries. Never expose Payment Entry or ledger records.
	Payment allocations are not evidence that money entered the current till.
	All displayed amounts use company currency at the invoice conversion rate
	for allocations denominated in the invoice currency.
	"""
	invoices = {
		row["name"]: row for row in invoice_rows if row.get("name") and cint(row.get("docstatus", 1)) == 1
	}
	if not invoices:
		return 0.0, [], {}, {}
	names = list(invoices)
	by_mode: dict[str, float] = defaultdict(float)
	by_invoice: dict[str, float] = dict.fromkeys(names, 0.0)
	change_modes: dict[str, str] = {}
	invoice_modes = defaultdict(lambda: defaultdict(float))
	entries = []

	def add(name, mode, amount, account=None):
		by_invoice[name] += amount
		by_mode[mode] += amount
		invoice_modes[name][mode] += amount
		if include_money and account:
			entries.append((name, mode, amount, account))

	rows = _read_identifier_batches(
		"Sales Invoice Payment",
		"parent",
		names,
		filters={"parenttype": doctype},
		fields=["parent", "mode_of_payment", "amount", "base_amount", "account"],
		order_by="parent asc, idx asc",
		limit_page_length=0,
	)
	for row in rows:
		name = row.get("parent")
		if name not in invoices:
			continue
		invoice = invoices[name]
		mode = str(row.get("mode_of_payment") or _("Other payment"))
		amount = row.get("base_amount")
		if amount is None:
			amount = flt(row.get("amount")) * _invoice_rate(invoice)
		add(name, mode, flt(amount), row.get("account"))
		if row.get("account") and row.get("account") == invoice.get("account_for_change_amount"):
			change_modes.setdefault(name, mode)
	for name, invoice in invoices.items():
		change = invoice.get("base_change_amount")
		if change is None:
			change = flt(invoice.get("change_amount")) * _invoice_rate(invoice)
		if flt(change):
			add(
				name,
				change_modes.get(name) or _("Change returned"),
				-flt(change),
				invoice.get("account_for_change_amount"),
			)

	# The invoice's own POS tender is already counted above. Only live Payment
	# Entry allocations are added from the receivable ledger, not invoice
	# creation, credit notes, write-offs or unrelated/unallocated receipts.
	ledger = list(
		_read_identifier_batches(
			"Payment Ledger Entry",
			"against_voucher_no",
			names,
			filters={
				"against_voucher_type": doctype,
				"voucher_type": "Payment Entry",
				"account_type": "Receivable",
				"party_type": "Customer",
				"delinked": 0,
			},
			fields=[
				"voucher_no",
				"against_voucher_no",
				"company",
				"party",
				"account",
				"amount",
				"account_currency",
				"amount_in_account_currency",
			],
			limit_page_length=0,
		)
	)
	payment_names = sorted({row["voucher_no"] for row in ledger if row.get("voucher_no")})
	payments = (
		{
			row["name"]: row
			for row in _read_identifier_batches(
				"Payment Entry",
				"name",
				payment_names,
				filters={
					"docstatus": 1,
					"party_type": "Customer",
					"payment_type": ["in", ["Receive", "Pay"]],
				},
				fields=[
					"name",
					"company",
					"party",
					"mode_of_payment",
					"payment_type",
					"paid_to",
					"paid_from",
				],
				limit_page_length=0,
			)
		}
		if payment_names
		else {}
	)
	for row in ledger:
		name = row.get("against_voucher_no")
		invoice = invoices.get(name)
		payment = payments.get(row.get("voucher_no"))
		if not invoice or not payment:
			continue
		if not (
			invoice.get("company") == row.get("company") == payment.get("company")
			and invoice.get("customer") == row.get("party") == payment.get("party")
			and invoice.get("debit_to") == row.get("account")
		):
			continue
		amount = flt(row.get("amount"))
		if row.get("account_currency") == invoice.get("currency"):
			amount = flt(row.get("amount_in_account_currency")) * _invoice_rate(invoice)
		account = (
			payment.get("paid_to") if payment.get("payment_type") == "Receive" else payment.get("paid_from")
		)
		add(name, str(payment.get("mode_of_payment") or _("Other payment")), -amount, account)

	monetary = defaultdict(float)
	if entries:
		accounts = _read_identifier_batches(
			"Account",
			"name",
			sorted({entry[3] for entry in entries}),
			filters={
				"account_type": ["in", ["Cash", "Bank"]],
			},
			fields=["name", "company"],
			limit_page_length=0,
		)
		eligible = {account["name"]: account["company"] for account in accounts}
		for name, mode, amount, account in entries:
			if eligible.get(account) == invoices[name].get("company") and account in eligible:
				monetary[name, mode] += amount

	return (
		sum(by_invoice.values()),
		[
			{"mode_of_payment": mode, "amount": amount}
			for mode, amount in sorted(by_mode.items(), key=lambda item: item[0].lower())
		],
		by_invoice,
		{
			name: [
				{
					"mode_of_payment": mode,
					"amount": amount,
					**({"money_amount": monetary[name, mode]} if include_money else {}),
				}
				for mode, amount in sorted(invoice_modes[name].items())
				if amount or monetary[name, mode]
			]
			for name in names
		},
	)


SUMMARY_FIELDS = (
	"name",
	"docstatus",
	"company",
	"customer",
	"currency",
	"conversion_rate",
	"party_account_currency",
	"debit_to",
	"grand_total",
	"rounded_total",
	"rounding_adjustment",
	"outstanding_amount",
	"is_return",
	"return_against",
	"change_amount",
	"base_change_amount",
	"account_for_change_amount",
	"consolidated_invoice",
)


def invoice_payment_summaries(rows, *, doctype="Sales Invoice", breakdown=None):
	"""Summarize authorized invoices, with signed tender and separate settlement.

	Amounts in payment_breakdown are in company currency. Outstanding is also
	reported in its native receivable currency to avoid ambiguous conversion.
	Native POS source rows retain their own tender after consolidation; allocations
	on a merged accounting invoice cannot be attributed to individual receipts.
	"""
	rows = [row.as_dict() if callable(getattr(row, "as_dict", None)) else row for row in rows]
	if doctype not in ("Sales Invoice", "POS Invoice"):
		raise ValueError("Unsupported invoice type")
	if breakdown is None:
		aggregate = collect_payment_breakdown(rows, doctype=doctype, include_money=True)
		breakdown = aggregate[3]
	company_currencies = {}
	result = {}
	for row in rows:
		name = row["name"]
		company = row.get("company")
		if company not in company_currencies:
			company_currencies[company] = (
				frappe.get_cached_value("Company", company, "default_currency")
				if company
				else row.get("currency")
			)
		base_currency = company_currencies[company]
		currency = row.get("currency") or base_currency
		account_currency = (
			currency if doctype == "POS Invoice" else row.get("party_account_currency") or currency
		)
		rate = _invoice_rate(row)
		total = flt(row.get("rounded_total") if row.get("rounding_adjustment") else row.get("grand_total"))
		outstanding = flt(row.get("outstanding_amount"))
		outstanding_base = (
			outstanding * rate
			if account_currency == currency
			else outstanding
			if account_currency == base_currency
			else None
		)
		mix = breakdown.get(name, [])
		recorded = sum(payment["amount"] for payment in mix)
		money = sum(payment.get("money_amount", 0) for payment in mix)
		is_return = bool(cint(row.get("is_return")) or row.get("return_against") or total < 0)
		docstatus = cint(row.get("docstatus", 1))
		consolidated = doctype == "POS Invoice" and bool(row.get("consolidated_invoice"))
		if docstatus != 1:
			status = _("Draft") if docstatus == 0 else _("Cancelled")
		elif consolidated and abs(outstanding) > 0.000001:
			status = _("Consolidated — settlement on accounting invoice")
		elif is_return:
			if money < -0.000001:
				status = (
					_("Partially refunded") if abs(money) + 0.000001 < abs(total * rate) else _("Refunded")
				)
			else:
				status = _("Credit outstanding") if abs(outstanding) > 0.000001 else _("Credit note settled")
		elif outstanding < -0.000001:
			status = _("Credit balance")
		elif abs(outstanding) <= 0.000001:
			status = (
				_("Paid") if recorded > 0.000001 and recorded >= total * rate - 0.000001 else _("Settled")
			)
		elif recorded > 0.000001 or (
			outstanding_base is not None and outstanding_base < total * rate - 0.000001
		):
			status = _("Partly paid")
		else:
			status = _("Unpaid")
		result[name] = {
			"payment_methods": ", ".join(payment["mode_of_payment"] for payment in mix),
			"payment_status": status,
			"payment_breakdown": mix,
			"net_payment_amount": recorded,
			"net_money_amount": money,
			"change_returned": flt(row.get("base_change_amount"))
			if row.get("base_change_amount") is not None
			else flt(row.get("change_amount")) * rate,
			"settled_company_amount": None
			if docstatus != 1 or outstanding_base is None or (consolidated and outstanding)
			else total * rate - outstanding_base,
			"company_currency": base_currency,
			"invoice_currency": currency,
			"outstanding_currency": account_currency,
			"outstanding_amount": None if docstatus != 1 or (consolidated and outstanding) else outstanding,
			"outstanding_company_amount": None
			if docstatus != 1 or (consolidated and outstanding)
			else outstanding_base,
		}
	if doctype == "POS Invoice":
		# A one-receipt consolidation has an exact accounting counterpart. For a
		# many-receipt merge no later payment can safely be attributed to one
		# constituent receipt, so that receipt's original tender stays visible.
		linked = {
			row["name"]: row
			for row in rows
			if row.get("consolidated_invoice") and cint(row.get("docstatus", 1)) == 1
		}
		if linked:
			parents = list({row["consolidated_invoice"] for row in linked.values()})
			sources = _read_identifier_batches(
				"POS Invoice",
				"consolidated_invoice",
				parents,
				filters={"docstatus": 1},
				fields=["name", "consolidated_invoice"],
				limit_page_length=0,
			)
			source_names = defaultdict(list)
			for source in sources:
				source_names[source["consolidated_invoice"]].append(source["name"])
			exact = {
				row["consolidated_invoice"]: row
				for name, row in linked.items()
				if source_names[row["consolidated_invoice"]] == [name]
			}
			if exact:
				meta = frappe.get_meta("Sales Invoice")
				fields = [
					field
					for field in SUMMARY_FIELDS
					if field in ("name", "docstatus") or meta.has_field(field)
				]
				accounting = _read_identifier_batches(
					"Sales Invoice",
					"name",
					list(exact),
					filters={"docstatus": 1, "is_consolidated": 1},
					fields=fields,
					limit_page_length=0,
				)

				def total(row):
					return flt(
						row.get("rounded_total") if row.get("rounding_adjustment") else row.get("grand_total")
					)

				valid = [
					row
					for row in accounting
					if all(
						row.get(field) == exact[row["name"]].get(field)
						for field in ("company", "customer", "currency", "is_return")
					)
					and abs(total(row) - total(exact[row["name"]])) < 0.000001
				]
				for parent, summary in invoice_payment_summaries(valid).items():
					result[exact[parent]["name"]] = summary
	return result


def summaries_for_authorized_names(names, *, doctype="Sales Invoice"):
	"""Batch hydrate only IDs returned by a caller's permission-scoped query."""
	if not names:
		return {}
	meta = frappe.get_meta(doctype)
	fields = [field for field in SUMMARY_FIELDS if field in ("name", "docstatus") or meta.has_field(field)]
	result = {}
	for batch in batched_names(names, 500):
		rows = frappe.get_all(
			doctype, filters={"name": ["in", batch]}, fields=fields, limit_page_length=0
		)
		result.update(invoice_payment_summaries(rows, doctype=doctype))
	return result


def payment_columns(summary):
	"""Flat labels for registers and exports."""
	return {
		**{key: summary.get(key, "") for key in ("payment_methods", "payment_status")},
		"payment_breakdown_text": "; ".join(
			f"{row['mode_of_payment']}: {row['amount']:,.2f} {summary.get('company_currency') or ''}"
			for row in summary.get("payment_breakdown", [])
		),
	}
