"""Keep private count fingerprints out of generic native HTTP write responses."""

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _

_SAFE_WRITE = ContextVar("retailedge_stock_count_safe_write", default=False)


@contextmanager
def safe_count_write():
	"""Only server-owned entry points with masked responses may enter."""
	token = _SAFE_WRITE.set(True)
	try:
		yield
	finally:
		_SAFE_WRITE.reset(token)


def _http_request_active():
	return getattr(frappe.local, "request", None) is not None


def require_safe_item_count_write():
	# Trusted server-side services and Administrator retain native access.
	# Generic client/REST save and insert paths return unmasked documents in
	# the pinned Frappe runtime. Do not rely on client-controlled flags or cmd.
	if frappe.session.user != "Administrator" and _http_request_active() and not _SAFE_WRITE.get():
		frappe.throw(
			_("Save or approve this count through the Stock Count workspace or its Advanced form."),
			frappe.PermissionError,
		)


@frappe.whitelist(methods=["POST", "PUT"])
def savedocs(doc: str, action: str):
	"""Delegate to native Desk save, which applies field-level read masks."""
	from frappe.desk.form.save import savedocs as native_savedocs

	with safe_count_write():
		return native_savedocs(doc, action)
