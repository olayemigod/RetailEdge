import frappe
from frappe import _
from frappe.model.document import Document


class RetailEdgeStockCountRecount(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Recount evidence cannot be changed."))

	def on_trash(self):
		frappe.throw(_("Recount evidence cannot be deleted."))
