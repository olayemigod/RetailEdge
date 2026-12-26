from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from retailedge.stock_count_evidence import apply_draft_evidence


class RetailEdgeStockCount(Document):
	def validate(self):
		previous = self.get_doc_before_save()
		same_context = previous and all(
			str(previous.get(field)) == str(self.get(field))
			for field in ("company", "branch", "warehouse", "as_at_date")
		)
		if previous and not same_context and any(row.counted for row in self.get("items") or []):
			frappe.throw(_("Clear physical counts before changing Company, Branch, Warehouse or As at Date."))
		apply_draft_evidence(self)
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
		frappe.throw(_("Stock Count approval is not available yet."))

	def on_trash(self):
		frappe.throw(_("Stock Count evidence cannot be deleted."))
