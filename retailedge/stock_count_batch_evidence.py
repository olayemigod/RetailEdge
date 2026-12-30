"""Internal draft batch evidence preparation only; no persistence, RPC or posting."""

from __future__ import annotations

from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from retailedge.stock_count_batch_baseline import read_batch_count_baseline
from retailedge.stock_count_batch_guard import read_batch_ledger_guard
from retailedge.stock_count_evidence import resolve_physical_count
from retailedge.stock_count_movement_guard import assert_unchanged

_SCOPE = ("company", "branch", "warehouse", "as_at_date")


def _scope_changed():
	frappe.throw(_("Start a recount before changing the selected batches or count scope."))


def _index(rows):
	if not isinstance(rows, list):
		frappe.throw(_("Enter a count row for every selected batch."))
	result = {}
	for row in rows:
		if not isinstance(row, dict) or any(
			not isinstance(row.get(field), str) or not row[field].strip()
			for field in ("item_code", "batch_no")
		):
			frappe.throw(_("Select a valid item and batch."))
		key = (row["item_code"], row["batch_no"])
		if key in result:
			frappe.throw(_("A batch can only be counted once for each item."))
		result[key] = row
	return result


def _sources(snapshot):
	rows = []
	for item in snapshot["items"]:
		if not item["batches"]:
			frappe.throw(_("Item {0} has no recorded batches at this date.").format(item["item_code"]))
		for batch in item["batches"]:
			rows.append({
				"item_code": item["item_code"], "item_name": item["item_name"],
				"stock_uom": item["stock_uom"], "batch_no": batch["batch_no"],
				"system_qty": batch["system_qty"],
			})
	return _index(rows)


def _count_rows(snapshot, inputs, previous, *, user, counted_on, precision):
	sources = _sources(snapshot)
	old = _index(previous["items"]) if previous is not None else {}
	if previous is not None and set(old) != set(sources):
		_scope_changed()
	supplied = _index(inputs) if inputs is not None else {}
	if inputs is None and previous is None:
		supplied = {key: {} for key in sources}
	if set(supplied) != set(sources):
		frappe.throw(_("Enter a count row for every selected batch without adding or removing batches."))
	rows = []
	differences = {}
	for key, source in sorted(sources.items()):
		entry = supplied[key]
		previous_row = old.get(key, {})
		counted, physical_qty = resolve_physical_count(
			entry.get("counted"), entry.get("physical_qty"), source["stock_uom"], precision,
		)
		if previous_row.get("counted") and not counted:
			frappe.throw(_("Start a recount to preserve the previous physical quantities."))
		system_qty = flt(source["system_qty"], precision)
		if Decimal(str(system_qty)) != Decimal(str(source["system_qty"])):
			frappe.throw(_("The batch stock quantity exceeds the supported precision."))
		variance_qty = flt(physical_qty - system_qty, precision) if counted else 0
		reason = entry.get("reason")
		if reason is None:
			reason = ""
		if not isinstance(reason, str):
			frappe.throw(_("Enter a valid reason for the stock difference."))
		same_count = counted and previous_row.get("counted") and previous_row.get("physical_qty") == physical_qty
		if same_count and (not previous_row.get("counted_by") or not previous_row.get("counted_on")):
			frappe.throw(_("Start a recount to establish complete physical count evidence."))
		rows.append({
			**source, "system_qty": system_qty, "counted": counted,
			"physical_qty": physical_qty, "variance_qty": variance_qty, "reason": reason,
			"counted_by": (previous_row["counted_by"] if same_count else user) if counted else None,
			"counted_on": (previous_row["counted_on"] if same_count else counted_on) if counted else None,
		})
		if counted:
			shortage, excess = differences.setdefault(source["stock_uom"], [Decimal(0), Decimal(0)])
			variance = Decimal(str(variance_qty))
			differences[source["stock_uom"]] = [shortage + max(-variance, 0), excess + max(variance, 0)]
	return {
		"items": rows,
		"batches_counted": sum(row["counted"] for row in rows),
		"batches_with_differences": sum(bool(row["variance_qty"]) for row in rows),
		"complete": all(row["counted"] for row in rows),
		"quantity_differences": [
			{"stock_uom": uom, "shortage_qty": float(shortage), "excess_qty": float(excess)}
			for uom, (shortage, excess) in sorted(differences.items())
		],
	}


def prepare_batch_draft_evidence(*, company, branch, warehouse, as_at_date, item_codes, rows=None, previous=None):
	"""Build a complete draft payload from native evidence and physical inputs.

	previous, when provided, must be the internally loaded exact saved evidence,
	never caller-supplied JSON. Initial capture uses a server-selected cutoff;
	updates reuse it and reject changes even if net item quantity is unchanged.
	No persisted count, approval, cost disclosure or stock action is enabled.
	"""
	args = {"company": company, "branch": branch, "warehouse": warehouse,
		"as_at_date": as_at_date, "item_codes": item_codes}
	if previous is not None:
		if any(str(args[field]) != str(previous.get(field)) for field in _SCOPE) or not previous.get("cutoff"):
			_scope_changed()
		args["frozen_cutoff"] = previous["cutoff"]

	snapshot = read_batch_count_baseline(**args)
	selected = sorted(item["item_code"] for item in snapshot["items"])
	if previous is not None and selected != previous.get("selected_items"):
		_scope_changed()
	guard = read_batch_ledger_guard(snapshot)
	if previous is not None:
		assert_unchanged(previous.get("ledger_fingerprint"), guard)
	args["frozen_cutoff"] = snapshot["cutoff"]
	confirmed = read_batch_count_baseline(**args)
	if snapshot != confirmed:
		frappe.throw(_("The stock balance changed while saving. Please retry the count."))
	assert_unchanged(guard["fingerprint"], read_batch_ledger_guard(confirmed))
	precision = min(9, frappe.get_precision("Stock Ledger Entry", "actual_qty"))
	evidence = _count_rows(snapshot, rows, previous, user=frappe.session.user,
		counted_on=now_datetime().isoformat(), precision=precision)
	return {
		**{field: snapshot[field] for field in _SCOPE + ("cutoff",)},
		"selected_items": selected,
		"ledger_fingerprint": guard["fingerprint"],
		"later_movements": guard["later_movements"],
		**evidence,
	}
