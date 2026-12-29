"""Keep private count fingerprints out of generic native HTTP write responses."""

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _

_SAFE_WRITE = ContextVar("retailedge_stock_count_safe_write", default=False)
_DESK_SAVE = "frappe.desk.form.save.savedocs"
_DESK_V1_PATHS = frozenset({f"/api/method/{_DESK_SAVE}", f"/api/v1/method/{_DESK_SAVE}"})
_DESK_V2_PATH = f"/api/v2/method/{_DESK_SAVE}"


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


def _native_desk_save_request():
	"""Recognize the pinned native masked-response dispatcher, not a client flag.

	Frappe app.py dispatches a supplied cmd before routing an API path. V1
	subsequently sets cmd to the routed method, whereas v2 may leave it empty.
	Require both the actual native RPC path and a consistent dispatched cmd.
	An app override or API Server Script can change the response, so deny
	those compositions rather than claiming the native mask is guaranteed.
	"""
	request = getattr(frappe.local, "request", None)
	if request is None or getattr(request, "method", None) not in ("POST", "PUT"):
		return False
	path = getattr(request, "path", None)
	if path not in _DESK_V1_PATHS and path != _DESK_V2_PATH:
		return False
	cmd = (getattr(frappe.local, "form_dict", None) or {}).get("cmd")
	if path in _DESK_V1_PATHS:
		if cmd != _DESK_SAVE:
			return False
	elif path == _DESK_V2_PATH:
		if cmd not in (None, "", _DESK_SAVE):
			return False
	else:
		return False
	if frappe.override_whitelisted_method(_DESK_SAVE) != _DESK_SAVE:
		return False
	from frappe.core.doctype.server_script.server_script_utils import get_server_script_map

	return not get_server_script_map().get("_api", {}).get(_DESK_SAVE)


def require_safe_item_count_write():
	# Trusted server-side services and Administrator retain native access.
	# EdgeSuite's server-owned context or the unmodified native Desk response
	# may write; generic write responses remain denied. Native permission and
	# document validation are still enforced by the controller.
	if (
		frappe.session.user != "Administrator" and _http_request_active()
		and not _SAFE_WRITE.get() and not _native_desk_save_request()
	):
		frappe.throw(
			_("Save or approve this count through the Stock Count workspace or its Advanced form."),
			frappe.PermissionError,
		)
