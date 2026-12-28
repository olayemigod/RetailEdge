import frappe
from frappe import _
from frappe.model.document import Document

from retailedge.stock_count_batch_reconciliation import validate_new_batch_handoff


class RetailEdgeStockCountHandoff(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Stock Count reconciliation references cannot be changed."))
		validate_new_batch_handoff(self)

	def on_trash(self):
		frappe.throw(_("Stock Count reconciliation references cannot be deleted."))
