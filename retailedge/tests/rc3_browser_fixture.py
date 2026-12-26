from __future__ import annotations

import frappe
from frappe.utils import add_days, nowdate

from retailedge.professional_quotation import create_professional_quotation_draft
from retailedge.tests.browser_persona_fixture import _ensure_user, seed_browser_personas
from retailedge.tests.upgrade_validation_fixture import (
	COMPANY,
	CUSTOMER,
	ITEM,
	ITEM_GROUP,
	PRICE_LIST,
	_ensure_customer,
	_ensure_item,
	_first_cost_center,
	_first_leaf_account,
)

BRANCHES = (
	"RetailEdge RC3 Lagos",
	"RetailEdge RC3 Ikeja",
	"RetailEdge RC3 Abuja",
)
BRANCH_WITHOUT_DEFAULTS = "RetailEdge RC3 Ikeja"
EXPENSE_CATEGORY = "Browser Working Branch Expense"
CASHIER_USER = "browser-cashier@example.com"
CASHIER_UNFINISHED_MARKER = "RetailEdge browser cashier unfinished sale fixture"
CASHIER_RECEIPT_MARKER = "RetailEdge browser cashier unpaid receipt fixture"
CASHIER_TEST_MODE = "RetailEdge Browser Cash Receipt"
REPORT_TENDER_MODE = "RetailEdge Browser Split Tender"
SECOND_ITEM = "RE-UPGRADE-SERVICE-SECOND"

EXTRA_PERSONAS = {
	"browser-branch-manager@example.com": ("Browser Branch Manager", ("RetailEdgeBranchManager",)),
	"browser-purchasing@example.com": ("Browser Purchasing", ("Purchase User", "Accounts User")),
	"browser-sales@example.com": ("Browser Sales", ("Sales User", "Accounts User")),
	"browser-stock-manager@example.com": ("Browser Stock Manager", ("Stock Manager",)),
	"browser-one-branch@example.com": (
		"Browser One Branch",
		("RetailEdgeBranchManager", "Stock User", "Sales User"),
	),
	"browser-multi-branch@example.com": (
		"Browser Multi Branch",
		("RetailEdgeBranchManager", "Stock User", "Sales User", "Accounts User"),
	),
	"browser-zero-branch@example.com": ("Browser Zero Branch", ("RetailEdgeBranchManager", "Stock User")),
	"browser-native@example.com": ("Browser Native Advanced", ("System Manager",)),
	"browser-auditor@example.com": ("Browser Auditor", ("RetailEdgeAuditor",)),
	"browser-no-access@example.com": ("Browser No Access", ()),
	"browser-global-branch@example.com": (
		"Browser Global Branch",
		("System Manager", "Sales Manager", "Accounts Manager", "Stock Manager", "Purchase Manager"),
	),
}

ACTIVE_ASSIGNMENTS = {
	"Administrator": (("RetailEdge RC3 Lagos", "Manager", 1),),
	"browser-manager@example.com": (("RetailEdge RC3 Lagos", "Manager", 1),),
	"browser-branch-manager@example.com": (("RetailEdge RC3 Lagos", "Manager", 1),),
	CASHIER_USER: (("RetailEdge RC3 Lagos", "Cashier", 1),),
	"browser-accounts@example.com": (("RetailEdge RC3 Lagos", "Accounts", 1),),
	"browser-stock@example.com": (("RetailEdge RC3 Lagos", "Stock", 1),),
	"browser-stock-manager@example.com": (("RetailEdge RC3 Lagos", "Stock", 1),),
	"browser-purchasing@example.com": (("RetailEdge RC3 Lagos", "Purchasing", 1),),
	"browser-sales@example.com": (("RetailEdge RC3 Lagos", "Sales", 1),),
	"browser-auditor@example.com": (("RetailEdge RC3 Lagos", "Accounts", 1),),
	"browser-one-branch@example.com": (("RetailEdge RC3 Lagos", "Stock", 1),),
	"browser-multi-branch@example.com": (
		("RetailEdge RC3 Lagos", "Stock", 1),
		("RetailEdge RC3 Ikeja", "Stock", 0),
	),
}

ENDED_ASSIGNMENTS = {
	"browser-zero-branch@example.com": (("RetailEdge RC3 Abuja", "Stock"),),
}


def _ensure_branch(branch_name: str) -> None:
	if frappe.db.exists("Branch", branch_name):
		return
	branch = frappe.new_doc("Branch")
	branch.branch = branch_name
	branch.insert(ignore_permissions=True)


def _ensure_warehouse(branch_name: str) -> str:
	warehouse_name = f"{branch_name} Stock"
	existing = frappe.db.get_value(
		"Warehouse",
		{"warehouse_name": warehouse_name, "company": COMPANY},
		"name",
	)
	if existing:
		return str(existing)

	parent_warehouse = frappe.db.get_value(
		"Warehouse",
		{"company": COMPANY, "is_group": 1},
		"name",
		order_by="lft asc",
	)
	if not parent_warehouse:
		frappe.throw(f"No Warehouse root exists for {COMPANY}.")

	warehouse = frappe.get_doc(
		{
			"doctype": "Warehouse",
			"warehouse_name": warehouse_name,
			"company": COMPANY,
			"parent_warehouse": parent_warehouse,
			"is_group": 0,
			"disabled": 0,
		}
	).insert(ignore_permissions=True)
	return str(warehouse.name)


def _ensure_branch_profile(
	branch_name: str,
	*,
	default_warehouse: str = "",
	is_default: bool = False,
	default_selling_price_list: str = "",
) -> None:
	profile_name = f"RC3 {branch_name}"
	if frappe.db.exists("RetailEdge Branch Profile", profile_name):
		profile = frappe.get_doc("RetailEdge Branch Profile", profile_name)
		changed = False
		if (profile.default_warehouse or "") != default_warehouse:
			profile.default_warehouse = default_warehouse or None
			changed = True
		if (profile.default_selling_price_list or "") != default_selling_price_list:
			profile.default_selling_price_list = default_selling_price_list or None
			changed = True
		if int(profile.enabled or 0) != 1:
			profile.enabled = 1
			changed = True
		if int(profile.is_default_for_company or 0) != (1 if is_default else 0):
			profile.is_default_for_company = 1 if is_default else 0
			changed = True
		if changed:
			profile.save(ignore_permissions=True)
		return
	frappe.get_doc(
		{
			"doctype": "RetailEdge Branch Profile",
			"profile_name": profile_name,
			"enabled": 1,
			"company": COMPANY,
			"branch": branch_name,
			"is_default_for_company": 1 if is_default else 0,
			"default_warehouse": default_warehouse or None,
			"default_selling_price_list": default_selling_price_list or None,
			"notes": "Deterministic RC3 browser/persona fixture.",
		}
	).insert(ignore_permissions=True)


def _ensure_assignment(
	email: str,
	branch_name: str,
	branch_role: str,
	*,
	is_primary: bool,
	active: bool,
) -> None:
	effective_from = "2026-01-01"
	filters = {
		"user": email,
		"company": COMPANY,
		"branch": branch_name,
		"effective_from": effective_from,
	}
	if frappe.db.exists("RetailEdge Branch Assignment", filters):
		return
	frappe.get_doc(
		{
			"doctype": "RetailEdge Branch Assignment",
			"user": email,
			"company": COMPANY,
			"branch": branch_name,
			"branch_role": branch_role,
			"is_primary": 1 if is_primary else 0,
			"effective_from": effective_from,
			"effective_to": None if active else "2026-01-31",
			"transfer_reason": "RC3 deterministic access fixture",
		}
	).insert(ignore_permissions=True)


def _ensure_branch_quotation(branch_name: str) -> str:
	filters = {
		"company": COMPANY,
		"party_name": CUSTOMER,
		"retailedge_branch": branch_name,
	}
	existing = frappe.db.get_value("Quotation", filters, "name", order_by="creation asc")
	if existing:
		return str(existing)
	# Let the existing merchant policy resolve its permitted default Price List.
	# This fixture exercises branch visibility, not a pricing-policy override.
	result = create_professional_quotation_draft(
		{
			"company": COMPANY,
			"branch": branch_name,
			"customer": CUSTOMER,
			"price_list": PRICE_LIST,
			"items": [{"item_code": ITEM, "qty": 1, "rate": 1000}],
		}
	)
	return str(result["name"])


def _sales_invoice_values(branch_name: str, marker: str) -> dict:
	company = frappe.get_doc("Company", COMPANY)
	currency = str(company.default_currency or "NGN")
	receivable = _first_leaf_account(COMPANY, root_type="Asset", account_type="Receivable")
	income = _first_leaf_account(COMPANY, root_type="Income")
	cost_center = _first_cost_center(COMPANY)
	# Seed an actual Company/Branch-authorised warehouse for every CI invoice.
	# An omitted warehouse is filled from ERPNext's Company default (Stores),
	# which may not be a valid Stock Location in the cashier's operating Branch.
	warehouse = frappe.db.get_value(
		"Warehouse",
		{"warehouse_name": f"{branch_name} Stock", "company": COMPANY, "is_group": 0},
		"name",
	)
	if not warehouse:
		frappe.throw(f"Browser Sales Invoice fixture has no Stock Location for Branch {branch_name}.")
	return {
		"doctype": "Sales Invoice",
		"company": COMPANY,
		"customer": CUSTOMER,
		"posting_date": nowdate(),
		"due_date": add_days(nowdate(), 30),
		"currency": currency,
		"conversion_rate": 1,
		"selling_price_list": PRICE_LIST,
		"price_list_currency": currency,
		"plc_conversion_rate": 1,
		"debit_to": receivable,
		"set_warehouse": warehouse,
		"remarks": marker,
		"retailedge_branch": branch_name,
		"items": [
			{
				"item_code": ITEM,
				"qty": 2,
				"rate": 1250,
				"warehouse": warehouse,
				"income_account": income,
				"cost_center": cost_center,
			}
		],
	}


def _ensure_second_item() -> None:
	"""Use a distinct Item master so saved-draft row removal is meaningful."""
	if frappe.db.exists("Item", SECOND_ITEM):
		return
	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": SECOND_ITEM,
			"item_name": "RetailEdge Upgrade Second Service",
			"item_group": ITEM_GROUP,
			"stock_uom": "Nos",
			"is_stock_item": 0,
		}
	).insert(ignore_permissions=True)


def _ensure_branch_sales_invoice(branch_name: str) -> str:
	"""Seed a deterministic ERPNext draft for list/read-scope acceptance only."""
	marker = f"RetailEdge browser Working Branch fixture: {branch_name}"
	existing = frappe.db.get_value(
		"Sales Invoice",
		{
			"company": COMPANY,
			"retailedge_branch": branch_name,
			"remarks": marker,
		},
		"name",
		order_by="creation asc",
	)
	if existing:
		return str(existing)

	invoice = frappe.get_doc(_sales_invoice_values(branch_name, marker))
	if invoice.meta.has_field("branch"):
		invoice.branch = branch_name
	invoice.insert(ignore_permissions=True)
	return str(invoice.name)


def _ensure_cashier_unfinished_sale(branch_name: str) -> str:
	"""Seed one cashier-owned Sales Invoice draft for restart/resume acceptance."""
	existing = frappe.db.get_value(
		"Sales Invoice",
		{
			"company": COMPANY,
			"retailedge_branch": branch_name,
			"remarks": CASHIER_UNFINISHED_MARKER,
			"docstatus": 0,
		},
		"name",
		order_by="creation asc",
	)
	if existing:
		frappe.db.set_value("Sales Invoice", existing, "owner", CASHIER_USER, update_modified=False)
		return str(existing)

	invoice = frappe.get_doc(_sales_invoice_values(branch_name, CASHIER_UNFINISHED_MARKER))
	if invoice.meta.has_field("branch"):
		invoice.branch = branch_name
	invoice.insert(ignore_permissions=True)
	frappe.db.set_value("Sales Invoice", invoice.name, "owner", CASHIER_USER, update_modified=False)
	return str(invoice.name)


def _ensure_cashier_receivable_invoice(branch_name: str) -> str:
	"""Seed one submitted unpaid cashier-visible invoice for constrained receipt acceptance."""
	existing = frappe.db.get_value(
		"Sales Invoice",
		{
			"company": COMPANY,
			"retailedge_branch": branch_name,
			"remarks": CASHIER_RECEIPT_MARKER,
			"docstatus": 1,
		},
		"name",
		order_by="creation asc",
	)
	if existing:
		frappe.db.set_value("Sales Invoice", existing, "owner", CASHIER_USER, update_modified=False)
		return str(existing)

	invoice = frappe.get_doc(_sales_invoice_values(branch_name, CASHIER_RECEIPT_MARKER))
	if invoice.meta.has_field("branch"):
		invoice.branch = branch_name
	invoice.flags.ignore_permissions = True
	invoice.insert(ignore_permissions=True)
	invoice.submit()
	frappe.db.set_value("Sales Invoice", invoice.name, "owner", CASHIER_USER, update_modified=False)
	return str(invoice.name)


def _ensure_cashier_test_mode(mode_name: str = CASHIER_TEST_MODE) -> str:
	"""CI-only cash mode bound to a real native Company cash ledger account.

	This helper runs exclusively inside the browser-persona fixture on an
	ephemeral CI site. It must never be invoked by application startup or migrate.
	"""
	cash_account = frappe.db.get_value(
		"Account",
		{"company": COMPANY, "account_type": "Cash", "is_group": 0, "disabled": 0},
		"name",
	)
	if not cash_account:
		frappe.throw(f"Browser receipt fixture: no enabled Cash ledger account in {COMPANY}.")
	if frappe.db.exists("Mode of Payment", mode_name):
		mode = frappe.get_doc("Mode of Payment", mode_name)
	else:
		mode = frappe.get_doc(
		{
			"doctype": "Mode of Payment",
			"mode_of_payment": mode_name,
			"type": "Cash",
			"enabled": 1,
		}
		)
	changed = bool(not mode.name or not frappe.db.exists("Mode of Payment", mode_name))
	if int(mode.enabled or 0) != 1:
		mode.enabled = 1
		changed = True
	if str(mode.type or "") != "Cash":
		mode.type = "Cash"
		changed = True
	row = next((row for row in mode.accounts or [] if row.company == COMPANY), None)
	if not row:
		mode.append("accounts", {"company": COMPANY, "default_account": cash_account})
		changed = True
	elif str(row.default_account or "") != str(cash_account):
		row.default_account = cash_account
		changed = True
	if changed:
		if mode.is_new():
			mode.insert(ignore_permissions=True)
		else:
			mode.save(ignore_permissions=True)
	return mode_name


def _ensure_report_tender_invoice(branch_name: str) -> str:
	"""Create a genuine submitted split-payment invoice in the disposable browser site."""
	marker = f"RetailEdge browser split tender: {branch_name}"
	if existing := frappe.db.get_value(
		"Sales Invoice",
		{"company": COMPANY, "remarks": marker, "retailedge_branch": branch_name, "docstatus": 1},
		"name",
	):
		return str(existing)

	_ensure_cashier_test_mode(REPORT_TENDER_MODE)
	_ensure_cashier_test_mode()
	account = frappe.db.get_value(
		"Mode of Payment Account",
		{"parent": REPORT_TENDER_MODE, "company": COMPANY},
		"default_account",
	)
	values = _sales_invoice_values(branch_name, marker)
	values.update(
		is_pos=1,
		is_created_using_pos=0,
		account_for_change_amount=account,
		payments=[
			{"mode_of_payment": REPORT_TENDER_MODE, "account": account, "amount": 750},
			{"mode_of_payment": CASHIER_TEST_MODE, "account": account, "amount": 1750},
		],
	)
	invoice = frappe.get_doc(values)
	if invoice.meta.has_field("branch"):
		invoice.branch = branch_name
	invoice.flags.ignore_pos_profile = True
	invoice.flags.ignore_permissions = True
	invoice.insert(ignore_permissions=True)
	invoice.submit()
	if invoice.docstatus != 1 or invoice.paid_amount != 2500 or invoice.outstanding_amount:
		frappe.throw("The browser split-payment invoice did not submit with the expected settlement.")
	return str(invoice.name)


def _ensure_expense_category() -> str:
	if frappe.db.exists("RetailEdge Expense Category", EXPENSE_CATEGORY):
		return EXPENSE_CATEGORY
	frappe.get_doc(
		{
			"doctype": "RetailEdge Expense Category",
			"category_name": EXPENSE_CATEGORY,
			"category_code": "BROWSER-WORKING-BRANCH",
			"company": COMPANY,
			"is_active": 1,
			"description": "Deterministic browser read-scope fixture.",
		}
	).insert(ignore_permissions=True)
	return EXPENSE_CATEGORY


def _ensure_branch_cashier_expense(branch_name: str) -> str:
	"""Seed a read/list-only draft without depending on POS shift creation."""
	category = _ensure_expense_category()
	name = f"RE-CE-BROWSER-{branch_name.replace(' ', '-').upper()}"
	if frappe.db.exists("RetailEdge Cashier Expense", name):
		return name
	doc = frappe.get_doc(
		{
			"doctype": "RetailEdge Cashier Expense",
			"name": name,
			"naming_series": "RE-CE-.YYYY.-.####",
			"expense_category": category,
			"amount": 1000,
			"description": f"RetailEdge browser Working Branch expense fixture: {branch_name}",
			"company": COMPANY,
			"cashier": "browser-multi-branch@example.com",
			"expense_date": nowdate(),
			"branch": branch_name,
			"expense_status": "Draft",
			"ledger_status": "Not Applicable",
			"entry_source": "API",
			"cash_source": "Other",
			"cash_movement_status": "Not Disbursed",
			"posting_ready": 0,
		}
	)
	# This fixture exercises read visibility only. db_insert deliberately avoids
	# creating a synthetic POS shift or invoking posting/readiness workflows.
	doc.db_insert()
	return str(doc.name)


def seed_rc3_personas() -> dict:
	"""Extend the base browser smoke fixture with the full RC3 persona matrix."""
	base = seed_browser_personas()

	for email, (first_name, roles) in EXTRA_PERSONAS.items():
		_ensure_user(email, first_name, roles)

	warehouses = {}
	for index, branch_name in enumerate(BRANCHES):
		_ensure_branch(branch_name)
		warehouses[branch_name] = _ensure_warehouse(branch_name)
		if branch_name == BRANCH_WITHOUT_DEFAULTS:
			# Branch Setup remains the Company→Branch authority while its optional
			# operational defaults stay empty for this acceptance case.
			_ensure_branch_profile(branch_name, default_warehouse="")
			continue
		_ensure_branch_profile(
			branch_name,
			default_warehouse=warehouses[branch_name],
			is_default=index == 0,
			default_selling_price_list=PRICE_LIST if index == 0 else "",
		)

	# Printing acceptance uses Administrator so seed the same deterministic
	# operating Company/Branch contract as the product personas. This stays in
	# the browser fixture only; production operating-context resolution remains
	# permission- and assignment-aware.
	frappe.defaults.set_user_default("Company", COMPANY, user="Administrator")

	for email, assignments in ACTIVE_ASSIGNMENTS.items():
		for branch_name, branch_role, is_primary in assignments:
			_ensure_assignment(
				email,
				branch_name,
				branch_role,
				is_primary=bool(is_primary),
				active=True,
			)

	for email, assignments in ENDED_ASSIGNMENTS.items():
		for branch_name, branch_role in assignments:
			_ensure_assignment(
				email,
				branch_name,
				branch_role,
				is_primary=True,
				active=False,
			)

	# Seed real ERPNext drafts with explicit Company/Branch/accounting truth so
	# browser acceptance isolates read/list governance rather than creation UX.
	_ensure_customer()
	_ensure_item()
	_ensure_second_item()
	branch_quotations = {
		branch_name: _ensure_branch_quotation(branch_name) for branch_name in (BRANCHES[0], BRANCHES[1])
	}
	branch_sales_invoices = {
		branch_name: _ensure_branch_sales_invoice(branch_name) for branch_name in (BRANCHES[0], BRANCHES[1])
	}
	cashier_unfinished_sale = _ensure_cashier_unfinished_sale(BRANCHES[0])
	cashier_receivable_invoice = _ensure_cashier_receivable_invoice(BRANCHES[0])
	cashier_receipt_mode = _ensure_cashier_test_mode()
	report_tender_invoices = {}
	if frappe.local.site == "retail-browser.localhost" and frappe.conf.allow_tests:
		report_tender_invoices = {
			branch_name: _ensure_report_tender_invoice(branch_name)
			for branch_name in (BRANCHES[0], BRANCHES[2])
		}
	branch_cashier_expenses = {
		branch_name: _ensure_branch_cashier_expense(branch_name) for branch_name in (BRANCHES[0], BRANCHES[1])
	}

	frappe.db.commit()
	return {
		**base,
		"branches": list(BRANCHES),
		"warehouses": warehouses,
		"branch_without_defaults": BRANCH_WITHOUT_DEFAULTS,
		"branch_quotations": branch_quotations,
		"branch_sales_invoices": branch_sales_invoices,
		"cashier_unfinished_sale": cashier_unfinished_sale,
		"cashier_receivable_invoice": cashier_receivable_invoice,
		"cashier_receipt_mode": cashier_receipt_mode,
		"report_tender_invoices": report_tender_invoices,
		"branch_cashier_expenses": branch_cashier_expenses,
		"extra_users": {email: list(roles) for email, (_name, roles) in EXTRA_PERSONAS.items()},
		"active_assignments": {
			email: [branch for branch, _role, _primary in assignments]
			for email, assignments in ACTIVE_ASSIGNMENTS.items()
		},
		"ended_assignment_users": sorted(ENDED_ASSIGNMENTS),
	}

def qualify_native_pos_tender_consolidation() -> dict:
	"""Exercise native receipts and merge log only on the disposable browser runner."""
	import os

	from frappe.utils import flt, now_datetime, nowtime

	from retailedge.payment_tender_events import invoice_tender_events

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native POS tender qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	mode = "RetailEdge Native POS Tender QA"
	second_mode = "RetailEdge Native POS Second Tender QA"
	profile_name = "RetailEdge Native POS Consolidation QA"
	try:
		_ensure_cashier_test_mode(mode)
		_ensure_cashier_test_mode(second_mode)
		account = frappe.db.get_value(
			"Mode of Payment Account", {"parent": mode, "company": COMPANY}, "default_account"
		)
		frappe.db.set_single_value("POS Settings", "invoice_type", "POS Invoice")
		values = _sales_invoice_values(branch, profile_name)
		cost_center = values["items"][0]["cost_center"]
		profile = frappe.get_doc(
			{
				"doctype": "POS Profile",
				"name": profile_name,
				"company": COMPANY,
				"currency": values["currency"],
				"customer": CUSTOMER,
				"warehouse": values["set_warehouse"],
				"selling_price_list": PRICE_LIST,
				"cost_center": cost_center,
				"income_account": values["items"][0]["income_account"],
				"expense_account": _first_leaf_account(COMPANY, root_type="Expense"),
				"write_off_account": _first_leaf_account(COMPANY, root_type="Expense"),
				"write_off_cost_center": cost_center,
				"account_for_change_amount": account,
				"disable_rounded_total": 1,
				"payments": [
					{"mode_of_payment": mode, "default": 1},
					{"mode_of_payment": second_mode},
				],
			}
		)
		for field in ("retailedge_branch", "branch"):
			if profile.meta.has_field(field):
				profile.set(field, branch)
		profile.insert()
		opening = frappe.get_doc(
			{
				"doctype": "POS Opening Entry",
				"company": COMPANY,
				"pos_profile": profile.name,
				"user": "Administrator",
				"period_start_date": now_datetime(),
				"balance_details": [
					{"mode_of_payment": mode, "opening_amount": 0},
					{"mode_of_payment": second_mode, "opening_amount": 0},
				],
			}
		).insert()
		opening.submit()

		receipts = []
		for index in range(2):
			values = _sales_invoice_values(branch, f"{profile_name}: {index}")
			values.pop("retailedge_branch", None)
			values.update(
				doctype="POS Invoice",
				pos_profile=profile.name,
				is_pos=1,
				update_stock=1,
				account_for_change_amount=account,
				payments=[
					{"mode_of_payment": mode, "account": account, "amount": 750},
					{"mode_of_payment": second_mode, "account": account, "amount": 1750},
				],
			)
			receipt = frappe.get_doc(values)
			for field in ("retailedge_branch", "branch"):
				if receipt.meta.has_field(field):
					receipt.set(field, branch)
			receipt.insert()
			receipt.submit()
			assert receipt.docstatus == 1 and not receipt.consolidated_invoice
			assert flt(receipt.grand_total) == 2500 and flt(receipt.paid_amount) == 2500
			assert not flt(receipt.outstanding_amount)
			assert receipt.items[0].uom and receipt.items[0].stock_uom
			assert flt(receipt.items[0].qty) == flt(receipt.items[0].stock_qty) == 2
			receipts.append(receipt.name)

		filters = frappe._dict(
			company=COMPANY,
			branch="",
			from_date=nowdate(),
			to_date=nowdate(),
			mode_of_payment=mode,
			payment_type="All",
			party_type="All",
		)

		def selected_events():
			events, excluded = invoice_tender_events(filters, batch_size=1)
			assert "POS Invoice" not in excluded
			return sorted((event.source, event.name, flt(event.tender_amount)) for event in events)

		expected = sorted(("POS Invoice", name, 750.0) for name in receipts)
		before = selected_events()
		assert before == expected, (before, expected)
		assert not frappe.db.count(
			"GL Entry", {"voucher_type": "POS Invoice", "voucher_no": ["in", receipts]}
		)

		merge = frappe.get_doc(
			{
				"doctype": "POS Invoice Merge Log",
				"company": COMPANY,
				"customer": CUSTOMER,
				"posting_date": nowdate(),
				"posting_time": nowtime(),
				"pos_invoices": [{"pos_invoice": name, "customer": CUSTOMER} for name in receipts],
			}
		).insert()
		merge.submit()
		consolidated = frappe.get_doc("Sales Invoice", merge.consolidated_invoice)
		assert consolidated.docstatus == 1 and consolidated.is_consolidated
		assert flt(consolidated.grand_total) == 5000
		assert sum(
			flt(row.base_amount) for row in consolidated.payments if row.mode_of_payment == mode
		) == 1500
		for name in receipts:
			assert frappe.db.get_value("POS Invoice", name, "consolidated_invoice") == consolidated.name
		assert selected_events() == before
		cash_gl = frappe.get_all(
			"GL Entry",
			filters={
				"voucher_type": "Sales Invoice",
				"voucher_no": consolidated.name,
				"account": account,
				"is_cancelled": 0,
			},
			fields=["debit", "credit"],
		)
		assert sum(flt(row.debit) - flt(row.credit) for row in cash_gl) == 5000
		assert not frappe.db.count(
			"GL Entry", {"voucher_type": "POS Invoice", "voucher_no": ["in", receipts]}
		)
		# Verify the explicit branch-filter behavior on real native documents.
		branch_field = next(
			(
				field
				for field in ("retailedge_branch", "branch")
				if frappe.get_meta("POS Invoice").has_field(field)
			),
			None,
		)
		scoped, omitted = invoice_tender_events(frappe._dict(filters, branch=branch), batch_size=1)
		if branch_field:
			assert all(
				frappe.db.get_value("POS Invoice", name, branch_field) == branch for name in receipts
			)
			assert sorted(
				(event.source, event.name, flt(event.tender_amount)) for event in scoped
			) == expected
			foreign, _omitted = invoice_tender_events(frappe._dict(filters, branch=BRANCHES[2]), batch_size=1)
			assert not foreign
		else:
			assert "POS Invoice" in omitted and not scoped
		# Repeat with both methods rather than trusting a single filter.
		other_filters = frappe._dict(filters, mode_of_payment=second_mode)
		other, excluded = invoice_tender_events(other_filters, batch_size=1)
		assert "POS Invoice" not in excluded
		assert sorted((event.source, event.name, flt(event.tender_amount)) for event in other) == sorted(
			("POS Invoice", name, 1750.0) for name in receipts
		)

		return {
			"status": "NATIVE_POS_TENDER_CONSOLIDATION_PASS",
			"source_receipts": receipts,
			"consolidated_invoice": consolidated.name,
			"selected_mode_total_before": 1500,
			"selected_mode_total_after": 1500,
			"both_methods_total": 5000,
		}
	finally:
		# This execute call runs independently after the browser suite, using
		# the committed disposable fixtures as its base. Never retain the test
		# documents, temporary POS settings or accounting entries.
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_receivables_batching() -> dict:
	"""Compare real submitted invoices, native balances and report/export across pages."""
	import os
	from unittest.mock import patch

	from frappe.utils import flt

	from retailedge import customer_receivables, receivables_collections

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native receivables qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	filters = {"company": COMPANY, "branch": branch, "customer": CUSTOMER}
	created = {}
	try:
		for index in range(3):
			invoice = frappe.get_doc(_sales_invoice_values(branch, f"Receivables batch QA {index}"))
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.insert()
			invoice.submit()
			invoice.reload()
			assert flt(invoice.outstanding_amount) > 0
			created[invoice.name] = flt(invoice.outstanding_amount)

		native = frappe.get_list(
			"Sales Invoice",
			filters={
				"company": COMPANY,
				"customer": CUSTOMER,
				"retailedge_branch": branch,
				"docstatus": 1,
				"is_return": 0,
				"outstanding_amount": [">", 0],
			},
			fields=["name", "outstanding_amount"],
			limit_page_length=0,
		)
		expected = {row.name: flt(row.outstanding_amount) for row in native}
		assert len(expected) >= 3
		assert all(expected.get(name) == value for name, value in created.items())
		baseline = customer_receivables.get_customer_receivables_export(filters)
		with (
			patch.object(customer_receivables, "INVOICE_BATCH_SIZE", 1),
			patch.object(receivables_collections, "COLLECTION_BATCH_SIZE", 1),
		):
			report = customer_receivables.get_customer_receivables(filters, page=1, page_size=25)
			export = customer_receivables.get_customer_receivables_export(filters)
			history = customer_receivables._get_permitted_invoice_headers(frappe._dict(filters))
			assert set(expected).issubset({row.name for row in history})

		assert export["rows"] == baseline["rows"]
		assert export["summary"] == report["summary"] == baseline["summary"]
		assert export["collections"] == baseline["collections"]
		assert report["pagination"]["total_rows"] == len(export["rows"])
		assert {row["invoice"]: flt(row["outstanding"]) for row in export["rows"]} == expected
		assert len(export["rows"]) == len(expected)
		for name, amount in created.items():
			gl = frappe.get_all(
				"GL Entry",
				filters={"voucher_type": "Sales Invoice", "voucher_no": name, "account": frappe.db.get_value("Sales Invoice", name, "debit_to"), "is_cancelled": 0},
				fields=["debit", "credit"],
			)
			assert abs(sum(flt(row.debit) - flt(row.credit) for row in gl) - amount) < 0.01

		frappe.set_user("browser-no-access@example.com")
		try:
			customer_receivables.get_customer_receivables_export(filters)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Unauthorized persona accessed receivables export.")
		finally:
			frappe.set_user("Administrator")

		return {
			"status": "NATIVE_RECEIVABLES_BATCHING_PASS",
			"native_submitted_invoices_created": len(created),
			"eligible_invoice_count": len(expected),
			"native_outstanding_total": sum(expected.values()),
			"forced_batch_size": 1,
			"export_summary_parity": True,
			"receivable_gl_parity": True,
			"unauthorized_export_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_sales_batching() -> dict:
	"""Compare native submitted sales and child rows with forced report batches."""
	import os
	from unittest.mock import patch

	from frappe.utils import flt

	from retailedge import sales_analysis, sales_reporting
	from retailedge.sales_team_allocation import get_sales_team_allocations

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native sales qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	filters = {
		"company": COMPANY,
		"branch": branch,
		"customer": CUSTOMER,
		"from_date": nowdate(),
		"to_date": nowdate(),
		"invoice_kind": "Sales",
	}
	created = []
	try:
		group = frappe.db.get_value("Sales Person", {"is_group": 1}, "name")
		if not group:
			# A fresh ERPNext installation can have an entirely empty Sales
			# Person tree. Create its root through the native NestedSet model.
			assert not frappe.db.count("Sales Person"), "Sales Person tree has records but no group"
			group = frappe.get_doc(
				{
					"doctype": "Sales Person",
					"sales_person_name": "RetailEdge Batch QA Sales Team",
					"is_group": 1,
					"enabled": 1,
				}
			).insert().name
		seller = frappe.get_doc(
			{
				"doctype": "Sales Person",
				"sales_person_name": "RetailEdge Batch QA Salesperson",
				"parent_sales_person": group,
				"enabled": 1,
				"is_group": 0,
			}
		).insert()
		for index in range(3):
			invoice = frappe.get_doc(_sales_invoice_values(branch, f"Sales batch QA {index}"))
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.append(
				"sales_team", {"sales_person": seller.name, "allocated_percentage": 100}
			)
			invoice.insert()
			invoice.submit()
			created.append(invoice.name)

		native = frappe.get_list(
			"Sales Invoice",
			filters={
				"company": COMPANY,
				"customer": CUSTOMER,
				"retailedge_branch": branch,
				"docstatus": 1,
				"is_return": 0,
				"posting_date": nowdate(),
			},
			fields=["name", "base_net_total"],
			limit_page_length=0,
		)
		expected = {row.name: flt(row.base_net_total) for row in native}
		assert set(created).issubset(expected)
		native_items = frappe.get_all(
			"Sales Invoice Item",
			filters={"parenttype": "Sales Invoice", "parent": ["in", list(expected)]},
			fields=["name", "base_net_amount"],
			limit_page_length=0,
		)
		item_total = sum(flt(row.base_net_amount) for row in native_items)
		baseline = sales_reporting.get_sales_invoice_register_export(filters)
		baseline_items = sales_reporting.get_sales_by_item_export(filters)
		baseline_analysis = sales_analysis.get_sales_analysis_export({**filters, "group_by": "Item"})
		with (
			patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
		):
			report = sales_reporting.get_sales_invoice_register(filters, page=1, page_size=25)
			export = sales_reporting.get_sales_invoice_register_export(filters)
			items = sales_reporting.get_sales_by_item_export(filters)
			analysis = sales_analysis.get_sales_analysis_export({**filters, "group_by": "Item"})
			headers = sales_reporting._get_permitted_invoice_headers(frappe._dict(filters))
			allocations = get_sales_team_allocations(created)
			scoped = sales_reporting._filter_headers_by_salesperson(headers, seller.name)
			options = sales_reporting._search_salespeople(
				"RetailEdge Batch QA",
				{
					"company": COMPANY,
					"retailedge_branch": branch,
					"docstatus": 1,
					"posting_date": nowdate(),
				},
			)
		assert export["rows"] == baseline["rows"]
		assert export["summary"] == report["summary"] == baseline["summary"]
		assert report["pagination"]["total_rows"] == len(expected) == len(export["rows"])
		assert {row["invoice"]: flt(row["net_amount"]) for row in export["rows"]} == expected
		assert items["rows"] == baseline_items["rows"]
		assert items["summary"] == baseline_items["summary"]
		assert abs(sum(flt(row["net_sales"]) for row in items["rows"]) - item_total) < 0.01
		assert analysis["rows"] == baseline_analysis["rows"]
		assert analysis["summary"] == baseline_analysis["summary"]
		assert {row.name for row in scoped} == set(created)
		assert all(allocations[name] == [(seller.name, 1.0)] for name in created)
		assert seller.name in {option["value"] for option in options}

		frappe.set_user("browser-no-access@example.com")
		try:
			sales_reporting.get_sales_invoice_register_export(filters)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Unauthorized persona accessed sales export.")
		finally:
			frappe.set_user("Administrator")

		return {
			"status": "NATIVE_SALES_BATCHING_PASS",
			"submitted_invoices_created": len(created),
			"eligible_invoices": len(expected),
			"native_item_rows": len(native_items),
			"native_net_sales": sum(expected.values()),
			"native_item_total": item_total,
			"forced_batch_size": 1,
			"report_export_parity": True,
			"sales_analysis_parity": True,
			"salesperson_allocation_and_search": True,
			"unauthorized_export_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_purchase_batching() -> dict:
	"""Verify complete native purchases, open bills and payment-term commitments."""
	import os
	from collections import defaultdict
	from unittest.mock import patch

	from frappe.utils import flt, getdate

	from retailedge import cash_flow_outlook, customer_receivables, purchase_analysis, purchase_reporting, supplier_payables

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native purchase qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	today = nowdate()
	created = []
	try:
		company = frappe.get_doc("Company", COMPANY)
		currency = company.default_currency
		group = frappe.db.get_value("Supplier Group", {"is_group": 0}, "name")
		if not group:
			root = frappe.db.get_value("Supplier Group", {"is_group": 1}, "name")
			if not root:
				assert not frappe.db.count("Supplier Group")
				root = frappe.get_doc(
					{"doctype": "Supplier Group", "supplier_group_name": "Batch QA Suppliers", "is_group": 1}
				).insert().name
			group = frappe.get_doc(
				{
					"doctype": "Supplier Group",
					"supplier_group_name": "Batch QA Supplier Group",
					"parent_supplier_group": root,
					"is_group": 0,
				}
			).insert().name
		supplier = frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": "RetailEdge Batch QA Supplier",
				"supplier_type": "Company",
				"supplier_group": group,
			}
		).insert()
		buying_price_list = frappe.db.get_value(
			"Price List", {"buying": 1, "enabled": 1, "currency": currency}, "name"
		)
		if not buying_price_list:
			buying_price_list = frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": "RetailEdge Batch QA Buying",
					"currency": currency,
					"buying": 1,
					"enabled": 1,
				}
			).insert().name

		terms = []
		for days in (7, 21):
			term = frappe.get_doc(
				{
					"doctype": "Payment Term",
					"payment_term_name": f"RetailEdge Batch QA {days} days",
					"invoice_portion": 50,
					"due_date_based_on": "Day(s) after invoice date",
					"credit_days": days,
				}
			).insert()
			terms.append(
				{
					"payment_term": term.name,
					"invoice_portion": 50,
					"due_date_based_on": "Day(s) after invoice date",
					"credit_days": days,
				}
			)
		template = frappe.get_doc(
			{
				"doctype": "Payment Terms Template",
				"template_name": "RetailEdge Batch QA Instalments",
				"terms": terms,
			}
		).insert()
		payable_account = _first_leaf_account(COMPANY, root_type="Liability", account_type="Payable")
		expense_account = _first_leaf_account(COMPANY, root_type="Expense")
		cost_center = _first_cost_center(COMPANY)
		warehouse = frappe.db.get_value(
			"Warehouse",
			{"warehouse_name": f"{branch} Stock", "company": COMPANY, "is_group": 0},
			"name",
		)
		assert warehouse
		expected = {}
		for index in range(3):
			invoice = frappe.get_doc(
				{
					"doctype": "Purchase Invoice",
					"company": COMPANY,
					"supplier": supplier.name,
					"posting_date": today,
					"bill_date": today,
					"bill_no": f"BATCH-QA-{index}",
					"due_date": add_days(today, 21),
					"currency": currency,
					"conversion_rate": 1,
					"buying_price_list": buying_price_list,
					"price_list_currency": currency,
					"plc_conversion_rate": 1,
					"credit_to": payable_account,
					"set_warehouse": warehouse,
					"retailedge_branch": branch,
					"payment_terms_template": template.name,
					"update_stock": 0,
					"items": [
						{
							"item_code": ITEM,
							"qty": 2,
							"rate": 1000,
							"warehouse": warehouse,
							"expense_account": expense_account,
							"cost_center": cost_center,
						}
					],
				}
			)
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.insert()
			invoice.submit()
			invoice.reload()
			assert len(invoice.payment_schedule) == 2
			assert flt(invoice.outstanding_amount) > 0
			assert {getdate(row.due_date) for row in invoice.payment_schedule} == {
				getdate(add_days(today, 7)), getdate(add_days(today, 21))
			}
			created.append(invoice.name)
			expected[invoice.name] = flt(invoice.outstanding_amount)
			gl = frappe.get_all(
				"GL Entry",
				filters={"voucher_type": "Purchase Invoice", "voucher_no": invoice.name, "account": payable_account, "is_cancelled": 0},
				fields=["debit", "credit"],
			)
			assert abs(sum(flt(row.credit) - flt(row.debit) for row in gl) - expected[invoice.name]) < 0.01

		filters = {
			"company": COMPANY, "branch": branch, "supplier": supplier.name,
			"from_date": today, "to_date": today, "invoice_kind": "Purchases",
		}
		payables_filters = {"company": COMPANY, "branch": branch, "supplier": supplier.name, "as_of_date": today}
		outlook_filters = {"company": COMPANY, "branch": branch}
		baseline = purchase_reporting.get_purchase_register_export(filters)
		baseline_analysis = purchase_analysis.get_purchase_analysis_export({**filters, "group_by": "Item"})
		baseline_payables = supplier_payables.get_supplier_payables_export(payables_filters)
		baseline_outlook = cash_flow_outlook.get_cash_flow_outlook(outlook_filters)
		with (
			patch.object(purchase_reporting, "INVOICE_BATCH_SIZE", 1),
			patch.object(purchase_reporting, "ITEM_BATCH_SIZE", 1),
			patch.object(customer_receivables, "INVOICE_BATCH_SIZE", 1),
		):
			report = purchase_reporting.get_purchase_register(filters, page=1, page_size=25)
			export = purchase_reporting.get_purchase_register_export(filters)
			analysis = purchase_analysis.get_purchase_analysis_export({**filters, "group_by": "Item"})
			payables = supplier_payables.get_supplier_payables_export(payables_filters)
			outlook = cash_flow_outlook.get_cash_flow_outlook(outlook_filters)
			outlook_export = cash_flow_outlook.get_cash_flow_outlook_export(outlook_filters)
			_, purchase_names, _ = cash_flow_outlook._permitted_invoice_names(COMPANY, branch)

		assert export["rows"] == baseline["rows"]
		assert export["summary"] == report["summary"] == baseline["summary"]
		assert report["pagination"]["total_rows"] == len(created) == len(export["rows"])
		assert {row["invoice"]: flt(row["outstanding"]) for row in export["rows"]} == expected
		assert analysis["rows"] == baseline_analysis["rows"]
		assert analysis["summary"] == baseline_analysis["summary"]
		native_items = frappe.get_all(
			"Purchase Invoice Item",
			filters={"parenttype": "Purchase Invoice", "parent": ["in", created]},
			fields=["base_net_amount"],
		)
		assert abs(sum(flt(row["net_purchased"]) for row in analysis["rows"]) - sum(flt(row.base_net_amount) for row in native_items)) < 0.01
		assert payables["rows"] == baseline_payables["rows"]
		assert payables["summary"] == baseline_payables["summary"]
		assert {row["invoice"]: flt(row["outstanding"]) for row in payables["rows"]} == expected
		assert set(created).issubset(purchase_names)
		assert outlook["rows"] == outlook_export["rows"] == baseline_outlook["rows"]
		assert outlook["summary"] == outlook_export["summary"] == baseline_outlook["summary"]

		# Native AR/AP engine must actually split our three invoices by terms,
		# not merely reproduce the same incorrect total across report batches.
		native_payables = cash_flow_outlook._native_outstanding_rows(COMPANY, "Payable")
		schedule = [
			row for row in native_payables
			if row.get("voucher_type") == "Purchase Invoice" and row.get("voucher_no") in created
			and flt(row.get("outstanding")) > 0
		]
		assert len(schedule) == 6
		for name in created:
			allocations = [row for row in schedule if row.voucher_no == name]
			assert len(allocations) == 2
			assert {getdate(row.due_date) for row in allocations} == {
				getdate(add_days(today, 7)), getdate(add_days(today, 21))
			}
			assert all(abs(flt(row.outstanding) - expected[name] / 2) < 0.01 for row in allocations)
		assert abs(sum(flt(row.outstanding) for row in schedule) - sum(expected.values())) < 0.01

		# Compare every payable week with native date allocations independently.
		week_totals = defaultdict(float)
		beyond = 0.0
		for row in native_payables:
			if row.get("voucher_type") != "Purchase Invoice" or row.get("voucher_no") not in purchase_names:
				continue
			amount = flt(row.get("outstanding"))
			if amount <= 0:
				continue
			days = (getdate(row.get("due_date") or row.get("posting_date") or today) - getdate(today)).days
			week = 0 if days <= 0 else (days - 1) // 7 + 1
			if week <= 13:
				week_totals[week] += amount
			else:
				beyond += amount
		for index, row in enumerate(outlook["rows"]):
			assert abs(flt(row["payables_due"]) - week_totals[index]) < 0.01
		assert abs(flt(outlook["beyond_horizon"]["payables"]) - beyond) < 0.01

		frappe.set_user("browser-no-access@example.com")
		try:
			for endpoint, arguments in (
				(purchase_reporting.get_purchase_register_export, filters),
				(supplier_payables.get_supplier_payables_export, payables_filters),
				(cash_flow_outlook.get_cash_flow_outlook_export, outlook_filters),
			):
				try:
					endpoint(arguments)
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Unauthorized persona accessed purchase or commitment export.")
		finally:
			frappe.set_user("Administrator")

		return {
			"status": "NATIVE_PURCHASE_BATCHING_PASS",
			"submitted_invoices_created": len(created),
			"native_outstanding_total": sum(expected.values()),
			"native_payment_term_rows": len(schedule),
			"forced_batch_size": 1,
			"purchase_analysis_parity": True,
			"purchase_register_export_parity": True,
			"supplier_payables_gl_parity": True,
			"cash_commitments_native_weekly_parity": True,
			"unauthorized_exports_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_payment_entry_batching() -> dict:
	"""Reconcile native receipts and their allocated balances with complete reports."""
	import os
	from unittest.mock import patch

	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
	from frappe.utils import flt

	from retailedge import payment_settlement_analysis as analysis

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native payment qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	mode = "RetailEdge Batch QA Payment Receipt"
	created = {}
	try:
		_ensure_cashier_test_mode(mode)
		account = frappe.get_doc("Mode of Payment", mode).accounts[0].default_account
		branch_field = analysis._payment_branch_field()
		assert branch_field, "Payment Entry branch attribution is required"
		for index in range(3):
			invoice = frappe.get_doc(_sales_invoice_values(branch, f"Payment batch QA {index}"))
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.insert()
			invoice.submit()
			invoice.reload()
			outstanding = flt(invoice.outstanding_amount)
			assert outstanding > 0

			payment = get_payment_entry("Sales Invoice", invoice.name, bank_account=account)
			payment.mode_of_payment = mode
			payment.reference_no = f"BATCH-QA-RECEIPT-{index}"
			payment.reference_date = nowdate()
			payment.set(branch_field, branch)
			if payment.meta.has_field("branch"):
				payment.branch = branch
			payment.insert()
			payment.submit()
			payment.reload()
			invoice.reload()
			assert abs(flt(invoice.outstanding_amount)) < 0.01
			assert abs(flt(payment.base_received_amount) - outstanding) < 0.01
			assert abs(flt(payment.unallocated_amount)) < 0.01
			assert payment.get(branch_field) == branch

			gl = frappe.get_all(
				"GL Entry",
				filters={"voucher_type": "Payment Entry", "voucher_no": payment.name, "is_cancelled": 0},
				fields=["account", "debit", "credit"],
			)
			cash_net = sum(flt(row.debit) - flt(row.credit) for row in gl if row.account == account)
			party_net = sum(flt(row.credit) - flt(row.debit) for row in gl if row.account == payment.paid_from)
			assert abs(cash_net - outstanding) < 0.01
			assert abs(party_net - outstanding) < 0.01
			created[payment.name] = cash_net

		filters = {
			"company": COMPANY,
			"branch": branch,
			"from_date": nowdate(),
			"to_date": nowdate(),
			"group_by": "Payment Document",
			"payment_type": "Receive",
			"party_type": "Customer",
			"party": CUSTOMER,
			"mode_of_payment": mode,
		}
		baseline = analysis.get_payment_settlement_analysis_export(filters)
		with patch.object(analysis, "PAYMENT_BATCH_SIZE", 1):
			report = analysis.get_payment_settlement_analysis(filters, page=1, page_size=25)
			export = analysis.get_payment_settlement_analysis_export(filters)
			grouped = analysis.get_payment_settlement_analysis_export({**filters, "group_by": "Mode of Payment"})
		assert export["rows"] == baseline["rows"] == report["rows"]
		assert export["summary"] == baseline["summary"] == report["summary"]
		assert report["pagination"]["total_rows"] == len(created)
		assert export["scan"]["payment_rows"] == len(created)
		assert export["scan"]["invoice_tender_events"] == 0
		assert {row["group_key"]: flt(row["money_in"]) for row in export["rows"]} == {
			f"Payment Entry:{name}": amount for name, amount in created.items()
		}
		assert all(row["payment_entry_count"] == 1 and row["invoice_tender_count"] == 0 for row in export["rows"])
		assert len(grouped["rows"]) == 1
		row = grouped["rows"][0]
		assert row["group_key"] == mode
		assert row["payment_entry_count"] == len(created)
		assert abs(flt(row["money_in"]) - sum(created.values())) < 0.01
		assert abs(flt(row["customer_receipts_allocated"]) - sum(created.values())) < 0.01
		assert flt(row["customer_advance_available"]) == 0

		frappe.set_user("browser-no-access@example.com")
		try:
			analysis.get_payment_settlement_analysis_export(filters)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Unauthorized persona accessed payment export.")
		finally:
			frappe.set_user("Administrator")

		return {
			"status": "NATIVE_PAYMENT_ENTRY_BATCHING_PASS",
			"submitted_payment_entries": len(created),
			"native_gl_money_in": sum(created.values()),
			"forced_batch_size": 1,
			"native_gl_parity": True,
			"allocated_receipts_parity": True,
			"report_export_parity": True,
			"no_duplicate_tender": True,
			"unauthorized_export_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_customer_intelligence_batching() -> dict:
	"""Qualify native MIN aggregates and shared cost reads on a disposable CI site."""
	import os
	from unittest.mock import patch

	from frappe.utils import flt, nowtime

	from retailedge import customer_sales_intelligence as customer
	from retailedge import sales_reporting
	from retailedge.profitability_export import build_profitability_export_dataset
	from retailedge.profitability_intelligence import _get_costed_items

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native customer intelligence qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	today = nowdate()
	historical_date = str(add_days(today, -1))
	filters = {"company": COMPANY, "branch": branch, "from_date": today, "to_date": today}
	try:
		source_customer = frappe.get_doc("Customer", CUSTOMER)
		codes = []
		for suffix in ("Returning", "New"):
			codes.append(frappe.get_doc({
				"doctype": "Customer",
				"customer_name": f"RetailEdge Customer Batch QA {suffix}",
				"customer_type": "Company",
				"customer_group": source_customer.customer_group,
				"territory": source_customer.territory,
			}).insert().name)
		for code, date in ((codes[0], historical_date), (codes[0], today), (codes[1], today)):
			values = _sales_invoice_values(branch, "Customer intelligence batching QA")
			# ERPNext resets posting_date to today unless Edit Posting Date and Time is enabled.
			values.update(
				customer=code,
				posting_date=date,
				posting_time=nowtime(),
				set_posting_time=1,
				due_date=add_days(date, 30),
			)
			invoice = frappe.get_doc(values)
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.insert()
			invoice.submit()
			invoice.reload()
			assert str(invoice.posting_date) == date, (invoice.name, invoice.posting_date, date)
			assert invoice.docstatus == 1 and invoice.retailedge_branch == branch
			assert invoice.customer == code and not invoice.is_return

		native_headers = frappe.get_list(
			"Sales Invoice",
			filters={"company": COMPANY, "retailedge_branch": branch, "docstatus": 1, "posting_date": ["<=", today]},
			fields=["name", "customer", "posting_date", "base_net_total", "is_return"],
			limit_page_length=0,
		)
		period = [row for row in native_headers if str(row.posting_date) == today]
		first = {}
		for row in native_headers:
			if not row.is_return:
				date = str(row.posting_date)
				first[row.customer] = min(date, first.get(row.customer, date))
		assert first.get(codes[0]) == historical_date, first
		assert first.get(codes[1]) == today, first
		names = [row.name for row in period]
		native_items = frappe.get_all(
			"Sales Invoice Item",
			filters={"parenttype": "Sales Invoice", "parent": ["in", names]},
			fields=["name", "parent", "base_net_amount", "incoming_rate", "stock_qty"],
			limit_page_length=0,
		)
		baseline = customer.get_customer_sales_intelligence_export(filters)
		with (
			patch.object(customer, "CUSTOMER_BATCH_SIZE", 1),
			patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
		):
			report = customer.get_customer_sales_intelligence(filters, page=1, page_size=25)
			export = customer.get_customer_sales_intelligence_export(filters)
			costed = _get_costed_items(names)
			profitability = build_profitability_export_dataset(filters)
		assert export["rows"] == baseline["rows"]
		assert export["summary"] == report["summary"] == baseline["summary"]
		assert report["pagination"]["total_rows"] == len(export["rows"])
		rows = {row["customer"]: row for row in export["rows"]}
		assert rows[codes[0]]["segment"] == "Returning", rows[codes[0]]
		assert rows[codes[1]]["segment"] == "New", rows[codes[1]]
		assert all(row["first_purchase_date"] == first.get(code) for code, row in rows.items())
		assert len(costed) == len(native_items)
		cost = sum(flt(row.incoming_rate) * flt(row.stock_qty) for row in native_items)
		revenue = sum(flt(row.base_net_amount) for row in native_items)
		assert abs(sum(flt(row["cost_of_sales"]) for row in rows.values()) - cost) < 0.01
		assert abs(sum(flt(row["gross_profit"]) for row in rows.values()) - (revenue - cost)) < 0.01
		item_export = [row for row in profitability["rows"] if row["section"] == "Item Profitability"]
		assert abs(sum(flt(row["gross_profit"]) for row in item_export) - (revenue - cost)) < 0.01

		frappe.set_user("browser-no-access@example.com")
		try:
			for read in (customer.get_customer_sales_intelligence_export, build_profitability_export_dataset):
				try:
					read(filters)
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Unauthorized persona accessed customer or profitability export.")
		finally:
			frappe.set_user("Administrator")
		return {
			"status": "NATIVE_CUSTOMER_INTELLIGENCE_BATCHING_PASS",
			"native_customers_created": len(codes),
			"native_invoice_rows": len(period),
			"native_item_rows": len(native_items),
			"forced_batch_size": 1,
			"historical_invoice_posting_date": historical_date,
			"report_date": today,
			"first_purchase_and_segmentation_parity": True,
			"native_cost_and_profit_parity": True,
			"report_export_parity": True,
			"profitability_export_parity": True,
			"unauthorized_exports_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_sales_quality_batching() -> dict:
	"""Compare scoped sales quality and returns against submitted native item records."""
	import os
	from unittest.mock import patch

	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
	from frappe.utils import flt

	from retailedge import sales_quality_intelligence as quality
	from retailedge import sales_reporting

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native sales quality qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	today = nowdate()
	try:
		source = frappe.get_doc("Customer", CUSTOMER)
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "RetailEdge Sales Quality Batch QA",
				"customer_type": "Company",
				"customer_group": source.customer_group,
				"territory": source.territory,
			}
		).insert()
		created = []
		_ensure_second_item()
		for index in range(2):
			values = _sales_invoice_values(branch, f"Sales quality batch QA {index}")
			values.update(
				customer=customer.name,
				ignore_pricing_rule=1,
				apply_discount_on="Net Total",
				additional_discount_percentage=5,
			)
			values["items"][0].update(price_list_rate=1500, discount_percentage=10, rate=1350)
			values["items"].append({
				**values["items"][0],
				"item_code": SECOND_ITEM,
				"qty": 1,
				"price_list_rate": 500,
				"discount_percentage": 0,
				"rate": 500,
			})
			invoice = frappe.get_doc(values)
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.insert()
			invoice.submit()
			invoice.reload()
			assert invoice.docstatus == 1 and len(invoice.items) == 2
			assert flt(invoice.base_discount_amount) > 0
			assert invoice.retailedge_branch == branch
			created.append(invoice.name)

		credit = make_sales_return(created[0])
		credit.retailedge_branch = branch
		if credit.meta.has_field("branch"):
			credit.branch = branch
		credit.insert()
		credit.submit()
		credit.reload()
		assert credit.docstatus == 1 and credit.is_return and credit.return_against == created[0]
		assert len(credit.items) == 2 and all(flt(row.base_net_amount) < 0 for row in credit.items)

		warehouse = frappe.db.get_value("Sales Invoice", created[0], "set_warehouse")
		item_group = frappe.db.get_value("Item", ITEM, "item_group")
		assert warehouse and item_group
		filters = {
			"company": COMPANY, "branch": branch, "customer": customer.name,
			"from_date": today, "to_date": today, "item_code": ITEM,
			"item_group": item_group, "warehouse": warehouse,
		}
		native_headers = frappe.get_list(
			"Sales Invoice",
			filters={
				"company": COMPANY, "retailedge_branch": branch, "customer": customer.name,
				"docstatus": 1, "posting_date": today,
			},
			fields=["name", "is_return", "base_discount_amount", "base_net_total"],
			limit_page_length=0,
		)
		assert {row.name for row in native_headers} == {*created, credit.name}
		native_items = frappe.get_all(
			"Sales Invoice Item",
			filters={"parenttype": "Sales Invoice", "parent": ["in", [*created, credit.name]]},
			fields=[
				"parent", "item_code", "item_group", "warehouse", "qty", "stock_qty",
				"base_price_list_rate", "base_rate_with_margin", "base_net_amount", "incoming_rate",
			],
			limit_page_length=0,
		)
		assert len(native_items) == 6
		selected = [
			row for row in native_items
			if row.item_code == ITEM and row.item_group == item_group and row.warehouse == warehouse
		]
		assert len(selected) == 3
		return_rows = [row for row in selected if row.parent == credit.name]
		assert len(return_rows) == 1
		expected_return = abs(flt(return_rows[0].base_net_amount))
		assert 0 < expected_return < abs(flt(credit.base_net_total))
		# The same native warehouse must not be accepted under another Branch.
		for validator in (sales_reporting._assert_report_access,):
			try:
				validator(frappe._dict({**filters, "branch": BRANCHES[2]}))
			except (frappe.PermissionError, frappe.ValidationError):
				pass
			else:
				raise AssertionError("Foreign Branch accepted a Warehouse outside its scope.")
		baseline = quality.get_sales_quality_intelligence_export(filters)
		with (
			patch.object(quality, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
		):
			report = quality.get_sales_quality_intelligence(filters, page=1, page_size=25)
			export = quality.get_sales_quality_intelligence_export(filters)
			with patch.object(quality, "should_hide_cost_price", return_value=True):
				restricted = quality.get_sales_quality_intelligence_export(filters)

		assert export["rows"] == baseline["rows"] == report["rows"]
		assert export["summary"] == baseline["summary"] == report["summary"]
		assert report["pagination"]["total_rows"] == 2
		assert export["scan"]["item_rows"] == 2
		rows = {row["invoice"]: row for row in export["rows"]}
		assert set(rows) == set(created)
		for native in selected:
			if native.parent == credit.name:
				continue
			row = rows[native.parent]
			header = next(header for header in native_headers if header.name == native.parent)
			reference = (flt(native.base_rate_with_margin) or flt(native.base_price_list_rate)) * flt(native.qty)
			net = flt(native.base_net_amount)
			cost = flt(native.incoming_rate) * flt(native.stock_qty)
			assert reference > net > 0
			assert net < flt(header.base_net_total)
			assert abs(flt(row["reference_value"]) - reference) < 0.01
			assert abs(flt(row["net_sales"]) - net) < 0.01
			assert abs(flt(row["price_reduction"]) - (reference - net)) < 0.01
			assert abs(flt(row["additional_discount_amount"]) - flt(header.base_discount_amount)) < 0.01
			assert abs(flt(row["gross_profit"]) - (net - cost)) < 0.01
		summary = {row["label"]: row["value"] for row in export["summary"]}
		assert summary["Returns"] == 1
		assert abs(flt(summary["Return Value"]) - expected_return) < 0.01
		assert {row["invoice"] for row in restricted["rows"]} == set(created)
		assert all(
			"gross_profit" not in row and "cost_of_sales" not in row
			for row in restricted["rows"]
		)

		frappe.set_user("browser-no-access@example.com")
		try:
			quality.get_sales_quality_intelligence_export(filters)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Unauthorized persona accessed sales quality export.")
		finally:
			frappe.set_user("Administrator")

		return {
			"status": "NATIVE_SALES_QUALITY_BATCHING_PASS",
			"submitted_sales_invoices": len(created),
			"submitted_returns": 1,
			"native_item_rows": len(native_items),
			"selected_item_rows": len(selected),
			"selected_return_value": expected_return,
			"forced_batch_size": 1,
			"scoped_sales_discount_and_cost_parity": True,
			"companion_items_excluded": True,
			"foreign_branch_warehouse_denied": True,
			"report_export_parity": True,
			"restricted_cost_fields_omitted": True,
			"unauthorized_export_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def qualify_native_salesperson_performance_batching() -> dict:
	"""Reconcile native Sales Team allocations, scoped data and governed CSV files."""
	import csv
	import io
	import os
	from unittest.mock import patch

	from frappe.utils import flt

	from retailedge import sales_reporting, salesperson_performance as performance
	from retailedge import salesperson_performance_dashboard as dashboard
	from retailedge.dashboard_files import download_dashboard, get_dashboard_print_html

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native salesperson qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	today = nowdate()
	try:
		source = frappe.get_doc("Customer", CUSTOMER)
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "RetailEdge Salesperson Performance Batch QA",
				"customer_type": "Company",
				"customer_group": source.customer_group,
				"territory": source.territory,
			}
		).insert()
		group = frappe.db.get_value("Sales Person", {"is_group": 1}, "name")
		if not group:
			assert not frappe.db.count("Sales Person")
			group = frappe.get_doc({
				"doctype": "Sales Person", "sales_person_name": "RetailEdge Performance QA Team",
				"is_group": 1, "enabled": 1,
			}).insert().name
		sellers = [
			frappe.get_doc({
				"doctype": "Sales Person", "sales_person_name": f"RetailEdge Performance QA {suffix}",
				"parent_sales_person": group, "is_group": 0, "enabled": 1,
			}).insert().name
			for suffix in ("Ada", "Bola")
		]
		created = []
		_ensure_second_item()
		for index in range(2):
			values = _sales_invoice_values(branch, f"Salesperson performance batch QA {index}")
			values["customer"] = customer.name
			values["items"].append({
				**values["items"][0], "item_code": SECOND_ITEM, "qty": 1, "rate": 500,
			})
			invoice = frappe.get_doc(values)
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			for seller, percentage in zip(sellers, (60, 40), strict=True):
				invoice.append("sales_team", {
					"sales_person": seller, "allocated_percentage": percentage,
				})
			invoice.insert()
			invoice.submit()
			invoice.reload()
			assert invoice.docstatus == 1 and len(invoice.items) == 2
			assert invoice.retailedge_branch == branch
			created.append(invoice.name)

		filters = {
			"company": COMPANY, "branch": branch, "customer": customer.name,
			"from_date": today, "to_date": today, "item": ITEM, "item_group": ITEM_GROUP,
			"limit": 1, "offset": 1,
		}
		native = frappe.get_list(
			"Sales Invoice",
			filters={
				"company": COMPANY, "retailedge_branch": branch, "customer": customer.name,
				"posting_date": today, "docstatus": 1,
			},
			fields=["name", "grand_total", "net_total", "discount_amount", "outstanding_amount"],
			limit_page_length=0,
		)
		assert {row.name for row in native} == set(created)
		native_teams = frappe.get_all(
			"Sales Team",
			filters={"parenttype": "Sales Invoice", "parent": ["in", created]},
			fields=["parent", "sales_person", "allocated_percentage"],
			limit_page_length=0,
		)
		assert len(native_teams) == 4
		native_items = frappe.get_all(
			"Sales Invoice Item",
			filters={"parenttype": "Sales Invoice", "parent": ["in", created], "item_code": ITEM},
			fields=["parent", "qty"],
			limit_page_length=0,
		)
		assert len(native_items) == 2
		expected = {(row.parent, row.sales_person): flt(row.allocated_percentage) for row in native_teams}
		by_name = {row.name: row for row in native}
		qty = {row.parent: flt(row.qty) for row in native_items}
		baseline = dashboard._build_salesperson_dashboard_dataset(filters, export_mode=True)
		with (
			patch.object(performance, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
		):
			page = dashboard.get_salesperson_dashboard_data(filters)
			full = dashboard._build_salesperson_dashboard_dataset(filters, export_mode=True)
			options = dashboard.search_salesperson_dashboard_options(
				"salesperson", "RetailEdge Performance QA", company=COMPANY,
				branch=branch, from_date=today, to_date=today,
			)
			direct = performance.get_salesperson_performance({**filters, "export_mode": 1})
			assert len(direct["rows"]) == 1
			for scope, expected_rows in (("current_page", 1), ("all_filtered", 4)):
				download_dashboard(
					"salesperson-performance", filters,
					{"format": "csv", "scope": scope, "columns": ["sales_invoice", "salesperson", "net_amount"]},
				)
				reader = list(csv.DictReader(io.StringIO(frappe.local.response.filecontent.decode("utf-8-sig"))))
				assert len(reader) == expected_rows
				if scope == "all_filtered":
					assert {(row["Sales Invoice"], row["Salesperson"]) for row in reader} == set(expected)
					assert abs(sum(flt(row["Net"]) for row in reader) - sum(flt(row.net_total) for row in native)) < 0.01
			printed = get_dashboard_print_html("salesperson-performance", filters)
			assert printed["row_count"] == 4
		assert full["rows"] == baseline["rows"]
		assert page["summary"] == full["summary"] == baseline["summary"]
		assert page["rows"] == full["rows"][1:2]
		assert page["pagination"]["total_rows"] == 4
		assert set(sellers).issubset({option["value"] for option in options})
		assert {(row["sales_invoice"], row["salesperson"]) for row in full["rows"]} == set(expected)
		for row in full["rows"]:
			key = (row["sales_invoice"], row["salesperson"])
			weight = expected[key] / 100
			header = by_name[key[0]]
			assert abs(flt(row["allocation_percentage"]) - expected[key]) < 0.0001
			for field, native_field in (
				("gross_amount", "grand_total"), ("net_amount", "net_total"),
				("discount", "discount_amount"), ("outstanding_amount", "outstanding_amount"),
			):
				assert abs(flt(row[field]) - flt(header.get(native_field)) * weight) < 0.01
			assert row["items"] == ITEM
			assert abs(flt(row["total_qty"]) - qty[key[0]] * weight) < 0.0001

		# Sales User alone cannot read Sales Invoice in ERPNext v16.51.1.
		# Keep this branch manager as a negative native-document permission case.
		frappe.set_user("browser-one-branch@example.com")
		try:
			assert not frappe.has_permission("Sales Invoice", "read")
			try:
				performance.get_salesperson_performance(filters)
			except frappe.PermissionError:
				pass
			else:
				raise AssertionError("Branch manager without native invoice read accessed salesperson performance.")
		finally:
			frappe.set_user("Administrator")

		# This existing branch manager also holds native Accounts User access;
		# Lagos and Ikeja are assigned, while Abuja is outside the reader's scope.
		frappe.set_user("browser-multi-branch@example.com")
		try:
			assert frappe.has_permission("Sales Invoice", "read")
			allowed = frappe.get_list(
				"Sales Invoice",
				filters={
					"company": COMPANY, "retailedge_branch": branch, "customer": customer.name,
					"posting_date": today, "docstatus": 1,
				},
				fields=["name"],
				limit_page_length=0,
			)
			assert {row.name for row in allowed} == set(created)
			view = dashboard.get_salesperson_dashboard_data({**filters, "limit": 25, "offset": 0})
			assert view["rows"] == full["rows"]
			for denied in (
				lambda: performance.get_salesperson_performance({**filters, "branch": BRANCHES[2]}),
				lambda: download_dashboard("salesperson-performance", filters, {"format": "csv"}),
			):
				try:
					denied()
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Branch reader accessed a forbidden branch or export.")
		finally:
			frappe.set_user("Administrator")

		frappe.set_user("browser-no-access@example.com")
		try:
			performance.get_salesperson_performance(filters)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Unauthorized persona accessed salesperson performance.")
		finally:
			frappe.set_user("Administrator")
		return {
			"status": "NATIVE_SALESPERSON_PERFORMANCE_BATCHING_PASS",
			"submitted_invoices": len(created),
			"allocation_rows": len(native_teams),
			"native_net_sales": sum(flt(row.net_total) for row in native),
			"forced_batch_size": 1,
			"native_allocation_parity": True,
			"item_filter_whole_invoice_attribution": True,
			"page_csv_print_parity": True,
			"complete_salesperson_options": True,
			"branch_reader_view_and_denials": True,
			"branch_manager_without_native_invoice_read_denied": True,
			"unauthorized_data_denied": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()
		for key in ("filename", "filecontent", "type", "content_type", "display_content_as"):
			frappe.local.response.pop(key, None)


def qualify_native_margin_leakage_batching() -> dict:
	"""Verify margin evidence against actual ERPNext alternate-UOM sales and returns."""
	import os
	from unittest.mock import patch

	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
	from frappe.utils import flt

	from retailedge import profitability_leakage as leakage, sales_reporting

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native margin evidence qualification requires the disposable CI site.")

	branch = BRANCHES[0]
	today = nowdate()
	try:
		source = frappe.get_doc("Customer", CUSTOMER)
		customer = frappe.get_doc({
			"doctype": "Customer", "customer_name": "RetailEdge Margin Evidence Batch QA",
			"customer_type": "Company", "customer_group": source.customer_group,
			"territory": source.territory,
		}).insert()
		uom = "RetailEdge QA Carton"
		if not frappe.db.exists("UOM", uom):
			frappe.get_doc({"doctype": "UOM", "uom_name": uom, "must_be_whole_number": 1}).insert()
		item = frappe.get_doc({
			"doctype": "Item", "item_code": "RE-QA-MARGIN-CARTON",
			"item_name": "Margin Evidence Carton QA", "item_group": ITEM_GROUP,
			"stock_uom": "Nos", "is_stock_item": 0,
			"uoms": [{"uom": uom, "conversion_factor": 12}],
		}).insert()
		_ensure_second_item()
		created = []
		for index, (selling_uom, quantity, factor, price) in enumerate((
			(uom, 2, 12, 1200), ("Nos", 3, 1, 100),
		)):
			values = _sales_invoice_values(branch, f"Margin evidence batch QA {index}")
			values.update(customer=customer.name, ignore_pricing_rule=1)
			line = values["items"][0]
			line.update(
				item_code=item.name, uom=selling_uom, qty=quantity, conversion_factor=factor,
				price_list_rate=price, discount_percentage=10, rate=price * 0.9,
			)
			values["items"].append({
				**line, "item_code": SECOND_ITEM, "uom": "Nos", "qty": 1,
				"conversion_factor": 1, "price_list_rate": 500, "rate": 500,
				"discount_percentage": 0,
			})
			invoice = frappe.get_doc(values)
			if invoice.meta.has_field("branch"):
				invoice.branch = branch
			invoice.insert()
			invoice.submit()
			invoice.reload()
			selected = next(row for row in invoice.items if row.item_code == item.name)
			assert invoice.docstatus == 1 and invoice.retailedge_branch == branch
			assert selected.uom == selling_uom
			assert flt(selected.qty) == quantity and flt(selected.stock_qty) == quantity * factor
			assert flt(selected.base_price_list_rate) == price
			created.append(invoice.name)
		credit = make_sales_return(created[0])
		credit.retailedge_branch = branch
		if credit.meta.has_field("branch"):
			credit.branch = branch
		credit.insert()
		credit.submit()
		credit.reload()
		assert credit.docstatus == 1 and credit.is_return and credit.return_against == created[0]
		names = [*created, credit.name]
		warehouse = frappe.db.get_value("Sales Invoice", created[0], "set_warehouse")
		filters = {
			"company": COMPANY, "branch": branch, "customer": customer.name,
			"from_date": today, "to_date": today, "item_group": ITEM_GROUP, "warehouse": warehouse,
		}
		native = frappe.get_all(
			"Sales Invoice Item",
			filters={"parenttype": "Sales Invoice", "parent": ["in", names], "item_code": item.name},
			fields=["parent", "qty", "stock_qty", "base_price_list_rate", "base_net_amount", "incoming_rate"],
			limit_page_length=0,
		)
		assert len(native) == 3 and {row.parent for row in native} == set(names)
		baseline = leakage.get_margin_leakage_evidence(item.name, filters)
		with (
			patch.object(leakage, "SALES_CHILD_BATCH_SIZE", 1),
			patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
			patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
		):
			evidence = leakage.get_margin_leakage_evidence(item.name, filters)
			with patch.object(leakage, "MAX_LEAKAGE_EVIDENCE_ROWS", 1):
				limited = leakage.get_margin_leakage_evidence(item.name, filters)
			with patch.object(leakage, "should_hide_cost_price", return_value=True):
				try:
					leakage.get_margin_leakage_evidence(item.name, filters)
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Cost-restricted reader accessed margin evidence.")
		assert evidence == baseline
		assert evidence["row_count"] == evidence["matching_invoice_count"] == 3
		assert not evidence["truncated"]
		assert limited["row_count"] == 1 and limited["matching_invoice_count"] == 3 and limited["truncated"]
		assert limited["rows"] == evidence["rows"][:1]
		by_name = {row["invoice"]: row for row in evidence["rows"]}
		assert set(by_name) == set(names)
		for row in native:
			result = by_name[row.parent]
			reference = flt(row.base_price_list_rate) * flt(row.qty)
			cost = flt(row.incoming_rate) * flt(row.stock_qty)
			net = flt(row.base_net_amount)
			assert result["branch"] == branch and result["line_count"] == 1
			assert abs(result["price_list_value"] - reference) < 0.01
			assert abs(result["qty"] - flt(row.stock_qty)) < 0.01
			assert abs(result["net_sales"] - net) < 0.01
			assert abs(result["cost_of_sales"] - cost) < 0.01
			assert abs(result["gross_profit"] - (net - cost)) < 0.01
			if reference > 0:
				assert abs(result["effective_discount_percent"] - (reference - net) / reference * 100) < 0.01
			else:
				assert result["effective_discount_percent"] is None
		assert by_name[created[0]]["price_list_value"] == 2400
		assert by_name[created[0]]["qty"] == 24
		assert by_name[credit.name]["price_list_value"] == -2400
		assert by_name[credit.name]["qty"] == -24
		# Reuse these submitted native documents for the Customer 360 contract
		# before rollback. No warehouse/item filter: both item lines must count.
		customer_scope = {
			"company": COMPANY, "branch": branch, "customer": customer.name,
			"from_date": today, "to_date": today,
		}
		customer_result = _qualify_customer_360_for_native_invoices(
			customer_scope, names, item.name, today,
		)
		basket_result = _qualify_basket_affinity_for_native_invoices(customer_scope, created, item.name)
		forecast_result = _qualify_sales_forecast_for_native_invoices(customer_scope, names, item.name, today)
		frappe.set_user("browser-no-access@example.com")
		try:
			leakage.get_margin_leakage_evidence(item.name, filters)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Unauthorized persona accessed margin evidence.")
		finally:
			frappe.set_user("Administrator")
		return {
			"status": "NATIVE_MARGIN_LEAKAGE_BATCHING_PASS",
			"submitted_sales": 2, "submitted_returns": 1,
			"matching_invoices": 3, "carton_stock_qty": 24,
			"carton_price_list_value": 2400, "return_price_list_value": -2400,
			"forced_batch_size": 1, "native_amount_cost_and_discount_parity": True,
			"complete_matching_count_and_disclosure": True,
			"companion_lines_excluded": True, "cost_restricted_and_unauthorized_denied": True,
			"customer_360": customer_result,
			"basket_affinity": basket_result,
			"sales_forecast": forecast_result,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()


def _qualify_customer_360_for_native_invoices(
	filters: dict, names: list[str], item_code: str, today: str,
) -> dict:
	"""Assert the complete Customer 360 read against the fixture's native documents."""
	from unittest.mock import patch

	from frappe.utils import flt

	from retailedge import customer_360, customer_receivables, customer_sales_intelligence, sales_reporting

	headers = frappe.get_list(
		"Sales Invoice",
		filters={"name": ["in", names], "docstatus": 1},
		fields=["name", "is_return", "base_net_total", "outstanding_amount"],
		limit_page_length=0,
	)
	lines = frappe.get_all(
		"Sales Invoice Item",
		filters={"parenttype": "Sales Invoice", "parent": ["in", names]},
		fields=["parent", "item_code", "stock_qty", "stock_uom", "base_net_amount"],
		limit_page_length=0,
	)
	assert {row.name for row in headers} == set(names)
	assert len(lines) == 6
	expected_open = {
		row.name: flt(row.outstanding_amount)
		for row in headers
		if not row.is_return and flt(row.outstanding_amount) > 0
	}
	baseline = customer_360.get_customer_360(filters)
	with (
		patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
		patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
		patch.object(customer_receivables, "INVOICE_BATCH_SIZE", 1),
	):
		result = customer_360.get_customer_360(filters)
		with (
			patch.object(customer_360, "MAX_TOP_ITEMS", 1),
			patch.object(customer_360, "MAX_RECENT_INVOICES", 1),
		):
			limited = customer_360.get_customer_360(filters)
		with patch.object(customer_sales_intelligence, "should_hide_cost_price", return_value=True):
			hidden = customer_360.get_customer_360(filters)
	assert result == baseline
	assert result["scan"] == {"period_invoices": 3, "item_rows": 6, "complete": True}
	assert result["relationship"]["first_purchase_date"] == today
	assert result["relationship"]["last_purchase_date"] == today
	assert result["relationship"]["period_purchase_count"] == 2
	assert result["period"]["sales_invoice_count"] == 2
	assert result["period"]["return_invoice_count"] == 1
	net_sales = sum(flt(row.base_net_total) for row in headers)
	assert abs(result["period"]["net_sales"] - net_sales) < 0.01
	assert {row["invoice"] for row in result["recent_invoices"]} == set(names)
	assert result["display_coverage"] == {
		"top_items": {"shown": 2, "total": 2},
		"recent_invoices": {"shown": 3, "total": 3},
	}
	by_item = {row["item_code"]: row for row in result["top_items"]}
	assert set(by_item) == {item_code, SECOND_ITEM}
	assert by_item[item_code]["net_qty"] == 3
	assert by_item[SECOND_ITEM]["net_qty"] == 1
	for code, detail in by_item.items():
		matching = [row for row in lines if row.item_code == code]
		assert {row.stock_uom for row in matching} == {detail["stock_uom"]} == {"Nos"}
		assert detail["net_qty"] == sum(flt(row.stock_qty) for row in matching)
		assert abs(detail["net_sales"] - sum(flt(row.base_net_amount) for row in matching)) < 0.01
		assert detail["invoice_count"] == len({row.parent for row in matching}) == 3
	assert {row["invoice"]: flt(row["outstanding"]) for row in result["receivables"]["rows"]} == expected_open
	assert result["period"]["open_invoice_count"] == len(expected_open)
	assert abs(result["period"]["current_outstanding"] - sum(expected_open.values())) < 0.01
	assert limited["period"] == result["period"] and limited["scan"] == result["scan"]
	assert limited["display_coverage"] == {
		"top_items": {"shown": 1, "total": 2},
		"recent_invoices": {"shown": 1, "total": 3},
	}
	assert limited["top_items"] == result["top_items"][:1]
	assert limited["recent_invoices"] == result["recent_invoices"][:1]
	assert limited["receivables"]["open_invoice_count"] == len(expected_open)
	assert limited["receivables"]["displayed_invoice_count"] == min(1, len(expected_open))
	assert not hidden["show_profitability"]
	assert not {"cost_of_sales", "gross_profit", "gross_margin_percent"}.intersection(hidden["period"])
	assert hidden["top_items"] == result["top_items"]

	frappe.set_user("browser-multi-branch@example.com")
	try:
		allowed = customer_360.get_customer_360(filters)
		assert allowed["scan"] == result["scan"]
		assert allowed["top_items"] == result["top_items"]
		assert {row["invoice"] for row in allowed["recent_invoices"]} == set(names)
		try:
			customer_360.get_customer_360({**filters, "branch": BRANCHES[2]})
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Customer 360 accessed an unauthorized branch.")
	finally:
		frappe.set_user("Administrator")
	frappe.set_user("browser-no-access@example.com")
	try:
		customer_360.get_customer_360(filters)
	except frappe.PermissionError:
		pass
	else:
		raise AssertionError("Unauthorized persona accessed Customer 360.")
	finally:
		frappe.set_user("Administrator")

	return {
		"status": "NATIVE_CUSTOMER_360_BATCHING_PASS",
		"native_invoice_rows": 3, "native_item_rows": 6,
		"net_carton_item_stock_qty": 3, "net_companion_stock_qty": 1,
		"forced_batch_size": 1, "native_amount_and_receivable_parity": True,
		"complete_display_coverage": True, "cost_visibility_and_branch_permission": True,
	}

def _qualify_basket_affinity_for_native_invoices(
	filters: dict, sales_names: list[str], item_code: str,
) -> dict:
	"""Check product affinity on the same native sales and excluded return."""
	from unittest.mock import patch

	from retailedge import basket_affinity, sales_reporting

	native = frappe.get_all(
		"Sales Invoice Item",
		filters={"parenttype": "Sales Invoice", "parent": ["in", sales_names]},
		fields=["parent", "item_code", "qty", "item_group"],
		limit_page_length=0,
	)
	assert len(native) == 4
	membership = {}
	for row in native:
		if row.qty > 0:
			membership.setdefault(row.parent, set()).add(row.item_code)
	assert set(membership) == set(sales_names)
	assert all(products == {item_code, SECOND_ITEM} for products in membership.values())
	baseline = basket_affinity.get_basket_affinity_export(filters)
	with (
		patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
		patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
	):
		page = basket_affinity.get_basket_affinity(filters, page=1, page_size=1)
		export = basket_affinity.get_basket_affinity_export(filters)
		anchored = basket_affinity.get_basket_affinity_export({**filters, "item_code": item_code})
		empty = basket_affinity.get_basket_affinity_export({**filters, "minimum_pair_count": 3})
	assert page["rows"] == export["rows"] == baseline["rows"] == anchored["rows"]
	assert page["summary"] == export["summary"] == anchored["summary"]
	assert page["pagination"]["total_rows"] == len(export["rows"]) == 1
	assert page["scan"] == export["scan"] == {
		"invoices": 2, "item_rows": 4, "generated_unique_pairs": 1, "complete": True,
		"items_per_basket_limit": basket_affinity.MAX_ITEMS_PER_BASKET,
		"unique_pair_limit": basket_affinity.MAX_UNIQUE_PAIRS,
	}
	assert empty["rows"] == [] and empty["scan"] == export["scan"]
	pair = export["rows"][0]
	assert {pair["item_a"], pair["item_b"]} == {item_code, SECOND_ITEM}
	assert pair["pair_invoice_count"] == pair["item_a_invoice_count"] == pair["item_b_invoice_count"] == 2
	assert pair["basket_share_percent"] == pair["confidence_a_to_b_percent"] == pair["confidence_b_to_a_percent"] == 100

	frappe.set_user("browser-multi-branch@example.com")
	try:
		allowed = basket_affinity.get_basket_affinity(filters)
		assert allowed["rows"] == export["rows"]
		try:
			basket_affinity.get_basket_affinity({**filters, "branch": BRANCHES[2]})
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("Basket affinity accessed an unauthorized branch.")
	finally:
		frappe.set_user("Administrator")
	frappe.set_user("browser-no-access@example.com")
	try:
		for read in (basket_affinity.get_basket_affinity, basket_affinity.get_basket_affinity_export):
			try:
				read(filters)
			except frappe.PermissionError:
				pass
			else:
				raise AssertionError("Unauthorized persona accessed basket affinity.")
	finally:
		frappe.set_user("Administrator")

	return {
		"status": "NATIVE_BASKET_AFFINITY_BATCHING_PASS",
		"native_sales": 2, "native_item_rows": 4, "excluded_return": True,
		"forced_batch_size": 1, "complete_pair_count": 2,
		"page_export_anchor_parity": True, "minimum_pair_count": True,
		"branch_and_no_access_permissions": True, "alternate_uom_membership_only": True,
	}


def _qualify_sales_forecast_for_native_invoices(
	filters: dict, names: list[str], item_code: str, today: str,
) -> dict:
	"""Use real submitted invoices and a month-end forecast clock only (no backdating)."""
	from unittest.mock import patch

	from frappe.utils import add_months, flt, get_first_day, get_last_day

	from retailedge import sales_forecasting, sales_reporting

	month_end = str(get_last_day(today))
	prior_month_end = str(get_last_day(add_months(get_first_day(today), -1)))
	scope = {
		"company": filters["company"], "branch": filters["branch"], "customer": filters["customer"],
		"as_of_date": month_end, "history_months": 2, "forecast_months": 1,
	}
	headers = frappe.get_list(
		"Sales Invoice", filters={"name": ["in", names], "docstatus": 1},
		fields=["name", "is_return", "base_net_total"], limit_page_length=0,
	)
	lines = frappe.get_all(
		"Sales Invoice Item",
		filters={"parenttype": "Sales Invoice", "parent": ["in", names], "item_code": item_code},
		fields=["parent", "base_net_amount"], limit_page_length=0,
	)
	assert len(headers) == len(lines) == 3
	line_values = {row.parent: flt(row.base_net_amount) for row in lines}
	assert set(line_values) == set(names)
	with (
		patch.object(sales_forecasting, "nowdate", return_value=month_end),
		patch.object(sales_reporting, "INVOICE_BATCH_SIZE", 1),
		patch.object(sales_reporting, "SALES_CHILD_BATCH_SIZE", 1),
	):
		for item_scoped in (False, True):
			selected = {**scope, "item_code": item_code} if item_scoped else scope
			page = sales_forecasting.get_sales_forecast(selected)
			export = sales_forecasting.get_sales_forecast_export(selected)
			assert page == export
			assert page["scan"] == {
				"invoices": 3, "item_rows": 3 if item_scoped else 0,
				"matching_invoices": 3, "item_scoped": item_scoped, "complete": True,
			}
			values = line_values if item_scoped else {row.name: flt(row.base_net_total) for row in headers}
			gross = sum(values[row.name] for row in headers if not row.is_return)
			returns = sum(abs(values[row.name]) for row in headers if row.is_return)
			assert gross > returns > 0
			zero, actual, forecast = page["rows"]
			assert zero["net_sales"] == zero["invoice_count"] == zero["return_count"] == 0
			assert actual["period_start"] == str(get_first_day(today))
			assert abs(actual["gross_sales"] - gross) < 0.01
			assert abs(actual["returns_value"] - returns) < 0.01
			assert abs(actual["net_sales"] - (gross - returns)) < 0.01
			assert actual["invoice_count"] == 2 and actual["return_count"] == 1
			assert abs(forecast["forecast"] - actual["net_sales"]) < 0.01
		customer = scope["customer"]
		options = sales_forecasting.search_sales_forecast_options("customer", customer, scope)
		assert customer in {entry["value"] for entry in options}
		old_options = sales_forecasting.search_sales_forecast_options(
			"customer", customer, {**scope, "as_of_date": prior_month_end},
		)
		assert customer not in {entry["value"] for entry in old_options}

		frappe.set_user("browser-multi-branch@example.com")
		try:
			allowed = sales_forecasting.get_sales_forecast(selected)
			assert allowed["rows"] == page["rows"]
			for read in (sales_forecasting.get_sales_forecast, sales_forecasting.get_sales_forecast_export):
				try:
					read({**selected, "branch": BRANCHES[2]})
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Sales forecast accessed an unauthorized branch.")
		finally:
			frappe.set_user("Administrator")
		frappe.set_user("browser-no-access@example.com")
		try:
			for read in (sales_forecasting.get_sales_forecast, sales_forecasting.get_sales_forecast_export):
				try:
					read(selected)
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Unauthorized persona accessed sales forecast.")
			try:
				sales_forecasting.search_sales_forecast_options("customer", customer, scope)
			except frappe.PermissionError:
				pass
			else:
				raise AssertionError("Unauthorized persona accessed forecast customer options.")
		finally:
			frappe.set_user("Administrator")

	return {
		"status": "NATIVE_SALES_FORECAST_BATCHING_PASS",
		"native_sales": 2, "native_returns": 1, "forced_batch_size": 1,
		"month_end_test_clock": month_end, "complete_page_export_parity": True,
		"header_and_item_amount_parity": True, "zero_month_and_forecast": True,
		"current_history_customer_options": True, "branch_and_no_access_permissions": True,
	}


def qualify_native_stock_position_batching() -> dict:
	"""Verify Stock Position against native stock postings on the disposable site."""
	import os
	from unittest.mock import patch

	from frappe.utils import flt

	from retailedge import stock_position

	if (
		frappe.local.site != "retail-browser.localhost"
		or not frappe.conf.allow_tests
		or os.environ.get("RETAILEDGE_CASHIER_POSTING_QA") != "ephemeral-ci-only"
		or frappe.session.user != "Administrator"
	):
		raise RuntimeError("Native stock position qualification requires the disposable CI site.")

	try:
		branch = BRANCHES[0]
		warehouse = frappe.db.get_value(
			"Warehouse", {"company": COMPANY, "warehouse_name": f"{branch} Stock"}, "name"
		)
		assert warehouse
		item = frappe.get_doc({
			"doctype": "Item", "item_code": "RE-QA-STOCK-POSITION",
			"item_name": "Stock Position QA Product", "item_group": ITEM_GROUP,
			"stock_uom": "Nos", "is_stock_item": 1,
			"reorder_levels": [{
				"warehouse": warehouse, "warehouse_reorder_level": 10,
				"warehouse_reorder_qty": 3, "material_request_type": "Purchase",
			}],
		}).insert()
		# Minimal browser sites may not have the standard Stock Entry Type seeded.
		if not frappe.db.exists("Stock Entry Type", "Material Receipt"):
			frappe.get_doc({
				"doctype": "Stock Entry Type", "name": "Material Receipt", "purpose": "Material Receipt",
			}).insert()
		entry = frappe.get_doc({
			"doctype": "Stock Entry", "company": COMPANY,
			"stock_entry_type": "Material Receipt", "purpose": "Material Receipt",
			"items": [{
				"item_code": item.name, "qty": 4, "t_warehouse": warehouse,
				"basic_rate": 125, "expense_account": _first_leaf_account(COMPANY, root_type="Expense"),
				"cost_center": _first_cost_center(COMPANY),
			}],
		})
		for field in ("retailedge_branch", "branch"):
			if entry.meta.has_field(field):
				entry.set(field, branch)
		entry.insert()
		entry.submit()
		entry.reload()
		assert entry.docstatus == 1
		ledger = frappe.get_list(
			"Stock Ledger Entry",
			filters={"voucher_type": "Stock Entry", "voucher_no": entry.name, "item_code": item.name, "warehouse": warehouse, "is_cancelled": 0},
			fields=["actual_qty", "qty_after_transaction", "stock_value"], limit_page_length=0,
		)
		assert len(ledger) == 1
		native = frappe.db.get_value(
			"Bin", {"item_code": item.name, "warehouse": warehouse},
			["actual_qty", "reserved_qty", "ordered_qty", "projected_qty", "stock_value"], as_dict=True,
		)
		assert flt(native.actual_qty) == flt(ledger[0].qty_after_transaction) == 4
		assert abs(flt(native.stock_value) - flt(ledger[0].stock_value)) < 0.01
		filters = {"company": COMPANY, "branch": branch, "warehouse": warehouse, "item_code": item.name, "item_group": ITEM_GROUP}
		baseline = stock_position.get_stock_position_export(filters)
		with patch.object(stock_position, "STOCK_POSITION_BATCH_SIZE", 1):
			export = stock_position.get_stock_position_export(filters)
			page = stock_position.get_stock_position(filters)
			with patch.object(stock_position, "should_hide_cost_price", return_value=True):
				hidden = stock_position.get_stock_position_export(filters)
		assert page["rows"] == export["rows"] == baseline["rows"]
		assert page["summary"] == export["summary"] == baseline["summary"]
		assert export["scan"]["complete"] and export["scan"]["bin_rows"] == export["scan"]["reorder_rows"] == 1, export["scan"]
		row = export["rows"][0]
		assert row["item_name"] == item.item_name and row["stock_uom"] == "Nos"
		for field in ("actual_qty", "reserved_qty", "ordered_qty", "projected_qty", "stock_value"):
			assert abs(flt(row[field]) - flt(native[field])) < 0.01
		assert row["available_qty"] == flt(native.actual_qty) - flt(native.reserved_qty)
		assert abs(row["valuation_rate"] - flt(native.stock_value) / flt(native.actual_qty)) < 0.01
		assert row["reorder_due"] and row["suggested_reorder_qty"] == max(3, 10 - flt(native.projected_qty))
		assert "stock_value" not in hidden["rows"][0] and "valuation_rate" not in hidden["rows"][0]
		frappe.set_user("browser-multi-branch@example.com")
		try:
			allowed = stock_position.get_stock_position(filters)
			assert allowed["rows"][0]["actual_qty"] == 4
			try:
				stock_position.get_stock_position({**filters, "branch": BRANCHES[2]})
			except (frappe.PermissionError, frappe.ValidationError):
				pass
			else:
				raise AssertionError("Stock Position accepted an unauthorized branch.")
		finally:
			frappe.set_user("Administrator")
		frappe.set_user("browser-no-access@example.com")
		try:
			for read in (stock_position.get_stock_position, stock_position.get_stock_position_export):
				try:
					read(filters)
				except frappe.PermissionError:
					pass
				else:
					raise AssertionError("Unauthorized persona accessed Stock Position.")
		finally:
			frappe.set_user("Administrator")
		return {
			"status": "NATIVE_STOCK_POSITION_BATCHING_PASS", "native_receipt_qty": 4,
			"native_stock_value": flt(native.stock_value), "forced_batch_size": 1,
			"ledger_bin_report_parity": True, "report_export_parity": True,
			"reorder_and_cost_visibility": True, "branch_and_no_access_permissions": True,
		}
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()
