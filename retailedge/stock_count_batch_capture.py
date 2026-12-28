"""Native batch quantity evidence persistence; no approval or stock posting."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, get_datetime

from retailedge.stock_count_batch_evidence import prepare_batch_draft_evidence

_SCOPE = ("company", "branch", "warehouse", "as_at_date")
_PHYSICAL_FIELDS = ("item_code", "batch_no", "counted", "physical_qty", "reason")
_PREVIOUS_FIELDS = _PHYSICAL_FIELDS + ("counted_by", "counted_on")


def batch_capture_enabled():
	return bool(cint(frappe.conf.get("retailedge_stock_count_batch_capture_enabled", 0)))


def require_batch_capture(doc):
	from retailedge.stock_count_access import COUNT
	from retailedge.stock_count_batch_access import capture_context_matches

	user = frappe.session.user
	if not batch_capture_enabled():
		frappe.throw(_("Batch Stock Count capture is not enabled for this user."), frappe.PermissionError)
	if user != "Administrator":
		ptype = "create" if doc.is_new() else "write"
		if (
			not capture_context_matches(doc, user, ptype)
			or not frappe.has_permission(COUNT, ptype, doc=doc, ignore_share_permissions=True)
		):
			frappe.throw(_("Record batch quantities through the Stock Count workspace."), frappe.PermissionError)
		previous = doc.get_doc_before_save()
		if (doc.get("evidence") or "") != ((previous.get("evidence") if previous else None) or ""):
			frappe.throw(_("The attached count sheet cannot be changed here."), frappe.PermissionError)
	if cint(doc.docstatus):
		frappe.throw(_("Batch Stock Count approval is not enabled."))


def _key(row):
	return row.get("item_code"), row.get("batch_no")


def _previous_evidence(previous):
	return {
		**{field: previous.get(field) for field in _SCOPE},
		"cutoff": get_datetime(previous.baseline_cutoff).isoformat() if previous.baseline_cutoff else None,
		"selected_items": sorted({row.item_code for row in previous.get("items") or []}),
		"ledger_fingerprint": previous.ledger_fingerprint,
		"items": [{field: row.get(field) for field in _PREVIOUS_FIELDS} for row in previous.get("items") or []],
	}


def apply_batch_capture(doc, previous):
	"""Derive every saved field from a native frozen baseline and exact prior document."""
	require_batch_capture(doc)
	rows = doc.get("items") or []
	if not rows:
		frappe.throw(_("Select at least one batch-tracked item to count."))
	args = {field: doc.get(field) for field in _SCOPE}
	if previous is None:
		# Initial input is an item selection, not a caller-defined batch list.
		# Physical evidence is entered only against the saved complete batch sheet.
		if any(
			row.get("batch_no") or row.get("counted") not in (None, "", 0, "0")
			or row.get("physical_qty") not in (None, "", 0, "0") or row.get("reason")
			for row in rows
		):
			frappe.throw(_("Save the complete batch count sheet before entering physical quantities."))
		evidence = prepare_batch_draft_evidence(**args, item_codes=[row.item_code for row in rows])
		doc.set("items", evidence["items"])
		# Native insert initially names the selector children before validate.
		# Replace them with server-derived child rows, and use native lifecycle
		# helpers to initialize the actual children that will be inserted.
		doc.set_parent_in_children()
		doc.set_name_in_children()
		for row in doc.get("items"):
			# The parent already received its native insert timestamps.
			# Do not enter the native currently-saving lifecycle a second time.
			row.owner, row.creation = doc.owner, doc.creation
			row.modified_by, row.modified = doc.modified_by, doc.modified
		doc._validate_links()
	else:
		old_rows = {_key(row): row.name for row in previous.get("items") or []}
		current = {_key(row): row for row in rows}
		if (
			len(current) != len(rows) or set(current) != set(old_rows)
			or any(row.name != old_rows[key] for key, row in current.items())
		):
			frappe.throw(_("The saved batch count identities cannot be changed."))
		evidence = prepare_batch_draft_evidence(
			**args, item_codes=sorted({row.item_code for row in rows}),
			rows=[{field: row.get(field) for field in _PHYSICAL_FIELDS} for row in rows],
			previous=_previous_evidence(previous),
		)
		for source in evidence["items"]:
			current[_key(source)].update(source)
	doc.baseline_cutoff = evidence["cutoff"]
	doc.ledger_fingerprint = evidence["ledger_fingerprint"]
	doc.later_movements = int(evidence["later_movements"])
	doc.currency = frappe.db.get_value("Company", doc.company, "default_currency")
	# These are batch-row counts in the isolated development record.
	# Stay in Counting even if every batch has been physically counted:
	# per-batch monetary evidence and posting are not qualified.
	doc.items_counted = evidence["batches_counted"]
	doc.variance_items = evidence["batches_with_differences"]
	from retailedge.stock_count_batch_access import batch_review_enabled

	doc.count_status = "Ready for Review" if batch_review_enabled() and evidence["complete"] else "Counting"
