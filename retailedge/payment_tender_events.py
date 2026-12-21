"""Read-only invoice tender events, not current invoice settlement allocations.

Native POS receipts are counted at receipt date; their consolidated Sales
Invoice is not another collection. Payment Entries are handled separately.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt


def _branch_field(doctype):
	meta = frappe.get_meta(doctype)
	return next((field for field in ("retailedge_branch", "branch") if meta.has_field(field)), None)


def _net_tender_rows(invoice, rows):
	"""Net change against the exact recorded account and mode before filtering."""
	amounts = defaultdict(float)
	rate = flt(invoice.get("conversion_rate")) or 1.0
	for row in rows:
		amount = row.get("base_amount")
		if amount is None:
			amount = flt(row.get("amount")) * rate
		amounts[(row.get("mode_of_payment") or "", row.get("account") or "")] += flt(amount)
	change = invoice.get("base_change_amount")
	if change is None:
		change = flt(invoice.get("change_amount")) * rate
	if flt(change):
		account = invoice.get("account_for_change_amount") or ""
		matches = [key for key, amount in amounts.items() if account and key[1] == account and amount > 0]
		if len(matches) != 1 or flt(change) > amounts[matches[0]]:
			# Never silently overstate gross cash or guess which method received change.
			frappe.throw(_("Cannot determine the payment method for change returned on invoice {0}.").format(invoice["name"]))
		amounts[matches[0]] -= flt(change)
	return [(mode, account, amount) for (mode, account), amount in amounts.items() if amount]


def invoice_tender_events(filters, *, limit):
	"""Use native list permission and stored branch on each parent before reading tender.

	Returns bounded, complete events and disclosure of inaccessible sources. No
	fallback to current POS profile branch or unrestricted child-table joins.
	"""
	events = []
	excluded_sources = []
	if filters.get("party_type") not in (None, "", "All", "Customer"):
		return events, excluded_sources
	if filters.get("payment_type") not in (None, "", "All", "Receive", "Pay"):
		return events, excluded_sources

	scanned = 0
	for doctype in ("Sales Invoice", "POS Invoice"):
		if not frappe.has_permission(doctype, "read"):
			excluded_sources.append(doctype)
			continue
		meta = frappe.get_meta(doctype)
		branch_field = _branch_field(doctype)
		if filters.get("branch") and not branch_field:
			excluded_sources.append(doctype)
			continue
		query = {
			"docstatus": 1,
			"company": filters.company,
			"posting_date": ["between", [filters.from_date, filters.to_date]],
		}
		if doctype == "Sales Invoice":
			# Source POS Invoice payments are authoritative, including before closing.
			# A consolidated accounting invoice must not repeat those collections.
			query["is_consolidated"] = 0
		if filters.get("branch"):
			query[branch_field] = filters.branch
		if filters.get("party"):
			query["customer"] = filters.party
		fields = ["name", "posting_date", "company", "customer", "conversion_rate"]
		fields += [
			field for field in ("base_change_amount", "change_amount", "account_for_change_amount")
			if meta.has_field(field)
		]
		if branch_field:
			fields.append(branch_field)
		from frappe.model import get_permitted_fields

		if not set(fields).issubset(get_permitted_fields(doctype, permission_type="read")):
			excluded_sources.append(doctype)
			continue
		# Explicitly respect field permissions on the native payment child table.
		payment_field = meta.get_field("payments")
		if not payment_field or (
			frappe.session.user != "Administrator"
			and payment_field.permlevel not in meta.get_permlevel_access(permission_type="read")
		):
			excluded_sources.append(doctype)
			continue
		child_fields = ["parent", "mode_of_payment", "account", "amount", "base_amount"]
		permitted = get_permitted_fields("Sales Invoice Payment", parenttype=doctype, permission_type="read")
		if not set(child_fields[1:]).issubset(permitted):
			excluded_sources.append(doctype)
			continue
		# Keep native parent permission, user permissions and permission query conditions.
		invoices = frappe.get_list(
			doctype, filters=query, fields=fields, order_by="name asc",
			limit_page_length=limit - scanned + 1,
		)
		scanned += len(invoices)
		if scanned > limit:
			frappe.throw(_("Too many invoices match this analysis. Narrow the date, branch or customer."))
		if not invoices:
			continue

		rows = frappe.get_all(
			"Sales Invoice Payment",
			filters={"parenttype": doctype, "parentfield": "payments", "parent": ["in", [row.name for row in invoices]]},
			fields=child_fields,
			limit_page_length=limit + 1,
		)
		if len(rows) > limit:
			frappe.throw(_("Too many invoice payment rows match this analysis. Narrow the date, branch or customer."))
		by_parent = defaultdict(list)
		for row in rows:
			by_parent[row.parent].append(row)
		for invoice in invoices:
			for mode, account, amount in _net_tender_rows(invoice, by_parent[invoice.name]):
				if filters.get("mode_of_payment") and mode != filters.mode_of_payment:
					continue
				payment_type = "Receive" if amount > 0 else "Pay"
				if filters.get("payment_type") not in (None, "", "All", payment_type):
					continue
				events.append(frappe._dict(
					name=invoice.name, source=doctype, posting_date=invoice.posting_date,
					party_type="Customer", party=invoice.customer, mode_of_payment=mode,
					branch=invoice.get(branch_field) if branch_field else "",
					payment_type=payment_type, settlement_account=account, tender_amount=amount,
				))
				if len(events) > limit:
					frappe.throw(_("Too many invoice payments match this analysis. Narrow the date, branch or customer."))
	return events, excluded_sources
