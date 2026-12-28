"""Keep internal evidence fingerprints out of ordinary native audit history.

Frappe Desk reads raw Version.data after the parent permission check. Keep
native business diffs, but do not duplicate private evidence values into that
timeline. Independent Version discovery is not a count permission boundary.
"""

from __future__ import annotations

import frappe

COUNT_VERSION_TYPES = frozenset({
	"RetailEdge Stock Count", "RetailEdge Stock Count Item",
	"RetailEdge Stock Count Valuation", "RetailEdge Stock Count Handoff",
	"RetailEdge Stock Count Recount",
})
_PRIVATE_FIELDS = frozenset({
	"ledger_fingerprint", "evidence_sha256",
	# Old development-only quantity schemas contained monetary evidence.
	"valuation_rate", "variance_value", "cost_available",
	"shortage_value", "excess_value", "net_variance_value",
})


def _business_changes(changes):
	return [change for change in changes if change[0] not in _PRIVATE_FIELDS]


def sanitize_count_version(doc, method=None):
	"""Native before_insert: retain business changes, not generated secrets.

	Do not edit previously persisted audit rows or unrelated Version records.
	Native get_diff produces changed/added/removed/row_changed arrays. Preserve
	the native envelope, impersonation attribution and all business changes.
	"""
	if doc.get("ref_doctype") not in ("RetailEdge Stock Count", "RetailEdge Stock Count Item") or not doc.get("data"):
		return
	data = frappe.parse_json(doc.data)
	if "changed" in data:
		data["changed"] = _business_changes(data["changed"])
	for field in ("added", "removed"):
		if field in data:
			data[field] = [
				[table, {key: value for key, value in row.items() if key not in _PRIVATE_FIELDS}]
				for table, row in data[field]
			]
	if "row_changed" in data:
		data["row_changed"] = [
			[table, index, name, changes]
			for table, index, name, diff in data["row_changed"]
			if (changes := _business_changes(diff))
		]
	doc.data = frappe.as_json(data)


def has_version_permission(doc, ptype=None, user=None, debug=False):
	"""Do not grant independent count history access via generic Version."""
	return (user or frappe.session.user) == "Administrator" or doc.get("ref_doctype") not in COUNT_VERSION_TYPES


def get_version_permission_query_conditions(user=None, doctype=None):
	if (user or frappe.session.user) == "Administrator":
		return ""
	types = ", ".join(frappe.db.escape(name) for name in sorted(COUNT_VERSION_TYPES))
	return f"COALESCE(`tabVersion`.`ref_doctype`, '') NOT IN ({types})"
