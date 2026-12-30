from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from retailedge.stock_count_access import BATCH_BASIS, COUNT, ITEM_BASIS, SERIAL_BASIS, can_access, can_view_valuation, count_basis
from retailedge.stock_count_batch_capture import apply_batch_capture, batch_capture_enabled, require_batch_capture
from retailedge.stock_count_attachments import apply_evidence_digest
from retailedge.stock_count_serial_capture import apply_serial_capture, require_serial_capture
from retailedge.stock_count_serial_access import serial_capture_enabled
from retailedge.stock_count_baseline import read_count_baseline
from retailedge.stock_count_evidence import apply_draft_evidence
from retailedge.stock_count_movement_guard import assert_unchanged, read_ledger_guard
from retailedge.stock_count_review import approve_saved_count
from retailedge.stock_count_recount import assert_not_superseded, get_recount, validate_replacement_scope
from retailedge.stock_count_valuation import COUNT_VALUATION, calculate_valuation, persist_approved_valuation
from retailedge.stock_count_write_guard import require_safe_item_count_write


class RetailEdgeStockCount(Document):
	def onload(self):
		if count_basis(self) in (BATCH_BASIS, SERIAL_BASIS):
			closure = get_recount(self.name)
			self.set_onload("batch_count_editable", bool(
				frappe.session.user == "Administrator"
				and (serial_capture_enabled() if count_basis(self) == SERIAL_BASIS else batch_capture_enabled())
				and not closure and not cint(self.docstatus)
				and frappe.has_permission(COUNT, "write", doc=self, ignore_share_permissions=True)
			))
			self.set_onload("batch_closure_status",
				("Recounted" if closure.replacement_count else "Abandoned") if closure else "")

	def validate(self):
		if count_basis(self) == ITEM_BASIS:
			require_safe_item_count_write()
		previous = self.get_doc_before_save()
		if previous:
			assert_not_superseded(previous.get("name"), lock=True)
			validate_replacement_scope(self, previous)
		if not can_access(frappe.session.user):
			frappe.throw(_("You do not have access to this Stock Count."), frappe.PermissionError)
		if previous and not frappe.has_permission(COUNT, "write", doc=previous, ignore_share_permissions=True):
			frappe.throw(_("You do not have permission to edit this Stock Count."), frappe.PermissionError)
		if previous and not cint(previous.get("quantity_only")):
			frappe.throw(_("Record a new Stock Count to preserve the original evidence."))
		basis = count_basis(self)
		if basis not in (ITEM_BASIS, BATCH_BASIS, SERIAL_BASIS) or (previous and count_basis(previous) != basis):
			frappe.throw(_("The Stock Count basis cannot be changed."))
		self.count_basis = basis
		if basis == SERIAL_BASIS and cint(self.docstatus) == 1:
			from retailedge.stock_count_serial_access import review_context_matches

			if not review_context_matches(self, frappe.session.user, "submit"):
				frappe.throw(_("Approve serial counts through the Stock Count workspace."), frappe.PermissionError)
			apply_evidence_digest(self, previous)
			return
		if basis == BATCH_BASIS and cint(self.docstatus) == 1:
			from retailedge.stock_count_batch_access import batch_review_enabled, review_context_matches

			if not batch_review_enabled():
				frappe.throw(_("Batch Stock Count approval is not enabled."))
			if not review_context_matches(self, frappe.session.user, "submit"):
				frappe.throw(_("Approve batch counts through the Stock Count workspace."), frappe.PermissionError)
			# Do not re-run physical capture or change the counter attribution
			# during independent approval. before_submit checks the exact saved
			# rows, scope, evidence and frozen native valuation.
			apply_evidence_digest(self, previous)
			return
		if basis != SERIAL_BASIS and any(row.get("serial_no") for row in self.get("items") or []):
			frappe.throw(_("Serial numbers must be recorded in a Serial Count."))
		if basis == SERIAL_BASIS:
			require_serial_capture(self)
		elif basis == BATCH_BASIS:
			require_batch_capture(self)
		elif any(row.get("batch_no") for row in self.get("items") or []):
			frappe.throw(_("Ordinary Stock Count does not accept batch rows."))
		apply_evidence_digest(self, previous)
		self.quantity_only = 1
		self.approved_by = None
		self.approved_on = None
		if basis == SERIAL_BASIS:
			apply_serial_capture(self, previous)
			return
		if basis == BATCH_BASIS:
			apply_batch_capture(self, previous)
			return
		same_context = previous and all(
			str(previous.get(field)) == str(self.get(field))
			for field in ("company", "branch", "warehouse", "as_at_date")
		)
		if previous and not same_context and any(row.counted for row in self.get("items") or []):
			frappe.throw(_("Start a recount before changing the scope of saved physical quantities."))
		rows = self.get("items") or []
		counting = any(row.counted for row in rows)
		previous_counted = previous and any(row.counted for row in previous.get("items") or [])
		if previous_counted and not counting:
			frappe.throw(_("Start a recount to preserve the previous physical quantities."))
		codes = [row.item_code for row in rows]
		old_codes = {row.item_code for row in previous.get("items") or []} if previous else set()
		selected_codes = set(codes)
		same_items = previous and selected_codes == old_codes
		freeze = bool(previous and (counting or (same_context and same_items)))
		extending = bool(freeze and old_codes < selected_codes)
		if freeze:
			if not same_context or not old_codes.issubset(selected_codes):
				frappe.throw(_("Start a recount before removing selected items or changing the count scope."))
			if extending and any(cint(row.counted) for row in rows if row.item_code not in old_codes):
				frappe.throw(_("Save the added items before entering their physical quantities."))
			if not previous.get("baseline_cutoff"):
				frappe.throw(_("Start a recount to establish a new stock balance cutoff."))
		baseline_args = {
			"company": self.company,
			"branch": self.branch,
			"warehouse": self.warehouse,
			"as_at_date": self.as_at_date,
			"item_codes": codes,
			"include_costs": False,
		}
		if freeze:
			baseline_args["frozen_cutoff"] = previous.baseline_cutoff
		snapshot = read_count_baseline(**baseline_args)
		# Even an uncounted saved sheet must preserve the baseline shown to the counter.
		if rows:
			guard = read_ledger_guard(snapshot)
			if freeze:
				# An append must prove the original selected items still have the
				# exact saved ledger state before recording the expanded digest.
				# The authorized snapshot uses the original cutoff for both sets.
				old_guard = (
					read_ledger_guard({**snapshot, "items": [
						row for row in snapshot["items"] if row["item_code"] in old_codes
					]}) if extending else guard
				)
				assert_unchanged(previous.get("ledger_fingerprint"), old_guard)
			# Check native balance and ledger state again at the identical cutoff.
			# This is an evidence check, not a stock-posting concurrency lock.
			baseline_args["frozen_cutoff"] = snapshot["cutoff"]
			confirmed = read_count_baseline(**baseline_args)
			if snapshot != confirmed:
				frappe.throw(_("The stock balance changed while saving. Please retry the count."))
			assert_unchanged(guard["fingerprint"], read_ledger_guard(confirmed))
			self.ledger_fingerprint = guard["fingerprint"]
			self.later_movements = int(guard["later_movements"])
		else:
			self.ledger_fingerprint = None
			self.later_movements = 0
		apply_draft_evidence(self, snapshot=snapshot)
		old_rows = {row.item_code: row for row in previous.get("items") or []} if same_context else {}
		for row in self.get("items") or []:
			old = old_rows.get(row.item_code)
			if not row.counted:
				row.counted_by = None
				row.counted_on = None
			elif old and old.counted and old.physical_qty == row.physical_qty:
				row.counted_by = old.counted_by
				row.counted_on = old.counted_on
			else:
				row.counted_by = frappe.session.user
				row.counted_on = now_datetime()

	def before_submit(self):
		if count_basis(self) == SERIAL_BASIS:
			from retailedge.stock_count_serial_access import review_context_matches
			from retailedge.stock_count_serial_valuation import calculate_serial_valuation

			previous = self.get_doc_before_save()
			if not previous or not review_context_matches(self, frappe.session.user, "submit"):
				frappe.throw(_("Approve serial counts through the Stock Count workspace."), frappe.PermissionError)
			valuation = calculate_serial_valuation(previous)
			approve_saved_count(self, previous, valuation_available=valuation["cost_available"])
			self.flags.stock_count_approved_valuation = valuation
			return
		if count_basis(self) == BATCH_BASIS:
			from retailedge.stock_count_batch_access import review_context_matches
			from retailedge.stock_count_batch_valuation import calculate_batch_valuation

			previous = self.get_doc_before_save()
			if not previous or not review_context_matches(self, frappe.session.user, "submit"):
				frappe.throw(_("Approve batch counts through the Stock Count workspace."), frappe.PermissionError)
			valuation = calculate_batch_valuation(previous)
			approve_saved_count(self, previous, valuation_available=valuation["cost_available"])
			self.flags.stock_count_approved_valuation = valuation
			return
		if count_basis(self) != ITEM_BASIS:
			frappe.throw(_("Choose a valid Stock Count basis."))
		if not can_view_valuation(frappe.session.user):
			frappe.throw(_("You do not have permission to review stock valuation."), frappe.PermissionError)
		snapshot = read_count_baseline(
			company=self.company, branch=self.branch, warehouse=self.warehouse,
			as_at_date=self.as_at_date, item_codes=[row.item_code for row in self.get("items")],
			frozen_cutoff=self.baseline_cutoff, include_costs=True,
		)
		assert_unchanged(self.ledger_fingerprint, read_ledger_guard(snapshot))
		precision = frappe.new_doc(COUNT_VALUATION)
		precision.currency = self.currency
		valuation = calculate_valuation(self, snapshot, currency_precision=precision.precision("net_variance_value"))
		approve_saved_count(self, self.get_doc_before_save(), valuation_available=valuation["cost_available"])
		self.flags.stock_count_approved_valuation = valuation

	def on_submit(self):
		persist_approved_valuation(self, self.flags.stock_count_approved_valuation)

	def before_cancel(self):
		frappe.throw(_("Approved Stock Count evidence cannot be cancelled. Record a new count if needed."))

	def before_update_after_submit(self):
		frappe.throw(_("Approved Stock Count evidence cannot be changed."))

	def on_trash(self):
		frappe.throw(_("Stock Count evidence cannot be deleted."))
