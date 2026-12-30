"""Persist quantity-only serial evidence on the existing native Count."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, get_datetime

from retailedge.stock_count_access import COUNT
from retailedge.stock_count_serial_access import capture_context_matches, serial_capture_enabled
from retailedge.stock_count_serial_evidence import prepare_serial_draft_evidence

_SCOPE = ("company", "branch", "warehouse", "as_at_date")
_PHYSICAL = ("item_code", "serial_no", "batch_no", "counted", "physical_qty", "reason")


def identity(row):
	return row.get("item_code"), row.get("serial_no"), row.get("batch_no") or ""


def _physical(row):
	return {**{field: row.get(field) for field in _PHYSICAL}, "batch_no": row.get("batch_no") or ""}


def require_serial_capture(doc):
	user = frappe.session.user
	if not serial_capture_enabled() or cint(doc.docstatus):
		frappe.throw(_("Serial count entry is not available."), frappe.PermissionError)
	if user != "Administrator":
		ptype = "create" if doc.is_new() else "write"
		if not capture_context_matches(doc, user, ptype) or not frappe.has_permission(
			COUNT, ptype, doc=doc, ignore_share_permissions=True,
		):
			frappe.throw(_("Record serial quantities through the Stock Count workspace."), frappe.PermissionError)
		previous = doc.get_doc_before_save()
		if (doc.get("evidence") or "") != ((previous.get("evidence") if previous else None) or ""):
			frappe.throw(_("The attached count sheet cannot be changed here."), frappe.PermissionError)


def apply_serial_capture(doc, previous):
	require_serial_capture(doc)
	rows = doc.get("items") or []
	if not rows:
		frappe.throw(_("Select at least one serialized stock item."))
	args = {field: doc.get(field) for field in _SCOPE}
	if previous is None:
		if any(row.get("serial_no") or row.get("batch_no")
			or row.get("counted") not in (None, "", 0, "0")
			or row.get("physical_qty") not in (None, "", 0, "0") or row.get("reason") for row in rows):
			frappe.throw(_("Save the complete serial count sheet before recording presence."))
		evidence = prepare_serial_draft_evidence(**args, item_codes=[row.item_code for row in rows])
		doc.set("items", evidence["items"])
		doc.set_parent_in_children()
		doc.set_name_in_children()
		for row in doc.get("items"):
			row.owner, row.creation = doc.owner, doc.creation
			row.modified_by, row.modified = doc.modified_by, doc.modified
		doc._validate_links()
	else:
		old = {identity(row): row.name for row in previous.get("items") or []}
		current = {identity(row): row for row in rows}
		if len(current) != len(rows) or set(current) != set(old) or any(
			row.name != old[key] for key, row in current.items()
		):
			frappe.throw(_("The saved serial count identities cannot be changed."))
		prior = {
			**{field: previous.get(field) for field in _SCOPE},
			"cutoff": get_datetime(previous.baseline_cutoff).isoformat() if previous.baseline_cutoff else None,
			"selected_items": sorted({row.item_code for row in previous.get("items")}),
			"ledger_fingerprint": previous.ledger_fingerprint,
			"items": [{**_physical(row), "counted_by": row.counted_by, "counted_on": row.counted_on}
				for row in previous.get("items")],
		}
		evidence = prepare_serial_draft_evidence(**args, item_codes=prior["selected_items"],
			rows=[_physical(row) for row in rows], previous=prior)
		for source in evidence["items"]:
			current[identity(source)].update(source)
	doc.baseline_cutoff = evidence["cutoff"]
	doc.ledger_fingerprint = evidence["ledger_fingerprint"]
	doc.later_movements = int(evidence["later_movements"])
	doc.currency = frappe.db.get_value("Company", doc.company, "default_currency")
	doc.items_counted = evidence["serials_counted"]
	doc.variance_items = evidence["serials_with_differences"]
	from retailedge.stock_count_serial_access import serial_review_enabled

	doc.count_status = "Ready for Review" if serial_review_enabled() and evidence["complete"] else "Counting"
