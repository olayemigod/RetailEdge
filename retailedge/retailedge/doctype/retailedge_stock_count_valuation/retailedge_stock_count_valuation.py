import frappe
from frappe import _
from frappe.model.document import Document


class RetailEdgeStockCountValuation(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Approved stock valuation evidence cannot be changed."))

	def on_trash(self):
		frappe.throw(_("Approved stock valuation evidence cannot be deleted."))
