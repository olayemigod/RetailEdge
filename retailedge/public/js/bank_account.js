frappe.ui.form.on("Bank Account", {
	setup(frm) {
		if (!frm.fields_dict.retailedge_branch) return;
		frm.set_query("retailedge_branch", () => ({
			query: "retailedge.bank_account_policy.bank_account_branch_query",
			filters: { company: frm.doc.company || "" },
		}));
	},

	async company(frm) {
		if (!frm.fields_dict.retailedge_branch || !frm.doc.retailedge_branch || !frm.doc.company) return;
		const company = frm.doc.company;
		const branch = frm.doc.retailedge_branch;
		const result = await frappe.call({
			method: "retailedge.bank_account_policy.bank_account_branch_is_allowed",
			args: { company, branch },
		});
		if (frm.doc.company !== company || frm.doc.retailedge_branch !== branch) return;
		if (result.message === false || result.message === 0) {
			await frm.set_value("retailedge_branch", "");
			frappe.show_alert({
				message: __("Branch was cleared because it is not available for the selected Company. Review the bank account's branch scope before saving."),
				indicator: "orange",
			});
		}
	},
});
