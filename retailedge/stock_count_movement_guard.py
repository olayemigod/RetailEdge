"""Internal ledger-state guard; never an RPC or authorization boundary."""

from __future__ import annotations

import hashlib
import hmac
import json

import frappe
from frappe import _
from frappe.utils import cint, get_datetime
from frappe.utils.password import get_encryption_key

from retailedge.reporting_batches import batched_names, iter_named_rows

_LEDGER_FIELDS = (
	"name", "item_code", "posting_datetime", "creation", "modified", "actual_qty",
	"qty_after_transaction", "valuation_rate", "stock_value", "stock_value_difference",
	"stock_queue", "is_cancelled", "voucher_type", "voucher_no", "voucher_detail_no",
)


NATIVE_LEDGER_INDEX = "item_code_warehouse_posting_datetime_creation_index"


def lock_ledger_ranges(snapshot: dict) -> None:
	"""Acquire current-read native index ranges for the transaction lifetime.

	Only the tested MariaDB repeatable-read contract is accepted. No manual
	commit, session isolation changes or core hooks are introduced.
	"""
	if frappe.db.db_type != "mariadb":
		frappe.throw(_("Stock Count posting is not available on this database."))
	isolation = str(frappe.db.sql("SELECT @@tx_isolation")[0][0]).upper().replace(" ", "-")
	if isolation != "REPEATABLE-READ" or cint(frappe.db.sql("SELECT @@autocommit")[0][0]):
		frappe.throw(_("Stock Count posting requires an active stock transaction."))
	index = frappe.db.sql(
		"SHOW INDEX FROM `tabStock Ledger Entry` WHERE Key_name = %s",
		(NATIVE_LEDGER_INDEX,), as_dict=True,
	)
	if [row.Column_name for row in sorted(index, key=lambda row: row.Seq_in_index)] != [
		"item_code", "warehouse", "posting_datetime", "creation",
	]:
		frappe.throw(_("Stock ledger configuration must be reviewed before posting this count."))
	for code in sorted({row["item_code"] for row in snapshot["items"]}):
		frappe.db.sql(
			"""SELECT name FROM `tabStock Ledger Entry`
			FORCE INDEX (item_code_warehouse_posting_datetime_creation_index)
			WHERE item_code = %s AND warehouse = %s FOR UPDATE""",
			(code, snapshot["warehouse"]),
		)


def _current_rows(**kwargs):
	# Called only after acquiring the full native item/warehouse index ranges.
	# Keyset pagination and DB ordering match the original nonlocking digest.
	return frappe.db.get_values(
		"Stock Ledger Entry", kwargs["filters"], kwargs["fields"],
		order_by=kwargs["order_by"], limit=kwargs["limit_page_length"],
		as_dict=True, for_update=True,
	)


def read_ledger_guard(snapshot: dict, *, locked: bool = False) -> dict:
	"""Fingerprint complete ledger state of a previously authorized baseline.

	Native balance reads must validate the exact company, warehouse and items
	before invoking this internal helper. Read cancelled and future entries
	as well as historical entries; do not expose raw ledger rows or amounts.
	Reposting may change derived ledger fields without updating modified.
	"""
	# Conservative until native affected-item repost coverage is qualified.
	repost_filters = {"docstatus": 1, "status": ["in", ["Queued", "In Progress", "Failed"]]}
	pending = (
		frappe.db.get_value("Repost Item Valuation", repost_filters, "name", for_update=True)
		if locked else frappe.db.exists("Repost Item Valuation", repost_filters)
	)
	if pending:
		frappe.throw(_("Stock valuation is awaiting recalculation. Retry after it is complete."))

	cutoff = get_datetime(snapshot["cutoff"])
	codes = sorted({row["item_code"] for row in snapshot["items"]})
	digest = hmac.new(get_encryption_key().encode(), digestmod=hashlib.sha256)
	digest.update(json.dumps(
		[snapshot["company"], snapshot["warehouse"], cutoff.isoformat(), codes],
		separators=(",", ":"), ensure_ascii=True,
	).encode())
	later_movements = False
	for batch in batched_names(codes):
		# Intentional internal complete read, after native and branch scope
		# validation. Applying visibility filters here could miss a movement.
		rows = iter_named_rows(
			_current_rows if locked else lambda **kwargs: frappe.get_all("Stock Ledger Entry", **kwargs),
			filters={
				"company": snapshot["company"],
				"warehouse": snapshot["warehouse"],
				"item_code": ["in", batch],
			},
			fields=list(_LEDGER_FIELDS),
		)
		for row in rows:
			digest.update(json.dumps(
				[row.get(field) for field in _LEDGER_FIELDS],
				default=str, ensure_ascii=True, separators=(",", ":"),
			).encode())
			if not cint(row.get("is_cancelled")) and get_datetime(row["posting_datetime"]) > cutoff:
				later_movements = True
	return {"fingerprint": digest.hexdigest(), "later_movements": later_movements}


def assert_unchanged(expected: str, current: dict) -> None:
	if not expected or expected != current["fingerprint"]:
		frappe.throw(_("Stock movements or valuation changed. Clear the physical counts and recount."))
