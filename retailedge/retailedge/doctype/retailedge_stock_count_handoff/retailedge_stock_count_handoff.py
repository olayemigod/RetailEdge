import frappe
from frappe import _
from frappe.model.document import Document

from retailedge.stock_count_batch_reconciliation import validate_new_batch_handoff


class RetailEdgeStockCountHandoff(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Stock Count reconciliation references cannot be changed."))
		if self.get("batch_posted_cutoff") or self.get("batch_posted_fingerprint"):
			frappe.throw(_("Stock Count posting evidence is recorded only after native submission."))
		validate_new_batch_handoff(self)

	def on_trash(self):
		frappe.throw(_("Stock Count reconciliation references cannot be deleted."))
