"""Prepare exact physical presence evidence for expected native serials.

Only internal callers may supply previously saved trusted evidence. This
slice does not persist count records, authorize gains, or enable stock posting.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import now_datetime

from retailedge.stock_count_evidence import resolve_physical_count
from retailedge.stock_count_movement_guard import assert_unchanged
from retailedge.stock_count_serial_baseline import read_serial_count_baseline
from retailedge.stock_count_serial_guard import read_serial_ledger_guard

_SCOPE = ("company", "branch", "warehouse", "as_at_date")


def _scope_changed():
	frappe.throw(_("Start a recount before changing the selected serials or count scope."))


def _index(rows):
	if not isinstance(rows, list):
		frappe.throw(_("Enter a count row for every expected serial number."))
	result, serials = {}, set()
	for row in rows:
		if (
			not isinstance(row, dict)
			or any(not isinstance(row.get(field), str) or not row[field].strip()
				for field in ("item_code", "serial_no"))
			or not isinstance(row.get("batch_no", ""), str)
		):
			frappe.throw(_("Select a valid item, serial number and batch."))
		key = (row["item_code"], row["serial_no"], row.get("batch_no", ""))
		if row["serial_no"] in serials:
			frappe.throw(_("A serial number can be counted only once."))
		serials.add(row["serial_no"])
		result[key] = row
	return result


def _sources(snapshot):
	rows = []
	for item in snapshot["items"]:
		if not item["serials"]:
			frappe.throw(_("Item {0} has no expected serial numbers at this date.").format(item["item_code"]))
		for serial in item["serials"]:
			if serial["system_qty"] != 1:
				frappe.throw(_("Expected serial stock must have a quantity of one."))
			rows.append({"item_code": item["item_code"], "item_name": item["item_name"],
				"stock_uom": item["stock_uom"], "serial_no": serial["serial_no"],
				"batch_no": serial["batch_no"], "system_qty": 1})
	return _index(rows)


def _physical_rows(snapshot, inputs, previous):
	sources = _sources(snapshot)
	old = _index(previous["items"]) if previous is not None else {}
	if previous is not None and set(old) != set(sources):
		_scope_changed()
	supplied = _index(inputs) if inputs is not None else {}
	if inputs is None and previous is None:
		supplied = {key: {} for key in sources}
	if set(supplied) != set(sources):
		frappe.throw(_("Count every expected serial without adding, removing or changing its batch."))
	rows, differences = [], {}
	stamp, user = now_datetime().isoformat(), frappe.session.user
	for key, source in sorted(sources.items()):
		entry, prior = supplied[key], old.get(key, {})
		counted, physical_qty = resolve_physical_count(
			entry.get("counted"), entry.get("physical_qty"), source["stock_uom"], precision=0,
		)
		if physical_qty not in (0, 1):
			frappe.throw(_("A serial number must be recorded as present or missing."))
		if prior.get("counted") and not counted:
			frappe.throw(_("Start a recount to preserve the previous physical quantities."))
		reason = entry.get("reason")
		if reason is None:
			reason = ""
		if not isinstance(reason, str):
			frappe.throw(_("Enter a valid reason for the stock difference."))
		same = counted and prior.get("counted") and prior.get("physical_qty") == physical_qty
		if same and (not prior.get("counted_by") or not prior.get("counted_on")):
			frappe.throw(_("Start a recount to establish complete physical count evidence."))
		variance = int(physical_qty) - 1 if counted else 0
		rows.append({**source, "counted": counted, "physical_qty": int(physical_qty),
			"variance_qty": variance, "reason": reason,
			"counted_by": (prior["counted_by"] if same else user) if counted else None,
			"counted_on": (prior["counted_on"] if same else stamp) if counted else None})
		if counted:
			differences[source["stock_uom"]] = differences.get(source["stock_uom"], 0) - variance
	return {"items": rows, "serials_counted": sum(row["counted"] for row in rows),
		"serials_with_differences": sum(bool(row["variance_qty"]) for row in rows),
		"complete": all(row["counted"] for row in rows),
		"quantity_differences": [{"stock_uom": uom, "shortage_qty": qty, "excess_qty": 0}
			for uom, qty in sorted(differences.items())]}


def prepare_serial_draft_evidence(*, company, branch, warehouse, as_at_date, item_codes, rows=None, previous=None):
	args = {"company": company, "branch": branch, "warehouse": warehouse,
		"as_at_date": as_at_date, "item_codes": item_codes}
	if previous is not None:
		if any(str(args[field]) != str(previous.get(field)) for field in _SCOPE) or not previous.get("cutoff"):
			_scope_changed()
		args["frozen_cutoff"] = previous["cutoff"]
	snapshot = read_serial_count_baseline(**args)
	selected = sorted(item["item_code"] for item in snapshot["items"])
	if previous is not None and selected != previous.get("selected_items"):
		_scope_changed()
	guard = read_serial_ledger_guard(snapshot)
	if previous is not None:
		assert_unchanged(previous.get("ledger_fingerprint"), guard)
	args["frozen_cutoff"] = snapshot["cutoff"]
	confirmed = read_serial_count_baseline(**args)
	if confirmed != snapshot:
		frappe.throw(_("Stock changed while saving. Please retry the count."))
	assert_unchanged(guard["fingerprint"], read_serial_ledger_guard(confirmed))
	return {**{field: snapshot[field] for field in _SCOPE + ("cutoff",)},
		"selected_items": selected, "ledger_fingerprint": guard["fingerprint"],
		"later_movements": guard["later_movements"],
		**_physical_rows(snapshot, rows, previous)}
