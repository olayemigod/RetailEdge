import frappe
from frappe import _
from frappe.model.document import Document

from retailedge.stock_count_recount import validate_new_closure


class RetailEdgeStockCountRecount(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Recount evidence cannot be changed."))
		validate_new_closure(self)

	def on_trash(self):
		frappe.throw(_("Recount evidence cannot be deleted."))
