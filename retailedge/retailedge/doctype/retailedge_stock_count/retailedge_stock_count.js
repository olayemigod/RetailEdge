// Show the batch identity on the corresponding native Advanced form only.
frappe.ui.form.on("RetailEdge Stock Count", {
	refresh(frm) {
		frm.fields_dict.items.grid.toggle_display("batch_no", frm.doc.count_basis === "Batch");
	},
});
