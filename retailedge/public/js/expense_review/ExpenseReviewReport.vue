<template>
	<div v-if="!edgeUIValid" class="review-fallback">
		<strong>Expense Review could not start.</strong>
		<span>Required interface components are unavailable. Refresh the page or contact your administrator.</span>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		title="Expense Review"
		:tenantName="tenantName"
		:branchName="branchName || filters.branch"
		:userName="userName"
		:menuItems="menuItems"
		activeRoute="/app/expense-review"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<EdgeReportShell
			title="Expense Review"
			eyebrow="Review & Approvals"
			subtitle="Review cashier expenses for Daily Sales Audit inclusion and posting readiness without creating a second expense workflow."
			:columns="reportColumns"
			:rows="rows"
			:summary="summary"
			:sort="reportSort"
			:pagination="pagination"
			:loading="loading || metadataLoading"
			:error="error"
			:rowKey="rowKey"
			:formatter="formatCell"
			:pageSizes="[25, 50, 100]"
			emptyTitle="No expenses need review"
			emptyDescription="Adjust the filters or change the Review Status to inspect other expenses."
			loadingMessage="Loading expense review…"
			@retry="fetchData"
			@page-change="goToPage"
			@page-size-change="setPageSize"
			@sort-change="handleSortChange"
			@cell-click="handleCellClick"
		>
			<template #filters>
				<div class="review-filter-grid">
					<EdgeLinkField v-model="filters.company" label="Company" required placeholder="Search company" :searcher="companySearch" @select="onCompanySelected" />
					<EdgeLinkField v-model="filters.branch" label="Branch" placeholder="All permitted branches" :searcher="branchSearch" @select="onBranchSelected" @clear="clearBranch" />
					<EdgeLinkField v-model="filters.cashier" :selectedLabel="cashierLabel" label="Cashier" placeholder="All cashiers" :searcher="cashierSearch" @select="onCashierSelected" @clear="clearCashier" />
					<EdgeLinkField v-model="filters.expense_category" label="Expense Category" placeholder="All categories" :searcher="categorySearch" />
					<EdgeSmartDateRange v-model="smartDate" label="Date Range" :referenceDate="smartDateReference || null" dateOrder="DMY" @resolved="onSmartDateResolved" />
					<EdgeDropdown v-model="filters.daily_audit_inclusion_status" :options="['All', 'Pending Review', 'Included', 'Excluded', 'Needs Clarification']" label="Review Status" placeholder="All" />
					<div class="filter-action"><button class="edge-primary-button" type="button" :disabled="loading || !filters.company" @click="applyFilters">{{ loading ? "Loading…" : "Apply Filters" }}</button></div>
				</div>
				<details class="advanced-filters">
					<summary>More filters</summary>
					<div class="review-filter-grid advanced-grid">
						<EdgeDropdown v-model="filters.expense_status" :options="expenseStatuses" label="Expense Status" placeholder="All" />
						<EdgeDropdown v-model="filters.posting_ready" :options="[{ value: '1', label: 'Ready' }, { value: '0', label: 'Blocked' }]" label="Posting Ready" placeholder="All" />
					</div>
				</details>
			</template>
			<template #resultMeta>
				<span>{{ scan.rows || 0 }} matching expense{{ Number(scan.rows || 0) === 1 ? "" : "s" }}</span>
				<span>Bounded review dataset · {{ providerDatasetLimit.toLocaleString() }} row cap</span>
				<span v-if="canReview">Reviewer actions enabled</span>
				<span v-else>Read-only review access</span>
				<button v-if="canBulkPost" class="edge-button edge-button--primary" type="button" :disabled="loading || !appliedFilters.company || !appliedFilters.from_date || !appliedFilters.to_date" @click="openBulkPosting">Bulk Post to Accounts</button>
			</template>
		</EdgeReportShell>
	</EdgeAppShell>
	<CashierExpenseDetailDialog
		:open="cashierExpenseDetailOpen"
		:expenseName="cashierExpenseDetailName"
		:company="filters.company"
		:branch="filters.branch"
		:canUseNativeDesk="canUseNativeDesk"
		@close="closeCashierExpenseDetail"
		@changed="handleCashierExpenseChanged"
	/>
	<BulkCashierPostingDialog :open="bulkPostingOpen" :scope="bulkPostingScope" @close="bulkPostingOpen = false" @changed="fetchData(true)" />
</template>

<script>
import CashierExpenseDetailDialog from "../expense_register/CashierExpenseDetailDialog.vue";
import BulkCashierPostingDialog from "./BulkCashierPostingDialog.vue";
const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeReportShell", "EdgeLinkField", "EdgeDropdown", "EdgeSmartDateRange"];
const REPORT_PRODUCT = "RetailEdge";
const REPORT_KEY = "expense-review";
function runtimeComponents() { return window.EdgeSuiteUI?.components || {}; }
function callMethod(method, args = {}) { return new Promise((resolve, reject) => frappe.call({ method, args, callback: (response) => resolve(response.message || {}), error: reject })); }
function errorMessage(error, fallback) { return window.retailedge?.userErrorMessage?.(error, fallback) || fallback; }

export default {
	name: "ExpenseReviewReport",
	components: {
		...Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, runtimeComponents()[name]])),
		CashierExpenseDetailDialog,
		BulkCashierPostingDialog,
	},
	data() {
		return {
			edgeUIValid: true, missingComponents: [], metadataLoading: true, loading: false, error: "",
			rows: [], columns: [], summary: [], reportSort: null, appliedFilters: {}, requestSequence: 0,  pagination: {}, scan: {}, menuItems: [], tenantName: "", branchName: "", userName: "", cashierLabel: "", canReview: false, canUseNativeDesk: false, currentPage: 1,
			cashierExpenseDetailOpen: false, cashierExpenseDetailName: "",
			canBulkPost: false, bulkPostingOpen: false, bulkPostingScope: {},
			smartDate: {}, smartDateReference: "",
			filters: { company: "", branch: "", cashier: "", expense_category: "", expense_status: "", daily_audit_inclusion_status: "Pending Review", posting_ready: "", from_date: "", to_date: "", page_size: 50 },
			expenseStatuses: ["Draft", "Submitted", "Pending Ledger", "Rejected", "Posted", "Cancelled"],
		};
	},
	computed: {
		reportProvider() { return window.EdgeSuiteReports?.getProvider?.(REPORT_PRODUCT, REPORT_KEY) || window.EdgeSuiteUI?.reports?.getProvider?.(REPORT_PRODUCT, REPORT_KEY) || null; },
		providerDatasetLimit() { return Number(this.reportProvider?.max_dataset_rows || 5000); },
		reportColumns() { return (this.columns || []).map((column) => ({ ...column, fieldtype: column.fieldtype || "Data", clickable: column.fieldname === "review_action" ? this.canReview : ["name", "expense_category"].includes(column.fieldname) || (this.canUseNativeDesk && column.fieldname === "cashier") })); },
	},
	created() { const components = runtimeComponents(); this.missingComponents = REQUIRED_COMPONENTS.filter((name) => !components[name]); this.edgeUIValid = this.missingComponents.length === 0; },
	mounted() { this.fetchMetadata(); },
	methods: {
		async fetchMetadata() {
			this.metadataLoading = true; this.error = "";
			try {
				const navigationPromise = typeof window.retailedgeGetBusinessHubContext === "function" ? window.retailedgeGetBusinessHubContext() : callMethod("retailedge.master_experience.get_retailedge_business_hub_context");
				const [context, navigation] = await Promise.all([callMethod("retailedge.expense_review.get_expense_review_context"), navigationPromise]);
				this.filters = { ...this.filters, ...(context.default_filters || {}) };
				const hubHandoff = window.retailedgeConsumeBusinessHubRouteOptions?.("expense-review") || {};
				this.filters = { ...this.filters, ...hubHandoff };
				this.smartDateReference = hubHandoff.to_date || context.default_filters?.to_date || this.filters.to_date || "";
				this.syncSmartDateFromFilters();
				this.tenantName = hubHandoff.company || context.tenant_name || this.filters.company || "";
				this.branchName = hubHandoff.branch || context.branch_name || this.filters.branch || "";
				this.userName = context.user_name || "";
				this.canReview = Boolean(context.can_review);
				this.canBulkPost = Boolean(context.can_bulk_post);
				this.canUseNativeDesk = Boolean(navigation.access?.can_use_native_desk);
				this.menuItems = this.mapNavigationGroups(navigation.navigation_groups || []);
				if (this.filters.company) await this.fetchData();
			} catch (error) { this.error = errorMessage(error, "Failed to load Expense Review controls."); }
			finally { this.metadataLoading = false; }
		},
		mapNavigationGroups(groups) { return (groups || []).map((group) => ({ ...group, items: (group.items || []).map((item) => ({ ...item, route: this.routeForItem(item) })) })); },
		routeForItem(item) { if (item.target_type === "Page") return `/app/${item.target}`; if (item.target_type === "Report") return `/app/query-report/${encodeURIComponent(item.target)}`; if (item.target_type === "DocType") return `/app/${String(item.target || "").toLowerCase().replace(/\s+/g, "-")}`; return item.target || ""; },
		handleNavigation(route) { const item = this.menuItems.flatMap((group) => group.items || []).find((candidate) => candidate.route === route); if (!item) return; if ((item.target_type === "Report" || item.target_type === "DocType") && !this.canUseNativeDesk) return; if (item.target_type === "Page") frappe.set_route(item.target); else if (item.target_type === "Report") frappe.set_route("query-report", item.target); else if (item.target_type === "DocType") frappe.set_route("List", item.target); else if (item.target_type === "URL" && item.target) window.location.assign(item.target); },
		hasPageTarget(target) { return Boolean(target && this.menuItems.flatMap((group) => group.items || []).some((item) => item.target_type === "Page" && item.target === target)); },
		async searchOptions(kind, txt) { const result = await callMethod("retailedge.expense_review.search_expense_review_options", { kind, txt, company: this.filters.company, branch: this.filters.branch, from_date: this.filters.from_date, to_date: this.filters.to_date }); return Array.isArray(result) ? result : []; },
		companySearch(txt) { return this.searchOptions("company", txt); }, branchSearch(txt) { return this.searchOptions("branch", txt); }, cashierSearch(txt) { return this.searchOptions("cashier", txt); }, categorySearch(txt) { return this.searchOptions("expense_category", txt); },
		syncSmartDateFromFilters() {
			if (!this.filters.from_date || !this.filters.to_date) { this.smartDate = {}; return; }
			this.smartDate = { expression: "custom", from_date: this.filters.from_date, to_date: this.filters.to_date, label: this.filters.from_date === this.filters.to_date ? this.filters.from_date : `${this.filters.from_date} – ${this.filters.to_date}` };
		},
		onSmartDateResolved(value) {
			if (!value?.from_date || !value?.to_date) return;
			this.smartDate = { ...value };
			this.filters.from_date = value.from_date;
			this.filters.to_date = value.to_date;
			this.clearCashier();
			this.currentPage = 1;
		},
		onCompanySelected(option) { this.filters.company = option.value; this.filters.branch = ""; this.clearCashier(); this.branchName = ""; this.currentPage = 1; },
		onBranchSelected(option) { this.filters.branch = option.value; this.clearCashier(); this.branchName = option.label || option.value; this.currentPage = 1; },
		clearBranch() { this.filters.branch = ""; this.clearCashier(); this.branchName = ""; this.currentPage = 1; },
		onCashierSelected(option) { this.filters.cashier = option.value; this.cashierLabel = option.label || option.value; this.currentPage = 1; }, clearCashier() { this.filters.cashier = ""; this.cashierLabel = ""; this.currentPage = 1; },
		providerFilters() { const { page_size: _pageSize, ...filters } = this.filters; return filters; },
		applyFilters() { this.currentPage = 1; return this.fetchData(); },
		async fetchData(useApplied = false) {
			const filters = useApplied === true ? { ...this.appliedFilters } : this.providerFilters();
			if (!filters.company) return; if (!this.reportProvider?.load) { this.error = "The Expense Review reporting service is unavailable."; return; }
			const request = ++this.requestSequence;
			this.loading = true; this.error = "";
			try {
				const pageSize = Number(this.filters.page_size || 50); const start = Math.max(0, (this.currentPage - 1) * pageSize); const result = await this.reportProvider.load({ filters, start, page_length: pageSize, sort: this.reportSort });
				if (request !== this.requestSequence) return;
				this.appliedFilters = filters;
				this.rows = result.rows || []; this.columns = result.columns || []; this.summary = result.summary || []; this.reportSort = result.sort || null; this.scan = result.metadata?.scan || {}; this.canReview = Boolean(result.metadata?.can_review ?? this.canReview); const totalRows = Number(result.total || this.rows.length); const totalPages = Math.max(1, Math.ceil(totalRows / pageSize)); this.pagination = { page: this.currentPage, page_size: pageSize, total_rows: totalRows, total_pages: totalPages, has_previous: this.currentPage > 1, has_next: this.currentPage < totalPages };
			} catch (error) {
				if (request !== this.requestSequence) return;
				this.appliedFilters = {}; this.rows = []; this.columns = []; this.summary = []; this.error = errorMessage(error, "Expense Review failed to load."); }
			finally { if (request === this.requestSequence) this.loading = false; }
		},
		handleSortChange(sort) { this.reportSort = sort || null; this.currentPage = 1; return this.fetchData(true); },
		goToPage(page) { const next = Math.max(1, Number(page || 1)); if (next === Number(this.pagination?.page || this.currentPage)) return; this.currentPage = next; this.fetchData(true); }, setPageSize(pageSize) { this.filters.page_size = Number(pageSize || 50); this.currentPage = 1; this.fetchData(true); }, rowKey(row, index) { return row.name || `expense-review:${index}`; },
		handleCellClick(payload) { const column = payload?.column; const row = payload?.row; if (!column || !row) return; if (column.fieldname === "review_action") { this.openReviewDialog(row); return; } const value = row[column.fieldname]; if (!value) return; if (column.fieldname === "name") { this.openCashierExpenseDetail(value); return; } if (column.fieldname === "expense_category" && this.hasPageTarget("retailedge-setup")) { frappe.route_options = { setup_resource: "expense-categories", expense_category: value }; frappe.set_route("retailedge-setup"); return; } if (column.fieldname === "cashier" && this.canUseNativeDesk) frappe.set_route("Form", "User", value); },
		openCashierExpenseDetail(expenseName) { const name = String(expenseName || "").trim(); if (!name) return; this.cashierExpenseDetailName = name; this.cashierExpenseDetailOpen = true; },
		closeCashierExpenseDetail() { this.cashierExpenseDetailOpen = false; this.cashierExpenseDetailName = ""; },
		async handleCashierExpenseChanged() { await this.fetchData(); },
		openBulkPosting() {
			if (!this.canBulkPost || this.loading || !this.appliedFilters.company) return;
			this.bulkPostingScope = { ...this.appliedFilters };
			this.bulkPostingOpen = true;
		},
		openReviewDialog(row) {
			if (!this.canReview) { frappe.msgprint({ title: __("Read-only access"), message: __("You do not have reviewer permission for cashier expense actions."), indicator: "orange" }); return; }
			frappe.prompt([
				{ fieldname: "action", label: __("Review Action"), fieldtype: "Select", options: "Include in Daily Audit\nExclude from Daily Audit\nNeeds Clarification", reqd: 1 },
				{ fieldname: "note", label: __("Note / Reason"), fieldtype: "Small Text", description: __("A reason is required when excluding an expense.") },
			], async (values) => {
				const actionMap = { "Include in Daily Audit": "include", "Exclude from Daily Audit": "exclude", "Needs Clarification": "clarify" }; const action = actionMap[values.action]; if (action === "exclude" && !String(values.note || "").trim()) { frappe.msgprint(__("A reason is required to exclude an expense.")); return; }
				try { await callMethod("retailedge.expense_review.apply_expense_review_action", { expense_name: row.name, action, note: values.note || "" }); frappe.show_alert({ message: __("Expense review updated."), indicator: "green" }); await this.fetchData(); } catch (error) { frappe.msgprint({ title: __("Expense Review Failed"), message: errorMessage(error, "The expense review action failed."), indicator: "red" }); }
			}, __("Review Expense"), __("Apply"));
		},
		formatCell(value, column) { if (value === null || value === undefined || value === "") return "—"; if (column.fieldtype === "Currency") { try { return window.retailedge.formatPlainValue(Number(value), { fieldtype: "Currency" }); } catch (_error) { return Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); } } if (column.fieldtype === "Check") return Number(value) ? __("Yes") : __("No"); if (column.fieldtype === "Date") { try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } } return String(value); },
	},
};
</script>

<style scoped>
.review-fallback { margin:20px; padding:24px; border:1px solid var(--edge-border,#d9d9d9); border-radius:var(--edge-radius-lg,10px); background:var(--edge-surface,#fff); display:flex; flex-direction:column; gap:8px; }
.review-filter-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:var(--edge-space-md,16px); align-items:end; width:100%; }
.advanced-filters { margin-top:var(--edge-space-md,16px); }
.advanced-filters summary { cursor:pointer; font-weight:600; color:var(--edge-text,#101828); }
.advanced-grid { margin-top:var(--edge-space-sm,10px); }
.edge-field { display:flex; flex-direction:column; gap:6px; min-width:0; }
.edge-field-label { font-size:.78rem; font-weight:600; color:var(--edge-text-muted,#667085); }
.edge-input,.edge-primary-button { min-height:38px; border:1px solid var(--edge-border,#d9d9d9); border-radius:var(--edge-radius-md,8px); background:var(--edge-surface,#fff); color:var(--edge-text,#101828); padding:0 10px; }
.edge-primary-button { background:var(--edge-primary,#0f766e); color:#fff; border-color:var(--edge-primary,#0f766e); font-weight:600; cursor:pointer; }
.edge-primary-button:disabled { opacity:.55; cursor:not-allowed; }
@media (max-width:1180px) { .review-filter-grid { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media (max-width:860px) { .review-filter-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width:560px) { .review-filter-grid { grid-template-columns:1fr; } }
</style>