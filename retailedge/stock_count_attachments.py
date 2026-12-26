"""Protect native File evidence referenced by a saved Stock Count."""

from __future__ import annotations

import hashlib

import frappe
from frappe import _
from frappe.utils import cint

from retailedge.stock_count_access import COUNT


def _referenced(file_url):
	return bool(
		file_url and frappe.db.table_exists(COUNT)
		and frappe.db.exists(COUNT, {"evidence": file_url})
	)


def _reject_change():
	frappe.throw(_("This count sheet is retained as Stock Count evidence and cannot be changed or removed."))


class StockCountFileEvidenceMixin:
	"""Use native File lifecycle; check before native disk changes/deletion."""

	def save_file(self, *args, **kwargs):
		# Native optimize_file writes bytes before saving the File document.
		if not self.is_new() and _referenced(self.get("file_url")):
			_reject_change()
		return super().save_file(*args, **kwargs)

	def validate(self):
		previous = self.get_doc_before_save()
		if (self.is_new() or (previous and previous.file_url != self.get("file_url"))) and _referenced(self.get("file_url")):
			frappe.throw(_("A saved count sheet cannot be copied to another attachment."))
		if previous and _referenced(previous.file_url):
			if any(str(self.get(field) or "") != str(previous.get(field) or "") for field in (
				"file_url", "is_private", "attached_to_doctype", "attached_to_name",
				"attached_to_field", "content_hash", "file_name",
			)) or self.get("content"):
				_reject_change()
		if self.get("attached_to_doctype") == COUNT and not cint(self.get("is_private")):
			frappe.throw(_("Stock Count evidence must be private."))
		super().validate()

	def validate_protected_file(self):
		if _referenced(self.get("file_url")):
			_reject_change()
		return super().validate_protected_file()


def evidence_digest(doc):
	"""Read only a local, private File actually attached to this exact count."""
	url = doc.get("evidence")
	if not url:
		return None
	if not isinstance(url, str) or not url.startswith("/private/files/"):
		frappe.throw(_("Select a private file attached to this Stock Count."))
	name = frappe.db.get_value("File", {
		"file_url": url, "attached_to_doctype": COUNT,
		"attached_to_name": doc.name, "is_private": 1,
	}, "name", for_update=True)
	if not name:
		frappe.throw(_("The attached count sheet is unavailable."))
	file = frappe.get_doc("File", name)
	if not frappe.has_permission("File", "read", doc=file, ignore_share_permissions=True):
		frappe.throw(_("You do not have permission to read this count sheet."), frappe.PermissionError)
	try:
		content = file.get_content(encodings=[])
	except OSError:
		frappe.throw(_("The attached count sheet is unavailable."))
	if not isinstance(content, bytes):
		frappe.throw(_("The attached count sheet could not be verified."))
	return hashlib.sha256(content).hexdigest()


def apply_evidence_digest(doc, previous):
	digest = evidence_digest(doc)
	if previous and doc.get("evidence") == previous.get("evidence") and previous.get("evidence_sha256"):
		if digest != previous.get("evidence_sha256"):
			frappe.throw(_("The attached count sheet has changed. Start a recount."))
	doc.evidence_sha256 = digest
