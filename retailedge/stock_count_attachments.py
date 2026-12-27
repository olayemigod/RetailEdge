"""Protect Stock Count evidence through native File lifecycle and read paths."""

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


def _url_is_count_attachment(url):
	if not url or not frappe.db.table_exists(COUNT):
		return False
	return bool(_referenced(url) or frappe.db.exists("File", {
		"file_url": url, "attached_to_doctype": COUNT,
	}))


def is_count_file(doc):
	return doc.get("attached_to_doctype") == COUNT or _url_is_count_attachment(doc.get("file_url"))


def _has_url_alias(doc):
	url = doc.get("file_url")
	return bool(url and frappe.db.exists("File", {
		"file_url": url, "name": ["!=", doc.get("name") or ""],
	}))


def _parent_permission(doc, ptype, user):
	"""Enforce the exact parent, even for a former File owner or shared URL."""
	if doc.get("attached_to_doctype") != COUNT or not cint(doc.get("is_private")):
		return False
	name = doc.get("attached_to_name")
	url = doc.get("file_url")
	if (not name or (url and not str(url).startswith("/private/files/"))
		or not frappe.db.exists(COUNT, name) or _has_url_alias(doc)):
		return False
	return frappe.has_permission(
		COUNT, ptype, doc=name, user=user, ignore_share_permissions=True, print_logs=False,
	)


def has_file_permission(doc, ptype=None, user=None, debug=False):
	"""Supplement native File permissions; never grant unrelated File access."""
	if not is_count_file(doc):
		return True
	user = user or frappe.session.user
	if ptype in (None, "read", "select"):
		return _parent_permission(doc, "read", user)
	if ptype in ("create", "write", "delete"):
		return _parent_permission(doc, "write", user)
	return False


def get_file_permission_query_conditions(user=None, doctype=None):
	"""Count evidence is discovered through its governed parent, not File Manager.

	Do not expose count filenames or URL aliases through a generic File list.
	The parent detail and private downloads still use the exact parent check.
	"""
	if (user or frappe.session.user) == "Administrator" or not frappe.db.table_exists(COUNT):
		return ""
	return f"""
		COALESCE(`tabFile`.`attached_to_doctype`, '') != '{COUNT}'
		AND NOT EXISTS (
			SELECT 1 FROM `tabFile` AS count_file
			WHERE count_file.`attached_to_doctype` = '{COUNT}'
			AND count_file.`file_url` = `tabFile`.`file_url`
			AND `tabFile`.`file_url` != ''
		)
		AND NOT EXISTS (
			SELECT 1 FROM `tab{COUNT}` AS count_doc
			WHERE count_doc.`evidence` = `tabFile`.`file_url`
			AND `tabFile`.`file_url` != ''
		)
	"""


def _reject_access():
	frappe.throw(_("You do not have permission to access this count sheet."), frappe.PermissionError)


def _reject_alias():
	frappe.throw(_("Upload a separate count sheet. Stock Count evidence cannot share a file with another attachment."))


def _reject_change():
	frappe.throw(_("This count sheet is retained as Stock Count evidence and cannot be changed or removed."))


class StockCountFileEvidenceMixin:
	"""Cooperative extension: preserve native behavior for unrelated Files."""

	def before_insert(self):
		if self.get("attached_to_doctype") == COUNT:
			if not cint(self.get("is_private")) or (self.get("file_url") and not self.file_url.startswith("/private/files/")):
				frappe.throw(_("Stock Count evidence must be a private uploaded file."))
			if _has_url_alias(self):
				_reject_alias()
			if not _parent_permission(self, "write", frappe.session.user):
				_reject_access()
		elif _url_is_count_attachment(self.get("file_url")):
			_reject_alias()
		return super().before_insert()

	def is_downloadable(self):
		# Both /private/files and native download_file use this method.
		return has_file_permission(self, "read") and super().is_downloadable()

	def get_content(self, *args, **kwargs):
		# Native File.zip_files calls the module-level File permission function,
		# then this method. The parent check must also live at the byte boundary.
		if not has_file_permission(self, "read"):
			_reject_access()
		return super().get_content(*args, **kwargs)

	def make_thumbnail(self, *args, **kwargs):
		# Native thumbnails are written under public/. Never generate a public
		# derivative of a count sheet, even for an authorized user.
		if is_count_file(self):
			return None
		return super().make_thumbnail(*args, **kwargs)

	def unzip(self):
		if is_count_file(self):
			frappe.throw(_("Count sheets cannot be extracted into separate files."))
		return super().unzip()

	def save_file(self, *args, **kwargs):
		# Native optimize_file writes bytes before saving the File document.
		if not self.is_new() and is_count_file(self):
			_reject_change()
		return super().save_file(*args, **kwargs)

	def validate(self):
		previous = self.get_doc_before_save()
		if previous and is_count_file(previous):
			if any(str(self.get(field) or "") != str(previous.get(field) or "") for field in (
				"file_url", "is_private", "attached_to_doctype", "attached_to_name",
				"attached_to_field", "content_hash", "file_name", "thumbnail_url",
			)) or self.get("content"):
				_reject_change()
		if self.get("attached_to_doctype") == COUNT:
			if previous and previous.attached_to_doctype != COUNT:
				_reject_alias()
			if not cint(self.get("is_private")) or not str(self.get("file_url") or "").startswith("/private/files/"):
				frappe.throw(_("Stock Count evidence must be a private uploaded file."))
			if _has_url_alias(self):
				_reject_alias()
			if self.get("thumbnail_url"):
				frappe.throw(_("Upload a count sheet without a public thumbnail."))
			if not previous and not _parent_permission(self, "write", frappe.session.user):
				_reject_access()
		elif _url_is_count_attachment(self.get("file_url")):
			_reject_alias()
		super().validate()

	def validate_protected_file(self):
		if _referenced(self.get("file_url")) or (is_count_file(self) and (
			self.get("attached_to_doctype") != COUNT or _has_url_alias(self)
		)):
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
	if _has_url_alias(file) or file.get("thumbnail_url"):
		frappe.throw(_("Upload a separate private count sheet without a public thumbnail."))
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
