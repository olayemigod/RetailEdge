import frappe
from frappe import _
from frappe.model.document import Document


class RetailEdgeStockCountHandoff(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Stock Count reconciliation references cannot be changed."))

	def on_trash(self):
		frappe.throw(_("Stock Count reconciliation references cannot be deleted."))
