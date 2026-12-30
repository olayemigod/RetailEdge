<template>
	<EdgeModal
		:open="open"
		title="Bulk Post Cashier Expenses"
		subtitle="Review the exact expenses and accounting accounts before posting."
		size="xl"
		@close="requestClose"
	>
		<div class="bulk-posting">
			<p class="bulk-scope">{{ scope.company }} · {{ effectiveBranchLabel }} · {{ scope.from_date }} to {{ scope.to_date }}</p>
			<p>Preview includes submitted cashier expenses in this Company, Branch and date range, independent of other review filters. It does not approve anything or change the expense date.</p>
			<p v-if="loading">Preparing read-only posting preview…</p>
			<p v-if="error" role="alert" class="bulk-error">{{ error }}</p>
			<template v-if="preview">
				<div class="bulk-summary">
					<div><span>Eligible</span><strong>{{ preview.eligible_count }}</strong></div>
					<div><span>Blocked</span><strong>{{ preview.blocked_count }}</strong></div>
					<div><span>Already posted</span><strong>{{ preview.already_posted_count }}</strong></div>
					<div><span>Selected</span><strong>{{ selected.length }} · {{ formatCurrency(selectedAmount) }}</strong></div>
				</div>
				<div class="bulk-actions">
					<button type="button" class="edge-button" :disabled="busy || attempted" @click="selectEligible">Select all eligible</button>
					<button type="button" class="edge-button" :disabled="busy || attempted" @click="selected = []">Clear</button>
					<button type="button" class="edge-button" :disabled="busy || loading" @click="loadPreview">Refresh preview</button>
				</div>
				<div class="bulk-table-wrap">
					<table class="bulk-table">
						<thead><tr><th scope="col">Select</th><th scope="col">Expense / Date</th><th scope="col">Branch / Category</th><th scope="col">Amount</th><th scope="col">Accounting / Outcome</th></tr></thead>
						<tbody>
							<tr v-for="row in preview.rows" :key="row.name">
								<td><input v-if="row.state === 'Eligible'" v-model="selected" :value="row.name" :disabled="busy || attempted" type="checkbox" :aria-label="'Select ' + row.name"></td>
								<td><strong>{{ row.name }}</strong><br>{{ row.expense_date }}</td>
								<td>{{ row.branch || "—" }}<br>{{ row.expense_category || "—" }}</td>
								<td>{{ formatCurrency(row.amount) }}</td>
								<td>
									<strong>{{ outcomes[row.name]?.state || row.state }}</strong>
									<div v-if="outcomes[row.name]?.message">{{ outcomes[row.name].message }}</div>
									<div v-else-if="row.reason">{{ row.reason }}</div>
									<div v-else>{{ row.debit_account }} → {{ row.credit_account }}<br><small v-if="row.cost_center">{{ row.cost_center }}</small></div>
								</td>
							</tr>
						</tbody>
					</table>
					<p v-if="!preview.rows.length">No submitted cashier expenses match this scope.</p>
				</div>
				<p v-if="busy || attempted" role="status" aria-live="polite">
					Processed {{ completed }} of {{ batchCount }} · Posted {{ outcomeCount("Posted") }} · Already posted {{ outcomeCount("Already posted") }} · Needs review {{ outcomeCount("Needs review") }} · Unknown outcome {{ outcomeCount("Outcome unknown") }}.
					<span v-if="!busy && completed < batchCount"> Remaining expenses were not attempted. Refresh the preview to continue.</span>
				</p>
				<div class="bulk-actions">
					<button v-if="busy" type="button" class="edge-button" :disabled="stopRequested" @click="stopRequested = true">{{ stopRequested ? "Stopping after current expense…" : "Stop after current expense" }}</button>
					<button v-else type="button" class="edge-button" @click="requestClose">Close</button>
					<button type="button" class="edge-button edge-button--primary" :disabled="busy || loading || attempted || !selected.length" @click="confirmPosting">
						Post {{ selected.length }} selected to accounts
					</button>
				</div>
				<p>Each expense produces its own Journal Entry through the existing accounting posting service. Blocked expenses are not posted. Closing or losing connection never automatically retries an uncertain posting.</p>
			</template>
		</div>
	</EdgeModal>
</template>

<script>
const PREVIEW = "retailedge.cashier_expense_bulk_posting.preview_bulk_cashier_expense_posting";
const CONFIRM = "retailedge.cashier_expense_bulk_posting.confirm_bulk_cashier_expense_posting";
const POST_ITEM = "retailedge.cashier_expense_bulk_posting.post_bulk_cashier_expense_item";
function callMethod(method, args) {
	return new Promise((resolve, reject) => frappe.call({
		method, args, type: "POST", callback: (response) => resolve(response.message || {}), error: reject,
	}));
}
export default {
	name: "BulkCashierPostingDialog",
	components: { EdgeModal: window.EdgeSuiteUI?.components?.EdgeModal },
	props: { open: Boolean, scope: { type: Object, default: () => ({}) } },
	emits: ["close", "changed"],
	data() {
		return { preview: null, selected: [], outcomes: {}, loading: false, busy: false, attempted: false, stopRequested: false,
			error: "", batchCount: 0, completed: 0, previewSequence: 0 };
	},
	computed: {
		effectiveBranchLabel() {
			const branch = this.preview?.branch_scope;
			return Array.isArray(branch) ? (branch[1] || []).join(", ") : (branch || this.scope.branch || "All permitted branches");
		},
		selectedAmount() {
			const selected = new Set(this.selected);
			return (this.preview?.rows || []).reduce((sum, row) => sum + (selected.has(row.name) ? Number(row.amount || 0) : 0), 0);
		},
	},
	watch: {
		open(value) {
			if (value) this.loadPreview();
			else this.previewSequence++;
		},
	},
	methods: {
		formatCurrency(value) { return frappe.format(Number(value || 0), { fieldtype: "Currency", options: this.preview?.currency || "" }); },
		outcomeCount(state) { return Object.values(this.outcomes).filter((row) => row.state === state).length; },
		selectEligible() { this.selected = (this.preview?.rows || []).filter((row) => row.state === "Eligible").map((row) => row.name); },
		requestClose() { if (!this.busy) this.$emit("close"); },
		async loadPreview() {
			if (this.busy) return;
			const request = ++this.previewSequence;
			this.loading = true; this.error = ""; this.preview = null; this.selected = []; this.outcomes = {}; this.attempted = false;
			this.completed = 0; this.batchCount = 0;
			try {
				const result = await callMethod(PREVIEW, { company: this.scope.company, branch: this.scope.branch || "", from_date: this.scope.from_date, to_date: this.scope.to_date });
				if (request === this.previewSequence && this.open) this.preview = result;
			} catch (error) {
				if (request === this.previewSequence) this.error = window.retailedge?.userErrorMessage?.(error, "Unable to prepare posting preview.") || "Unable to prepare posting preview.";
			} finally { if (request === this.previewSequence) this.loading = false; }
		},
		confirmPosting() {
			if (this.busy || this.attempted || !this.selected.length || !this.preview?.preview_token) return;
			const names = [...this.selected];
			const token = this.preview.preview_token;
			frappe.confirm(
				__("Post {0} selected cashier expenses totalling {1}? One submitted Journal Entry will be created per eligible expense.", [names.length, this.formatCurrency(this.selectedAmount)]),
				() => this.runPosting(names, token),
			);
		},
		async runPosting(names, token) {
			if (this.busy || this.attempted || !this.open || this.preview?.preview_token !== token) return;
			this.busy = true; this.attempted = true; this.stopRequested = false; this.completed = 0; this.batchCount = names.length; this.error = "";
			try {
				const confirmed = await callMethod(CONFIRM, { preview_token: token, selected_names: names });
				if (!confirmed.execution_token || Number(confirmed.count) !== names.length) throw new Error("Posting selection was not confirmed.");
				for (const name of names) {
					if (this.stopRequested) break;
					try {
						const result = await callMethod(POST_ITEM, { execution_token: confirmed.execution_token, expense_name: name });
						if (result.posted !== true || result.expense_name !== name) {
							this.outcomes[name] = { state: "Outcome unknown", message: "Refresh before retrying; the result was not confirmed." };
							this.completed++;
							break;
						}
						this.outcomes[name] = { state: result.idempotent ? "Already posted" : "Posted", message: result.posting_reference || "" };
					} catch (error) {
						const status = Number(error?.status || error?.status_code || 0);
						const definiteDenial = [400, 403, 404, 417, 422].includes(status);
						this.outcomes[name] = {
							state: definiteDenial ? "Needs review" : "Outcome unknown",
							message: window.retailedge?.userErrorMessage?.(error, "Posting did not complete.") || "Posting did not complete.",
						};
						this.completed++;
						// A lost or ambiguous response could conceal a successful commit.
						// Do not retry, even if the API may be idempotent.
						if (!definiteDenial || status === 403) break;
						continue;
					}
					this.completed++;
				}
			} catch (error) {
				this.error = window.retailedge?.userErrorMessage?.(error, "Unable to confirm posting selection. Refresh the preview.") || "Unable to confirm posting selection. Refresh the preview.";
			} finally {
				this.busy = false;
				this.$emit("changed");
			}
		},
	},
};
</script>

<style scoped>
.bulk-posting { display: grid; gap: .8rem; }
.bulk-scope { font-weight: 600; }
.bulk-summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: .65rem; }
.bulk-summary > div { display: grid; gap: .25rem; padding: .75rem; border: 1px solid var(--border-color, #d5d9de); border-radius: .6rem; }
.bulk-summary strong { font-size: 1.1rem; }
.bulk-actions { display: flex; flex-wrap: wrap; gap: .5rem; }
.bulk-table-wrap { max-height: 45vh; overflow: auto; }
.bulk-table { width: 100%; border-collapse: collapse; }
.bulk-table th, .bulk-table td { border-bottom: 1px solid var(--border-color, #d5d9de); text-align: left; padding: .55rem; vertical-align: top; }
.bulk-table th { position: sticky; top: 0; background: var(--card-bg, #fff); z-index: 1; }
.bulk-error { color: var(--red-600, #b42318); }
</style>
