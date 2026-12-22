from __future__ import annotations

from typing import Any

import frappe
from erpnext.accounts.doctype.sales_invoice.sales_invoice import (
	make_sales_return as erpnext_make_sales_return,
)
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate

from retailedge.guided_entry_context import resolve_branch_warehouse_selection
from retailedge.guided_pricing import resolve_price_list_context, resolve_sales_item_pricing
from retailedge.operating_context import get_operating_context
from retailedge.professional_draft_items import _validate_warehouse_branch, editable_items, update_draft_items
from retailedge.professional_sales_invoice import (
	apply_sales_return_outstanding_policy,
	get_sales_return_outstanding_policy,
)
from retailedge.professional_selling import (
	_assert_read,
	_validate_stored_operational_branch,
)
from retailedge.workflow_actions import apply_document_workflow_action
from retailedge.workflow_readiness import get_workflow_readiness

SALES_INVOICE_DOCTYPE = "Sales Invoice"
DELIVERY_NOTE_DOCTYPE = "Delivery Note"
SALES_ORDER_DOCTYPE = "Sales Order"
_LOCK_TABLE = "tabSales Invoice"
MAX_ITEM_SUMMARY = 10
SOURCE_MODE_STANDARD = "standard"
SOURCE_MODE_SALES_RETURN = "sales_return"


def _clean(value: Any) -> str:
	return str(value or "").strip()


def _get_sales_invoice(name: str):
	name = _clean(name)
	if not name or not frappe.db.exists(SALES_INVOICE_DOCTYPE, name):
		frappe.throw(_("Sales Invoice {0} does not exist.").format(name or "(blank)"))
	doc = frappe.get_doc(SALES_INVOICE_DOCTYPE, name)
	if not frappe.has_permission(SALES_INVOICE_DOCTYPE, "read", doc=doc):
		frappe.throw(
			_("You do not have permission to read Sales Invoice {0}.").format(name),
			frappe.PermissionError,
		)
	return doc


def _lock_sales_invoice(name: str) -> None:
	rows = frappe.db.sql(
		f"SELECT name FROM `{_LOCK_TABLE}` WHERE name = %s FOR UPDATE",
		(_clean(name),),
	)
	if not rows:
		frappe.throw(_("Sales Invoice {0} no longer exists.").format(name))


def _stored_branch(doc) -> str:
	return _clean(doc.get("branch") or doc.get("retailedge_branch"))


def _validate_invoice_context(doc) -> tuple[str, str]:
	company = _clean(doc.get("company"))
	if not company:
		frappe.throw(_("Sales Invoice {0} has no Company.").format(doc.name))
	_assert_read("Company", company)

	invoice_branch = _validate_stored_operational_branch(
		company=company,
		branch=_stored_branch(doc),
		label=_("Sales Invoice {0}").format(doc.name),
	)

	operating = get_operating_context() or {}
	operating_company = _clean(operating.get("company"))
	operating_branch = _clean(operating.get("branch"))
	if operating_company and operating_company != company:
		frappe.throw(
			_(
				"Sales Invoice {0} belongs to another Company. Change Operating Context before completing it."
			).format(doc.name),
			frappe.PermissionError,
		)
	if operating_branch and invoice_branch and operating_branch != invoice_branch:
		frappe.throw(
			_("Sales Invoice {0} does not belong to the current Operating Branch.").format(doc.name),
			frappe.PermissionError,
		)
	return company, invoice_branch


def _standard_invoice_blockers(
	doc,
	*,
	include_date_validation: bool = True,
	source_mode: str = SOURCE_MODE_STANDARD,
) -> list[str]:
	blockers: list[str] = []
	if cint(doc.docstatus) != 0:
		blockers.append(_("Only draft Sales Invoices can use guided completion."))
	if doc.get("amended_from"):
		blockers.append(_("Amended Sales Invoices require advanced review."))
	is_return = bool(cint(doc.get("is_return")) or _clean(doc.get("return_against")))
	if source_mode == SOURCE_MODE_SALES_RETURN:
		if not cint(doc.get("is_return")) or not _clean(doc.get("return_against")):
			blockers.append(
				_(
					"Sales Return completion requires a Return / Credit Note draft linked to its source Sales Invoice."
				)
			)
	elif is_return:
		blockers.append(_("Return / Credit Note completion requires the governed Sales Return workflow."))
	if cint(doc.get("is_pos")):
		blockers.append(_("POS Sales Invoice completion requires advanced review."))
	if cint(doc.get("is_consolidated")):
		blockers.append(_("Consolidated Sales Invoice completion requires advanced review."))
	if (
		cint(doc.get("is_internal_customer"))
		or _clean(doc.get("represents_company"))
		or _clean(doc.get("inter_company_invoice_reference"))
	):
		blockers.append(_("Internal or inter-company Sales Invoice requires advanced review."))
	if not _clean(doc.get("customer")):
		blockers.append(_("Sales Invoice Customer is required."))
	if not list(doc.get("items") or []):
		blockers.append(_("Sales Invoice must contain at least one item."))

	posting_date = doc.get("posting_date")
	due_date = doc.get("due_date")
	if include_date_validation and posting_date and due_date:
		try:
			if getdate(due_date) < getdate(posting_date):
				blockers.append(
					_("Due Date cannot be before Posting Date. Edit the draft dates before completing.")
				)
		except Exception:
			blockers.append(_("Sales Invoice Posting Date or Due Date is invalid."))

	if flt(doc.get("write_off_amount")) or flt(doc.get("base_write_off_amount")):
		blockers.append(_("Sales Invoice write-off requires advanced review."))
	if cint(doc.get("write_off_outstanding_amount_automatically")):
		blockers.append(_("Automatic outstanding write-off requires advanced review."))
	if list(doc.get("advances") or []):
		blockers.append(_("Pre-allocated advances require advanced review."))
	if cint(doc.get("allocate_advances_automatically")):
		blockers.append(_("Automatic advance allocation requires advanced review."))

	return list(dict.fromkeys(blockers))


def _validate_sales_item_access(doc) -> list[str]:
	blockers: list[str] = []
	for index, row in enumerate(list(doc.get("items") or []), start=1):
		item_code = _clean(row.get("item_code"))
		if not item_code:
			blockers.append(_("Item is missing on Sales Invoice row {0}.").format(index))
			continue
		_assert_read("Item", item_code)
	return blockers


def _reference_names(doc, fieldname: str) -> set[str]:
	return {_clean(row.get(fieldname)) for row in list(doc.get("items") or []) if _clean(row.get(fieldname))}


def _validate_source_context(
	doc,
	*,
	company: str,
	invoice_branch: str,
) -> dict[str, Any]:
	blockers: list[str] = []
	delivery_notes = _reference_names(doc, "delivery_note")
	sales_orders = _reference_names(doc, "sales_order")

	source_type = ""
	source_name = ""
	if delivery_notes:
		source_type = DELIVERY_NOTE_DOCTYPE
		if len(delivery_notes) == 1:
			source_name = next(iter(delivery_notes))
		else:
			blockers.append(_("Standard Sales Invoice may reference only one Delivery Note."))
	elif sales_orders:
		source_type = SALES_ORDER_DOCTYPE
		if len(sales_orders) == 1:
			source_name = next(iter(sales_orders))
		else:
			blockers.append(_("Standard Sales Invoice may reference only one Sales Order."))

	source_branch = ""
	if source_name:
		if not frappe.db.exists(source_type, source_name):
			blockers.append(_("{0} {1} no longer exists.").format(source_type, source_name))
		else:
			source = frappe.get_doc(source_type, source_name)
			if not frappe.has_permission(source_type, "read", doc=source):
				frappe.throw(
					_("You do not have permission to read {0} {1}.").format(source_type, source_name),
					frappe.PermissionError,
				)
			if cint(source.docstatus) != 1:
				blockers.append(_("{0} {1} is not submitted.").format(source_type, source_name))

			source_company = _clean(source.get("company"))
			source_customer = _clean(source.get("customer"))
			customer = _clean(doc.get("customer"))
			if source_company != company:
				blockers.append(_("Source document Company does not match the Sales Invoice."))
			if source_customer != customer:
				blockers.append(_("Source document Customer does not match the Sales Invoice."))

			source_branch = _validate_stored_operational_branch(
				company=source_company or company,
				branch=_stored_branch(source),
				label=_("{0} {1}").format(source_type, source_name),
			)
			if source_branch and invoice_branch and source_branch != invoice_branch:
				blockers.append(_("Source document Branch does not match the Sales Invoice Branch."))

	return {
		"source_type": source_type,
		"source_name": source_name,
		"source_branch": source_branch,
		"blockers": list(dict.fromkeys(blockers)),
	}


def _return_item_signature(rows: list[Any]) -> list[tuple[str, float, float, str]]:
	result: list[tuple[str, float, float, str]] = []
	for row in rows:
		result.append(
			(
				_clean(row.get("item_code")),
				flt(row.get("qty")),
				flt(row.get("rate")),
				_clean(row.get("warehouse")),
			)
		)
	return sorted(result)


def _validate_sales_return_context(doc, *, company: str, invoice_branch: str) -> dict[str, Any]:
	blockers: list[str] = []
	source_name = _clean(doc.get("return_against"))
	if not cint(doc.get("is_return")) or not source_name:
		return {
			"source_type": SALES_INVOICE_DOCTYPE,
			"source_name": source_name,
			"source_branch": "",
			"blockers": [_("Sales Return completion requires a mapped Return / Credit Note draft.")],
		}
	if not frappe.db.exists(SALES_INVOICE_DOCTYPE, source_name):
		blockers.append(_("Source Sales Invoice {0} no longer exists.").format(source_name))
		return {
			"source_type": SALES_INVOICE_DOCTYPE,
			"source_name": source_name,
			"source_branch": "",
			"blockers": blockers,
		}

	source = frappe.get_doc(SALES_INVOICE_DOCTYPE, source_name)
	if not frappe.has_permission(SALES_INVOICE_DOCTYPE, "read", doc=source):
		frappe.throw(
			_("You do not have permission to read source Sales Invoice {0}.").format(source_name),
			frappe.PermissionError,
		)
	if cint(source.docstatus) != 1:
		blockers.append(_("Source Sales Invoice {0} is not submitted.").format(source_name))
	if cint(source.get("is_return")):
		blockers.append(
			_("Create the Return / Credit Note from the original Sales Invoice, not from another return.")
		)
	if cint(source.get("is_consolidated")):
		blockers.append(_("Consolidated POS Sales Invoice returns require the native POS return workflow."))
	if _clean(source.get("company")) != company:
		blockers.append(_("Source Sales Invoice Company does not match the Return / Credit Note."))
	if _clean(source.get("customer")) != _clean(doc.get("customer")):
		blockers.append(_("Source Sales Invoice Customer does not match the Return / Credit Note."))

	source_branch = _validate_stored_operational_branch(
		company=_clean(source.get("company")) or company,
		branch=_stored_branch(source),
		label=_("Source Sales Invoice {0}").format(source_name),
	)
	if source_branch and invoice_branch and source_branch != invoice_branch:
		blockers.append(_("Source Sales Invoice Branch does not match the Return / Credit Note Branch."))

	rows = list(doc.get("items") or [])
	if any(flt(row.get("qty")) >= 0 for row in rows):
		blockers.append(
			_("Standard Sales Return completion requires negative return quantities on every item row.")
		)

	if cint(doc.docstatus) == 0:
		try:
			canonical = erpnext_make_sales_return(source.name)
		except Exception:
			canonical = None
			blockers.append(_("The Sales Return mapping could not be rebuilt for validation."))
		if canonical:
			if not cint(canonical.get("is_return")) or _clean(canonical.get("return_against")) != source.name:
				blockers.append(_("The source Sales Return linkage no longer matches this draft."))
			if bool(cint(canonical.get("update_stock"))) != bool(cint(doc.get("update_stock"))):
				blockers.append(
					_("Return / Credit Note Update Stock no longer matches the source Sales Return mapping.")
				)
			if _return_item_signature(rows) != _return_item_signature(list(canonical.get("items") or [])):
				blockers.append(
					_(
						"This Return / Credit Note no longer matches the remaining return quantities from the source invoice. Use advanced review for a partial or customised return."
					)
				)

	return {
		"source_type": SALES_INVOICE_DOCTYPE,
		"source_name": source_name,
		"source_branch": source_branch,
		"blockers": list(dict.fromkeys(blockers)),
		"outstanding_policy": get_sales_return_outstanding_policy(source, doc),
	}


def _completion_source_context(doc, *, company: str, invoice_branch: str, source_mode: str) -> dict[str, Any]:
	source_mode = _clean(source_mode) or SOURCE_MODE_STANDARD
	if source_mode == SOURCE_MODE_SALES_RETURN:
		return _validate_sales_return_context(doc, company=company, invoice_branch=invoice_branch)
	if source_mode != SOURCE_MODE_STANDARD:
		frappe.throw(_("Unsupported Sales Invoice completion source mode."), frappe.ValidationError)
	return _validate_source_context(doc, company=company, invoice_branch=invoice_branch)


def _validate_stock_context(
	doc,
	*,
	company: str,
	invoice_branch: str,
	source_type: str,
	source_branch: str,
) -> dict[str, Any]:
	if not cint(doc.get("update_stock")):
		return {
			"mode": "accounting_only",
			"warehouse_branch": "",
			"effective_branch": invoice_branch or source_branch,
			"blockers": [],
		}

	blockers: list[str] = []
	if source_type == DELIVERY_NOTE_DOCTYPE and cint(doc.get("update_stock")):
		blockers.append(
			_(
				"The linked Delivery Note already records fulfilment stock movement; this Sales Invoice cannot also update stock in the standard path."
			)
		)

	if list(doc.get("packed_items") or []):
		blockers.append(_("Product Bundle / packed-item stock posting requires advanced review."))

	resolved_branches: set[str] = set()
	for row in list(doc.get("items") or []):
		warehouse = _clean(row.get("warehouse"))
		if not warehouse:
			blockers.append(_("Every stock-updating Sales Invoice item must have a Warehouse."))
			continue

		if (
			_clean(row.get("serial_no"))
			or _clean(row.get("batch_no"))
			or _clean(row.get("serial_and_batch_bundle"))
		):
			blockers.append(
				_("Serial/Batch controlled stock-updating Sales Invoice requires advanced review.")
			)

		_assert_read("Warehouse", warehouse)
		warehouse_company = _clean(frappe.db.get_value("Warehouse", warehouse, "company"))
		if warehouse_company and warehouse_company != company:
			blockers.append(_("Warehouse {0} does not belong to Company {1}.").format(warehouse, company))
			continue

		try:
			resolved = resolve_branch_warehouse_selection(
				company=company,
				branch=invoice_branch or source_branch,
				warehouse=warehouse,
				preference="sales",
			)
			warehouse_branch = _clean(resolved.get("branch"))
		except (frappe.PermissionError, frappe.ValidationError) as exc:
			blockers.append(str(exc))
			continue
		if not warehouse_branch:
			blockers.append(
				_("Warehouse {0} is not configured in an enabled Branch Setup for Company {1}.").format(
					warehouse, company
				)
			)
			continue
		warehouse_branch = _validate_stored_operational_branch(
			company=company,
			branch=warehouse_branch,
			label=_("Sales Invoice Warehouse {0}").format(warehouse),
		)
		resolved_branches.add(warehouse_branch)

	if len(resolved_branches) > 1:
		blockers.append(_("The Sales Invoice spans Warehouses from multiple operational Branches."))

	warehouse_branch = next(iter(resolved_branches), "") if len(resolved_branches) == 1 else ""
	effective_branch = invoice_branch or source_branch or warehouse_branch
	if source_branch and effective_branch and source_branch != effective_branch:
		blockers.append(_("Source document Branch does not match the stock-posting Branch."))
	if warehouse_branch and effective_branch and warehouse_branch != effective_branch:
		blockers.append(_("Warehouse Branch does not match the Sales Invoice Branch."))

	operating = get_operating_context() or {}
	operating_branch = _clean(operating.get("branch"))
	if operating_branch and effective_branch and operating_branch != effective_branch:
		frappe.throw(
			_("The Sales Invoice stock context does not match the current Operating Branch."),
			frappe.PermissionError,
		)

	return {
		"mode": "update_stock",
		"warehouse_branch": warehouse_branch,
		"effective_branch": effective_branch,
		"blockers": list(dict.fromkeys(blockers)),
	}


def _item_summary(doc) -> list[dict[str, Any]]:
	result: list[dict[str, Any]] = []
	for row in list(doc.get("items") or [])[:MAX_ITEM_SUMMARY]:
		result.append(
			{
				"name": _clean(row.get("name")),
				"item_code": _clean(row.get("item_code")),
				"item_name": _clean(row.get("item_name")),
				"qty": flt(row.get("qty")),
				"uom": _clean(row.get("uom")),
				"stock_qty": row.get("stock_qty"),
				"stock_uom": _clean(row.get("stock_uom")),
				"rate": flt(row.get("rate")),
				"amount": flt(row.get("amount")),
				"warehouse": _clean(row.get("warehouse")),
			}
		)
	return result


def _build_preview(doc, *, source_mode: str = SOURCE_MODE_STANDARD) -> dict[str, Any]:
	company, invoice_branch = _validate_invoice_context(doc)
	source_mode = _clean(source_mode) or SOURCE_MODE_STANDARD
	blockers = _standard_invoice_blockers(doc, source_mode=source_mode)
	blockers.extend(_validate_sales_item_access(doc))
	source_context = _completion_source_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_mode=source_mode,
	)
	blockers.extend(source_context["blockers"])
	stock_context = _validate_stock_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_type=source_context["source_type"],
		source_branch=source_context["source_branch"],
	)
	blockers.extend(stock_context["blockers"])
	blockers = list(dict.fromkeys(blockers))
	edit_blockers = _standard_invoice_blockers(doc, include_date_validation=False, source_mode=source_mode)
	edit_blockers.extend(source_context["blockers"])
	if source_mode == SOURCE_MODE_SALES_RETURN:
		edit_blockers.append(
			_("Sales Return quantities must remain aligned with the source invoice return mapping.")
		)
	edit_blockers.extend(stock_context["blockers"])
	edit_blockers = list(dict.fromkeys(edit_blockers))

	workflow_readiness = get_workflow_readiness(
		doctype=SALES_INVOICE_DOCTYPE,
		doc=doc,
	)
	workflow_controlled = _clean(workflow_readiness.get("source")) == "frappe"
	pricing = resolve_price_list_context(
		mode="selling",
		company=company,
		branch=stock_context["effective_branch"] or invoice_branch,
		party=_clean(doc.get("customer")),
		user=frappe.session.user,
	)
	selling_price_list = _clean(doc.get("selling_price_list")) or _clean(pricing.get("price_list"))
	default_warehouse = _clean(doc.get("set_warehouse"))
	if not default_warehouse:
		default_warehouse = next(
			(
				_clean(row.get("warehouse"))
				for row in list(doc.get("items") or [])
				if _clean(row.get("warehouse"))
			),
			"",
		)

	if (
		not workflow_controlled
		and not blockers
		and not frappe.has_permission(SALES_INVOICE_DOCTYPE, "submit", doc=doc)
	):
		blockers.append(_("You do not have permission to submit this Sales Invoice."))

	return {
		"doctype": SALES_INVOICE_DOCTYPE,
		"name": doc.name,
		"modified": _clean(doc.get("modified")),
		"docstatus": cint(doc.docstatus),
		"status": _clean(doc.get("status")) or ("Draft" if cint(doc.docstatus) == 0 else ""),
		"company": company,
		"branch": stock_context["effective_branch"] or invoice_branch,
		"customer": _clean(doc.get("customer")),
		"selling_price_list": selling_price_list,
		"pricing": {
			"price_list": selling_price_list,
			"source": _clean(pricing.get("source")),
			"allow_rate_change": bool(pricing.get("allow_rate_change", True)),
			"available_price_lists": pricing.get("available_price_lists") or [],
			"can_switch_price_list": bool(pricing.get("can_switch_price_list")),
		},
		"currency": _clean(doc.get("currency")),
		"grand_total": flt(doc.get("grand_total")),
		"outstanding_amount": flt(doc.get("outstanding_amount")),
		"is_return": bool(cint(doc.get("is_return"))),
		"return_against": _clean(doc.get("return_against")),
		"return_outstanding_policy": source_context.get("outstanding_policy") or {},
		"source_mode": source_mode,
		"posting_date": _clean(doc.get("posting_date")),
		"due_date": _clean(doc.get("due_date")),
		"po_no": _clean(doc.get("po_no")),
		"remarks": _clean(doc.get("remarks")),
		"can_edit": bool(
			cint(doc.docstatus) == 0
			and not edit_blockers
			and frappe.has_permission(SALES_INVOICE_DOCTYPE, "write", doc=doc)
		),
		"can_edit_dates": bool(
			cint(doc.docstatus) == 0
			and not edit_blockers
			and frappe.has_permission(SALES_INVOICE_DOCTYPE, "write", doc=doc)
		),
		"can_edit_update_stock": bool(
			cint(doc.docstatus) == 0 and frappe.has_permission(SALES_INVOICE_DOCTYPE, "write", doc=doc)
		),
		"update_stock": bool(cint(doc.get("update_stock"))),
		"completion_mode": stock_context["mode"],
		"default_warehouse": default_warehouse,
		"source_type": source_context["source_type"],
		"source_name": source_context["source_name"],
		"item_count": len(list(doc.get("items") or [])),
		"items": _item_summary(doc),
		"editable_items": editable_items(doc),
		"blockers": blockers,
		"can_submit": bool(not blockers and not workflow_controlled and cint(doc.docstatus) == 0),
		"workflow_readiness": workflow_readiness,
		"workflow_eligible": bool(workflow_controlled and not blockers and cint(doc.docstatus) == 0),
		"persistence": "none",
		"source_of_truth": "ERPNext",
		"route": f"/app/sales-invoice/{doc.name}",
	}


def _assert_expected_modified(doc, expected_modified: str | None) -> str:
	expected_modified = _clean(expected_modified)
	if not expected_modified:
		frappe.throw(
			_("The reviewed Sales Invoice version is required. Refresh completion review."),
			frappe.TimestampMismatchError,
		)
	try:
		expected = get_datetime(expected_modified)
		current = get_datetime(doc.modified)
	except Exception:
		frappe.throw(_("Invalid reviewed Sales Invoice version."), frappe.ValidationError)
	if expected != current:
		frappe.throw(
			_("Sales Invoice {0} changed after completion review. Refresh before continuing.").format(
				doc.name
			),
			frappe.TimestampMismatchError,
		)
	return expected_modified


def _sync_manual_due_date_with_payment_schedule(doc, due_value) -> None:
	"""Keep ERPNext's invoice due date and simple payment schedule aligned.

	ERPNext derives Sales Invoice.due_date from the maximum payment_schedule due
	date during validation. For a simple one-row schedule, changing only the
	invoice field would therefore appear to save and then revert. Multi-row or
	templated schedules remain owned by ERPNext Payment Terms and fail closed.
	"""
	if not due_value or not doc.meta.has_field("payment_schedule"):
		return

	schedule = list(doc.get("payment_schedule") or [])
	if not schedule:
		# ERPNext will create the standard one-row schedule from due_date.
		return

	if len(schedule) == 1 and not _clean(doc.get("payment_terms_template")):
		schedule[0].due_date = due_value
		return

	current_due_dates = [getdate(row.due_date) for row in schedule if row.get("due_date")]
	current_due_date = max(current_due_dates) if current_due_dates else None
	if current_due_date == due_value:
		return

	frappe.throw(
		_(
			"Due Date is controlled by this invoice's Payment Terms schedule. "
			"Use advanced review to change the payment schedule safely."
		),
		frappe.ValidationError,
	)


def _assert_saved_invoice_dates(doc, posting_value, due_value) -> None:
	if getdate(doc.get("posting_date")) != posting_value:
		frappe.throw(
			_("The requested Posting Date was not saved. Refresh and try again."),
			frappe.ValidationError,
		)
	if due_value and getdate(doc.get("due_date")) != due_value:
		frappe.throw(
			_(
				"The Due Date was recalculated from Payment Terms. "
				"Use advanced review to review the payment schedule."
			),
			frappe.ValidationError,
		)


@frappe.whitelist()
def get_standard_sales_invoice_completion_preview(
	name: str,
	source_mode: str = SOURCE_MODE_STANDARD,
) -> dict[str, Any]:
	"""Return a persistence-free completion review for one governed Sales Invoice."""
	doc = _get_sales_invoice(name)
	preview = _build_preview(doc, source_mode=source_mode)
	from retailedge.invoice_payment_summary import invoice_payment_summaries

	preview["payment_summary"] = invoice_payment_summaries([doc])[doc.name]
	return preview


@frappe.whitelist()
def get_standard_sales_invoice_completion_item_pricing(
	name: str,
	item_code: str,
	qty: float = 1,
	warehouse: str = "",
	posting_date: str = "",
) -> dict[str, Any]:
	"""Price a new Sales Invoice row from the draft's stored Selling Price List."""
	doc = _get_sales_invoice(name)
	company, branch = _validate_invoice_context(doc)
	if cint(doc.docstatus) != 0 or not frappe.has_permission(SALES_INVOICE_DOCTYPE, "write", doc=doc):
		frappe.throw(
			_("Only editable draft Sales Invoices can price additional items here."), frappe.PermissionError
		)
	item_code = _clean(item_code)
	_assert_read("Item", item_code)
	warehouse = _clean(warehouse or doc.get("set_warehouse"))
	if warehouse:
		_validate_warehouse_branch(warehouse, company=company, branch=branch)
	return resolve_sales_item_pricing(
		item_code=item_code,
		company=company,
		customer=_clean(doc.get("customer")),
		branch=branch,
		warehouse=warehouse,
		posting_date=_clean(posting_date or doc.get("posting_date")),
		qty=flt(qty or 1),
		document_price_list=_clean(doc.get("selling_price_list")),
		user=frappe.session.user,
	)


@frappe.whitelist(methods=["POST"])
def update_standard_sales_invoice_draft(
	name: str,
	values: dict | str | None = None,
	expected_modified: str | None = None,
) -> dict[str, Any]:
	"""Update a bounded set of editable fields on one draft Sales Invoice.

	Company, Customer, Branch, item identity and source links remain immutable.
	Stock mode and permitted Stock Locations may be adjusted while the invoice is
	still a draft. ERPNext performs the final validation/recalculation on save.
	"""
	name = _clean(name)
	_lock_sales_invoice(name)
	doc = _get_sales_invoice(name)
	_assert_expected_modified(doc, expected_modified)
	_validate_invoice_context(doc)
	if cint(doc.docstatus) != 0:
		frappe.throw(_("Only draft Sales Invoices can be edited here."), frappe.ValidationError)
	if not frappe.has_permission(SALES_INVOICE_DOCTYPE, "write", doc=doc):
		frappe.throw(_("You do not have permission to edit this Sales Invoice."), frappe.PermissionError)

	company, invoice_branch = _validate_invoice_context(doc)
	edit_blockers = _standard_invoice_blockers(doc, include_date_validation=False)
	edit_blockers.extend(_validate_sales_item_access(doc))
	source_context = _validate_source_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
	)
	edit_blockers.extend(source_context["blockers"])
	stock_context = _validate_stock_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_type=source_context["source_type"],
		source_branch=source_context["source_branch"],
	)
	edit_blockers.extend(stock_context["blockers"])
	edit_blockers = list(dict.fromkeys(edit_blockers))
	if edit_blockers:
		frappe.throw(
			_("Sales Invoice draft editing is blocked:\n- {0}").format("\n- ".join(edit_blockers)),
			frappe.ValidationError,
		)

	if isinstance(values, str):
		values = frappe.parse_json(values)
	if values is None:
		values = {}
	if not isinstance(values, dict):
		frappe.throw(_("Invalid Sales Invoice draft changes."), frappe.ValidationError)

	posting_text = _clean(values.get("posting_date") or doc.get("posting_date"))
	due_text = _clean(values.get("due_date") or doc.get("due_date"))
	if not posting_text:
		frappe.throw(_("Posting Date is required."), frappe.ValidationError)
	try:
		posting_value = getdate(posting_text)
		due_value = getdate(due_text) if due_text else None
	except Exception:
		frappe.throw(_("Enter valid Posting Date and Due Date values."), frappe.ValidationError)
	if due_value and due_value < posting_value:
		frappe.throw(_("Due Date cannot be before Posting Date."), frappe.ValidationError)

	doc.set("posting_date", posting_value)
	if doc.meta.has_field("due_date"):
		doc.set("due_date", due_value)
		_sync_manual_due_date_with_payment_schedule(doc, due_value)
	if doc.meta.has_field("po_no"):
		doc.set("po_no", _clean(values.get("po_no")))
	if doc.meta.has_field("remarks"):
		doc.set("remarks", _clean(values.get("remarks")))
	if doc.meta.has_field("update_stock") and "update_stock" in values:
		doc.set("update_stock", cint(values.get("update_stock") or 0))

	requested_items = values.get("items")
	if requested_items is not None:
		update_draft_items(
			doc,
			requested_items,
			company=_clean(doc.get("company")),
			branch=_stored_branch(doc),
			customer=_clean(doc.get("customer")),
			posting_date=str(posting_value),
			default_warehouse=_clean(doc.get("set_warehouse")),
			selected_price_list=_clean(doc.get("selling_price_list")),
		)

	# ERPNext owns taxes, totals, source quantity limits, credit controls and
	# stock/accounting validation. No ledger is posted by saving this draft.
	doc.save()
	doc.reload()
	_assert_saved_invoice_dates(doc, posting_value, due_value)
	result = _build_preview(doc)
	result["persistence"] = "draft_update"
	return result


@frappe.whitelist(methods=["POST"])
def update_standard_sales_invoice_dates(
	name: str,
	posting_date: str | None = None,
	due_date: str | None = None,
	expected_modified: str | None = None,
) -> dict[str, Any]:
	"""Update posting/due dates on one draft Sales Invoice and re-run ERPNext validation."""
	name = _clean(name)
	_lock_sales_invoice(name)
	doc = _get_sales_invoice(name)
	_assert_expected_modified(doc, expected_modified)
	_validate_invoice_context(doc)
	if cint(doc.get("is_return")) or _clean(doc.get("return_against")):
		frappe.throw(
			_("Return / Credit Note dates remain owned by the governed Sales Return workflow."),
			frappe.ValidationError,
		)
	if cint(doc.docstatus) != 0:
		frappe.throw(_("Only draft Sales Invoices can have dates edited here."), frappe.ValidationError)
	if not frappe.has_permission(SALES_INVOICE_DOCTYPE, "write", doc=doc):
		frappe.throw(_("You do not have permission to edit this Sales Invoice."), frappe.PermissionError)

	posting_text = _clean(posting_date or doc.get("posting_date"))
	due_text = _clean(due_date or doc.get("due_date"))
	if not posting_text:
		frappe.throw(_("Posting Date is required."), frappe.ValidationError)
	try:
		posting_value = getdate(posting_text)
		due_value = getdate(due_text) if due_text else None
	except Exception:
		frappe.throw(_("Enter valid Posting Date and Due Date values."), frappe.ValidationError)
	if due_value and due_value < posting_value:
		frappe.throw(_("Due Date cannot be before Posting Date."), frappe.ValidationError)

	doc.set("posting_date", posting_value)
	if doc.meta.has_field("due_date"):
		doc.set("due_date", due_value)
		_sync_manual_due_date_with_payment_schedule(doc, due_value)

	# Saving the draft deliberately delegates fiscal-year, payment-term and
	# accounting validation back to ERPNext. Submitted documents are never changed.
	doc.save()
	doc.reload()
	_assert_saved_invoice_dates(doc, posting_value, due_value)
	result = _build_preview(doc)
	result["persistence"] = "draft_update"
	return result


@frappe.whitelist(methods=["POST"])
def submit_standard_sales_invoice(
	name: str,
	expected_modified: str | None = None,
	source_mode: str = SOURCE_MODE_STANDARD,
) -> dict[str, Any]:
	"""Submit one reviewed standard Sales Invoice through native ERPNext accounting."""
	name = _clean(name)
	_lock_sales_invoice(name)
	doc = _get_sales_invoice(name)
	_assert_expected_modified(doc, expected_modified)
	company, invoice_branch = _validate_invoice_context(doc)

	source_mode = _clean(source_mode) or SOURCE_MODE_STANDARD
	blockers = _standard_invoice_blockers(doc, source_mode=source_mode)
	blockers.extend(_validate_sales_item_access(doc))
	source_context = _completion_source_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_mode=source_mode,
	)
	blockers.extend(source_context["blockers"])
	stock_context = _validate_stock_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_type=source_context["source_type"],
		source_branch=source_context["source_branch"],
	)
	blockers.extend(stock_context["blockers"])
	if blockers:
		frappe.throw("<br>".join(list(dict.fromkeys(blockers))))

	workflow_readiness = get_workflow_readiness(
		doctype=SALES_INVOICE_DOCTYPE,
		doc=doc,
	)
	if _clean(workflow_readiness.get("source")) == "frappe":
		frappe.throw(
			_(
				"Sales Invoice is controlled by active Workflow {0}. Use the available workflow action shown here."
			).format(workflow_readiness.get("workflow") or _("configured workflow")),
			frappe.ValidationError,
		)

	if not frappe.has_permission(SALES_INVOICE_DOCTYPE, "submit", doc=doc):
		frappe.throw(
			_("You do not have permission to submit this Sales Invoice."),
			frappe.PermissionError,
		)

	outstanding_policy = {}
	if source_mode == SOURCE_MODE_SALES_RETURN:
		source = frappe.get_doc(SALES_INVOICE_DOCTYPE, source_context["source_name"])
		outstanding_policy = apply_sales_return_outstanding_policy(source, doc)

	# ERPNext remains authoritative for GL, receivable/outstanding, tax, loyalty,
	# source billing status and Stock Ledger/valuation when update_stock is enabled.
	doc.submit()
	if cint(doc.docstatus) != 1:
		frappe.throw(
			_("Sales Invoice {0} was not submitted. Refresh and review the document before retrying.").format(
				name
			)
		)
	doc.reload()
	return {
		"doctype": SALES_INVOICE_DOCTYPE,
		"name": doc.name,
		"modified": _clean(doc.get("modified")),
		"docstatus": cint(doc.docstatus),
		"status": _clean(doc.get("status")) or "Submitted",
		"company": _clean(doc.get("company")),
		"branch": _stored_branch(doc) or stock_context["effective_branch"],
		"customer": _clean(doc.get("customer")),
		"outstanding_amount": flt(doc.get("outstanding_amount")),
		"update_stock": bool(cint(doc.get("update_stock"))),
		"is_return": bool(cint(doc.get("is_return"))),
		"return_against": _clean(doc.get("return_against")),
		"return_outstanding_policy": outstanding_policy,
		"source_mode": source_mode,
		"source_type": source_context["source_type"],
		"source_name": source_context["source_name"],
		"source_of_truth": "ERPNext native submit",
		"route": f"/app/sales-invoice/{doc.name}",
	}


@frappe.whitelist(methods=["POST"])
def apply_standard_sales_invoice_workflow_action(
	name: str,
	action: str,
	expected_modified: str | None = None,
	expected_workflow_state: str | None = None,
	source_mode: str = SOURCE_MODE_STANDARD,
) -> dict[str, Any]:
	"""Apply one Frappe Workflow action to a reviewed standard Sales Invoice."""
	name = _clean(name)
	action = _clean(action)
	if not action:
		frappe.throw(_("Workflow action is required."))

	_lock_sales_invoice(name)
	doc = _get_sales_invoice(name)
	expected_modified = _assert_expected_modified(doc, expected_modified)
	company, invoice_branch = _validate_invoice_context(doc)

	source_mode = _clean(source_mode) or SOURCE_MODE_STANDARD
	blockers = _standard_invoice_blockers(doc, source_mode=source_mode)
	blockers.extend(_validate_sales_item_access(doc))
	source_context = _completion_source_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_mode=source_mode,
	)
	blockers.extend(source_context["blockers"])
	stock_context = _validate_stock_context(
		doc,
		company=company,
		invoice_branch=invoice_branch,
		source_type=source_context["source_type"],
		source_branch=source_context["source_branch"],
	)
	blockers.extend(stock_context["blockers"])
	if blockers:
		frappe.throw("<br>".join(list(dict.fromkeys(blockers))))

	workflow_readiness = get_workflow_readiness(
		doctype=SALES_INVOICE_DOCTYPE,
		doc=doc,
	)
	if _clean(workflow_readiness.get("source")) != "frappe":
		frappe.throw(
			_("No active workflow owns this Sales Invoice."),
			frappe.ValidationError,
		)

	if source_mode == SOURCE_MODE_SALES_RETURN:
		source = frappe.get_doc(SALES_INVOICE_DOCTYPE, source_context["source_name"])
		previous_update_outstanding = (
			cint(doc.get("update_outstanding_for_self"))
			if doc.meta.has_field("update_outstanding_for_self")
			else 0
		)
		policy = apply_sales_return_outstanding_policy(source, doc)
		if doc.meta.has_field("update_outstanding_for_self") and previous_update_outstanding != cint(
			policy["update_outstanding_for_self"]
		):
			doc.save()
			doc.reload()
			expected_modified = _clean(doc.get("modified"))

	result = apply_document_workflow_action(
		doctype=SALES_INVOICE_DOCTYPE,
		name=name,
		action=action,
		expected_modified=expected_modified,
		expected_state=str(expected_workflow_state or ""),
	)
	if cint(result.get("docstatus")) == 1:
		current = _get_sales_invoice(name)
		result.update(
			{
				"company": _clean(current.get("company")),
				"branch": _stored_branch(current) or stock_context["effective_branch"],
				"customer": _clean(current.get("customer")),
				"outstanding_amount": flt(current.get("outstanding_amount")),
				"update_stock": bool(cint(current.get("update_stock"))),
				"is_return": bool(cint(current.get("is_return"))),
				"return_against": _clean(current.get("return_against")),
				"return_outstanding_policy": source_context.get("outstanding_policy") or {},
				"source_mode": source_mode,
				"source_type": source_context["source_type"],
				"source_name": source_context["source_name"],
			}
		)
	return result
