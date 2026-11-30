<template>
	<EdgeModal
		:open="open"
		:title="formContext.title || 'Deposit Cash'"
		:subtitle="formContext.subtitle || 'Deposit accountable shift cash to an approved company bank account.'"
		size="lg"
		@close="requestClose"
	>
		<div v-if="loading" class="cash-deposit-state">
			<EdgeLoadingState message="Preparing cashier cash..." :skeleton="true" />
		</div>
		<div v-else-if="loadError" class="cash-deposit-state">
			<EdgeErrorState title="Deposit Cash unavailable" :message="loadError" @retry="loadContext" />
		</div>
		<form v-else class="cash-deposit-form" @submit.prevent="saveDraft">
			<div class="cash-deposit-context">
				<div><span>Company</span><strong>{{ values.company || 'Not set' }}</strong></div>
				<div v-if="values.branch"><span>Branch</span><strong>{{ values.branch }}</strong></div>
				<div><span>Cashier</span><strong>{{ values.cashier || 'Not set' }}</strong></div>
				<div><span>Opening Shift</span><strong>{{ values.pos_opening_shift || 'Not set' }}</strong></div>
			</div>

			<div class="cash-deposit-summary" aria-label="Cash custody summary">
				<div><span>Opening Cash</span><strong>{{ money(custody.opening_cash) }}</strong></div>
				<div><span>Cash Receipts</span><strong>{{ money(custody.cash_sales) }}</strong></div>
				<div><span>Expenses under cash policy</span><strong>{{ money(custody.cashier_expenses) }}</strong></div>
				<div><span>Deposited Already</span><strong>{{ money(custody.submitted_deposits) }}</strong></div>
				<div class="cash-deposit-summary-total"><span>Available under expense policy</span><strong>{{ money(custody.available_cash) }}</strong></div>
			</div>

			<div v-if="saveError" class="cash-deposit-error" role="alert">{{ saveError }}</div>
			<p v-if="!editable" class="cash-deposit-hint">This deposit cannot be saved in your current context. Ask an authorized reviewer.</p>

			<fieldset class="cash-deposit-grid" :disabled="!editable || saving">
				<EdgeInput v-model="values.posting_date" label="Posting Date" type="date" :disabled="ownShift || !editable" required />
				<EdgeLinkField
					:modelValue="values.to_bank_account"
					label="Deposit To Bank Account"
					placeholder="Search bank, account or branch"
					description="Shared bank accounts and accounts for your current branch are shown."
					:required="true"
					:disabled="!editable || saving"
					:selectedLabel="values.to_bank_account"
					:searcher="searchBankAccount"
					:context="searchContext"
					@update:modelValue="setBankAccount"
				/>
				<EdgeInput v-model="values.amount" label="Amount" type="number" min="0.01" :max="Number(custody.available_cash || 0)" step="0.01" :disabled="!editable || saving" required />
				<EdgeInput v-model="values.reference_no" label="Deposit / Teller Reference" :disabled="!editable || saving" required />
				<EdgeInput v-model="values.reference_date" label="Reference Date" type="date" :disabled="!editable || saving" required />
			</fieldset>

			<p class="cash-deposit-hint">
				The source cash account is fixed to your shift. Only submitted deposits reduce available cash. {{ canSubmitDirectly ? "You may save a draft or submit this deposit." : "Drafts await authorized review." }}
			</p>
			<EdgeTextarea v-model="values.remarks" label="Remarks" :disabled="!editable || saving" rows="3" placeholder="Optional deposit note" />
		</form>

		<template #footer>
			<div class="cash-deposit-footer">
				<template v-if="nativeFallbackEnabled"><button v-if="!ownShift" type="button" class="edge-button" :disabled="saving" @click="openFullForm">Advanced</button></template>
				<div class="cash-deposit-footer-actions">
					<button type="button" class="edge-button" :disabled="saving" @click="requestClose">Cancel</button>
					<button type="button" class="edge-button" :class="canSubmitDirectly ? 'edge-button--secondary' : 'edge-button--primary'" :disabled="saving || loading || !!loadError || !editable" @click="saveDraft()">
						{{ saving ? 'Saving...' : formContext.submit_label || 'Save Draft' }}
					</button>
					<button v-if="canSubmitDirectly" type="button" class="edge-button edge-button--primary" :disabled="saving || loading || !!loadError || !editable" @click="confirmSubmit">
						Submit Deposit
					</button>
				</div>
			</div>
		</template>
	</EdgeModal>
</template>

<script>
import { confirmAboveEdgeModal } from "./guidedEntryUtils";
const CONTEXT_METHOD = "retailedge.cash_custody.get_cash_deposit_context";
const SEARCH_METHOD = "retailedge.cash_custody.search_cash_deposit_options";
const CREATE_METHOD = "retailedge.cash_custody.create_cash_deposit_draft";
const OWN_CONTEXT_METHOD = "retailedge.cashier_deposit_draft.get_own_cash_deposit_context";
const OWN_SEARCH_METHOD = "retailedge.cashier_deposit_scope.search_own_cash_deposit_banks";
const OWN_CREATE_METHOD = "retailedge.cashier_deposit_draft.create_own_cash_deposit_draft";
const OWN_RESUME_METHOD = "retailedge.cashier_deposit_draft.get_own_cash_deposit_draft";
const OWN_UPDATE_METHOD = "retailedge.cashier_deposit_draft.update_own_cash_deposit_draft";
const OWN_SUBMIT_METHOD = "retailedge.cashier_deposit_draft.submit_own_cash_deposit";
const runtimeComponents =
	typeof window !== "undefined" && window.EdgeSuiteUI
		? window.EdgeSuiteUI.components || window.EdgeSuiteUI
		: {};

function emptyValues() {
	return {
		company: "",
		branch: "",
		cashier: "",
		pos_opening_shift: "",
		posting_date: "",
		from_account: "",
		to_bank_account: "",
		amount: "",
		reference_no: "",
		reference_date: "",
		remarks: "",
	};
}

function callMethod(method, args = {}, type = "POST") {
	return new Promise((resolve, reject) =>
		frappe.call({
			method,
			args,
			type,
			callback: (response) => resolve(response.message || {}),
			error: reject,
		})
	);
}

function errorMessage(error, fallback) {
	return window.retailedge?.userErrorMessage?.(error, fallback) || fallback;
}

function optionValue(option) {
	return typeof option === "string" ? option : option?.value || "";
}

export default {
	name: "SimpleCashDepositDialog",
	components: {
		EdgeModal: runtimeComponents.EdgeModal,
		EdgeLinkField: runtimeComponents.EdgeLinkField,
		EdgeInput: runtimeComponents.EdgeInput,
		EdgeTextarea: runtimeComponents.EdgeTextarea,
		EdgeLoadingState: runtimeComponents.EdgeLoadingState,
		EdgeErrorState: runtimeComponents.EdgeErrorState,
	},
	props: {
		open: { type: Boolean, default: false },
		nativeFallbackEnabled: { type: Boolean, default: false },
		ownShift: { type: Boolean, default: false },
		expectedShift: { type: String, default: "" },
		draftName: { type: String, default: "" },
	},
	emits: ["close", "saved", "open-native"],
	data() {
		return {
			loading: false,
			saving: false,
			loadError: "",
			saveError: "",
			formContext: {},
			custody: {},
			values: emptyValues(),
			initialValuesSnapshot: "",
			editable: false,
			modified: "",
			contextVersion: 0,
		};
	},
	computed: {
		canSubmitDirectly() {
			return this.ownShift && this.editable && this.formContext.can_submit === true;
		},
		searchContext() {
			return { ...this.values };
		},
		hasUnsavedChanges() {
			return Boolean(this.initialValuesSnapshot && JSON.stringify(this.values) !== this.initialValuesSnapshot);
		},
	},
	watch: {
		open(value) {
			if (value) this.loadContext();
			else this.reset();
		},
	},
	mounted() {
		if (this.open) this.loadContext();
	},
	methods: {
		reset() {
			this.contextVersion++;
			this.editable = false;
			this.modified = "";
			this.loading = false;
			this.saving = false;
			this.loadError = "";
			this.saveError = "";
			this.formContext = {};
			this.custody = {};
			this.values = emptyValues();
			this.initialValuesSnapshot = "";
		},
		async loadContext() {
			const version = ++this.contextVersion;
			this.editable = false;
			this.loading = true;
			this.loadError = "";
			this.saveError = "";
			try {
				const result = await callMethod(this.ownShift ? OWN_CONTEXT_METHOD : CONTEXT_METHOD, {}, this.ownShift ? "GET" : "POST");
				if (version !== this.contextVersion || !this.open) return;
				const defaults = result?.defaults || {};
				if (this.ownShift && defaults.pos_opening_shift !== this.expectedShift) throw new Error("Your POS shift changed. Reopen Deposit Cash.");
				let draft = null;
				if (this.ownShift && this.draftName) {
					draft = await callMethod(OWN_RESUME_METHOD, { name: this.draftName }, "GET");
					if (version !== this.contextVersion || !this.open) return;
					if (draft.name !== this.draftName || draft.scope?.pos_opening_shift !== this.expectedShift) throw new Error("The selected deposit no longer matches your shift.");
				}
				this.formContext = { ...result, ...(draft ? { title: "Edit Cash Deposit", can_submit: result.can_submit === true && draft.can_submit === true } : {}) };
				this.custody = result?.custody || {};
				this.values = { ...emptyValues(), ...defaults, ...(draft?.values || {}) };
				this.modified = draft?.modified || "";
				this.editable = result?.editable !== false && (!draft || (draft.editable === true && Boolean(this.modified)));
				this.initialValuesSnapshot = JSON.stringify(this.values);
			} catch (error) {
				if (version === this.contextVersion) this.loadError = errorMessage(error, "Unable to prepare Deposit Cash.");
			} finally {
				if (version === this.contextVersion) this.loading = false;
			}
		},
		async searchBankAccount(txt) {
			const version = this.contextVersion;
			if (!this.editable) return [];
			const result = this.ownShift ? await callMethod(OWN_SEARCH_METHOD, { txt: txt || "", limit: 20 }, "GET") : await callMethod(SEARCH_METHOD, {
				fieldname: "to_bank_account",
				txt: txt || "",
				values: { ...this.values },
				limit: 20,
			});
			return version === this.contextVersion && this.open && Array.isArray(result) ? result : [];
		},
		setBankAccount(option) {
			this.values.to_bank_account = optionValue(option);
		},
		money(value) {
			const amount = Number(value || 0);
			return new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(amount);
		},
		requestClose() {
			if (this.saving) return;
			if (!this.hasUnsavedChanges) {
				this.$emit("close");
				return;
			}
			confirmAboveEdgeModal("Discard the unsaved Deposit Cash changes?", () => this.$emit("close"));
		},
		openFullForm() {
			if (this.saving || this.ownShift || !this.nativeFallbackEnabled) return;
			const openNative = () => this.$emit("open-native", this.formContext.full_form_doctype || "Payment Entry");
			if (!this.hasUnsavedChanges) {
				openNative();
				return;
			}
			confirmAboveEdgeModal("Discard the unsaved Deposit Cash changes and open the full ERPNext form?", openNative);
		},
		confirmSubmit() {
			if (!this.canSubmitDirectly || this.saving || this.loading || this.loadError) return;
			confirmAboveEdgeModal("Submit this cash deposit? This records the transfer in your accounts and reduces the expected till cash.", () => this.saveDraft(true));
		},
		async saveDraft(submitDirect = false) {
			if (this.saving || this.loading || this.loadError || !this.editable) return;
			if (submitDirect === true && !this.canSubmitDirectly) return;
			const amount = Number(this.values.amount || 0);
			if (!this.values.to_bank_account || !Number.isFinite(amount) || amount <= 0 || !String(this.values.reference_no || "").trim()) {
				this.saveError = "Bank Account, a positive Amount and Deposit Reference are required.";
				return;
			}
			if (amount > Number(this.custody.available_cash || 0)) {
				this.saveError = "Amount cannot exceed the available cash for this shift.";
				return;
			}
			this.saving = true;
			this.saveError = "";
			try {
				let result;
				if (this.ownShift) {
					const { to_bank_account, amount, reference_no, reference_date, posting_date, remarks } = this.values;
					const args = { expected_shift: this.expectedShift, values: { to_bank_account, amount, reference_no, reference_date, posting_date, remarks } };
					if (this.draftName) Object.assign(args, { name: this.draftName, expected_modified: this.modified });
					result = await callMethod(submitDirect === true ? OWN_SUBMIT_METHOD : this.draftName ? OWN_UPDATE_METHOD : OWN_CREATE_METHOD, args);
				} else {
					result = await callMethod(CREATE_METHOD, { values: { ...this.values } });
				}
				this.initialValuesSnapshot = JSON.stringify(this.values);
				this.$emit("saved", result);
			} catch (error) {
				this.saveError = errorMessage(error, "Cash deposit could not be saved.");
			} finally {
				this.saving = false;
			}
		},
	},
};
</script>

<style scoped>
.cash-deposit-state { min-height: 180px; display: grid; place-items: center; }
.cash-deposit-form { display: grid; gap: 18px; }
.cash-deposit-context,
.cash-deposit-summary { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; padding: 14px; border: 1px solid var(--edge-border, #dfe3e8); border-radius: 10px; }
.cash-deposit-summary { grid-template-columns: repeat(5, minmax(0, 1fr)); }
.cash-deposit-context div,
.cash-deposit-summary div,
.cash-deposit-field { display: grid; gap: 5px; }
.cash-deposit-context span,
.cash-deposit-summary span,
.cash-deposit-field span { font-size: .78rem; color: var(--edge-text-muted, #667085); }
.cash-deposit-summary-total strong { font-size: 1.08rem; }
.cash-deposit-grid { border: 0; padding: 0; margin: 0; min-width: 0; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.cash-deposit-field--wide { grid-column: 1 / -1; }
.cash-deposit-error { padding: 10px 12px; border-radius: 8px; background: var(--fg-color); color: var(--red-600, var(--text-color)); border: 1px solid var(--border-color); }
.cash-deposit-hint { margin: 0; color: var(--edge-text-muted, #667085); font-size: .83rem; }
.cash-deposit-footer,
.cash-deposit-footer-actions { display: flex; align-items: center; gap: 10px; }
.cash-deposit-footer { justify-content: space-between; width: 100%; }
@media (max-width: 900px) { .cash-deposit-summary { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 720px) { .cash-deposit-context, .cash-deposit-grid, .cash-deposit-summary { grid-template-columns: 1fr; } .cash-deposit-footer { align-items: stretch; flex-direction: column; } .cash-deposit-footer-actions { justify-content: flex-end; } }
</style>
