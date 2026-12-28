// Show the batch identity on the corresponding native Advanced form only.
frappe.ui.form.on("RetailEdge Stock Count", {
	refresh(frm) {
		const serial = frm.doc.count_basis === "Serial";
		const tracked = serial || frm.doc.count_basis === "Batch";
		frm.fields_dict.items.grid.toggle_display("batch_no", tracked);
		frm.fields_dict.items.grid.toggle_display("serial_no", serial);
		if (!tracked) return;
		// Native submit is unavailable for batch quantity drafts. The
		// controller remains authoritative even if a client alters this UI.
		frm.perm = frm.perm.map(permission => ({...permission, submit: 0, cancel: 0, amend: 0}));
		for (const fieldname of ["company", "branch", "warehouse", "as_at_date"]) {
			frm.set_df_property(fieldname, "read_only", 1);
		}
		frm.set_df_property("items", "cannot_add_rows", 1);
		frm.set_df_property("items", "cannot_delete_rows", 1);
		if (!frm.doc.__onload?.batch_count_editable) {
			frm.perm = frm.perm.map(permission => ({...permission, write: 0, create: 0, delete: 0, share: 0, print: 0, export: 0, email: 0}));
			frm.set_read_only();
			frm.disable_save();
			if (frm.doc.__onload?.batch_closure_status) {
				frm.set_intro(__("This count is closed. Its original evidence is retained."));
			}
		}
	},
});
