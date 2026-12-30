<template>
	<div v-if="!edgeUIValid" class="purchase-report-fallback">
		<strong>Purchase reporting could not start.</strong>
		<span>Required interface components are unavailable. Refresh the page or contact your administrator.</span>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		:title="config.title"
		:tenantName="tenantName"
		:branchName="branchName || filters.branch"
		:userName="userName"
		:menuItems="menuItems"
		:activeRoute="activeRoute"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<EdgeReportShell
			:title="config.title"
			eyebrow="Purchasing & Payables"
			:subtitle="config.subtitle"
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
			emptyTitle="No matching purchases"
			emptyDescription="Adjust the scope or filters and try again."
			loadingMessage="Loading purchase report…"
			@retry="fetchData"
			@page-change="goToPage"
			@page-size-change="setPageSize"
			@sort-change="handleSortChange"
			@cell-click="openReportCell"
		>
			<template #filters>
				<div class="purchase-filter-grid">
					<EdgeLinkField v-model="filters.company" label="Company" required placeholder="Search company" :searcher="companySearch" @select="onCompanySelected" />
					<EdgeSmartDateRange v-if="reportType !== 'supplier_payables'" v-model="smartDate" label="Date Range" :referenceDate="smartDateReference || null" dateOrder="DMY" @resolved="onSmartDateResolved" />
					<div v-else class="edge-field">
						<span class="edge-field-label">Balance Basis</span>
						<div class="edge-input edge-input--readonly">Current outstanding · {{ formatDate(filters.as_of_date, "Today") }}</div>
					</div>
					<EdgeLinkField v-model="filters.branch" label="Branch" placeholder="All permitted branches" :searcher="branchSearch" @select="onBranchSelected" @clear="clearBranch" />
					<EdgeLinkField v-model="filters.supplier" :selectedLabel="supplierLabel" label="Supplier" placeholder="All suppliers" :searcher="supplierSearch" @select="onSupplierSelected" @clear="clearSupplier" />
					<div v-if="config.supplierPerformance" class="edge-field">
						<span class="edge-field-label">Payables Basis</span>
						<div class="edge-input edge-input--readonly">Current outstanding · {{ formatDate(payablesAgeingDate, "Today") }}</div>
					</div>
					<EdgeDropdown v-if="reportType === 'supplier_payables'" v-model="filters.ageing_bucket" :options="ageingBuckets" label="Age" />
					<EdgeDropdown v-if="reportType === 'supplier_payables'" v-model="filters.overdue_only" :options="[{ value: 0, label: 'All open bills' }, { value: 1, label: 'Overdue only' }]" label="Due Status" />
					<EdgeDropdown v-if="config.analysis" v-model="analysisPreset" :options="analysisPresets" label="Analysis View" @change="onAnalysisPresetChange" />
					<EdgeDropdown v-if="config.analysis" v-model="filters.group_by" :options="groupByOptions" label="Group By" @change="onAnalysisGroupChange" />
					<div class="filter-action"><button class="edge-primary-button" type="button" :disabled="loading || !requiredReady" @click="applyFilters">{{ loading ? "Loading…" : "Apply Filters" }}</button></div>
				</div>
				<details class="advanced-filters">
					<summary>More filters</summary>
					<div class="purchase-filter-grid advanced-grid">
						<EdgeLinkField v-model="filters.supplier_group" label="Supplier Group" placeholder="All supplier groups" :searcher="supplierGroupSearch" @select="onSupplierGroupSelected" @clear="clearSupplierGroup" />
						<EdgeLinkField v-if="reportType !== 'supplier_payables' && !config.supplierPerformance" v-model="filters.item_group" label="Item Group" placeholder="All item groups" :searcher="itemGroupSearch" @select="onItemGroupSelected" @clear="clearItemGroup" />
						<EdgeLinkField v-if="reportType !== 'supplier_payables' && !config.supplierPerformance" v-model="filters.item_code" :selectedLabel="itemLabel" label="Item" placeholder="All items" :searcher="itemSearch" @select="onItemSelected" @clear="clearItem" />
						<EdgeLinkField v-if="reportType !== 'supplier_payables' && !config.supplierPerformance" v-model="filters.warehouse" label="Warehouse" placeholder="All warehouses in scope" :searcher="warehouseSearch" @select="onWarehouseSelected" @clear="filters.warehouse = ''" />
						<EdgeDropdown v-if="reportType !== 'supplier_payables' && !config.supplierPerformance" v-model="filters.invoice_kind" :options="['All', 'Purchases', 'Returns']" label="Invoice Type" @change="onSupplierFacetChange" />
						<EdgeDropdown v-if="!config.supplierPerformance" v-model="filters.status" :options="invoiceStatuses" label="Invoice Status" placeholder="All statuses" @change="onSupplierFacetChange" />
					</div>
				</details>
			</template>
			<template #resultMeta>
				<span v-if="scan.invoices !== undefined">{{ scan.invoices }} submitted invoice{{ scan.invoices === 1 ? "" : "s" }} scanned</span>
				<span v-if="config.supplierPerformance && scan.purchase_invoices !== undefined">{{ scan.purchase_invoices }} period invoice{{ scan.purchase_invoices === 1 ? "" : "s" }} scanned</span>
				<span v-if="reportType === 'supplier_payables'">Current ERPNext outstanding balances aged at {{ formatDate(payablesAgeingDate || filters.as_of_date, "today") }}</span>
				<span v-if="reportType === 'supplier_payables' && settlementNotice" class="settlement-notice">{{ settlementNotice }}</span>
				<button
					v-if="reportType === 'supplier_payables' && canPaySupplier && selectedPayableCount"
					class="edge-primary-button settlement-button"
					type="button"
					:disabled="supplierPaymentOpen"
					@click="openSelectedSupplierPayment"
				>
					Pay Selected ({{ selectedPayableCount }}) · {{ formatValue(selectedPayableTotal, "Currency", companyCurrency) }}
				</button>
				<span v-if="config.supplierPerformance">Period purchases · current payables aged at {{ formatDate(payablesAgeingDate, "today") }}</span>
				<span v-if="companyCurrency">Amounts in {{ companyCurrency }}</span>
				<span>Bounded server dataset · {{ providerDatasetLimit.toLocaleString() }} row cap</span>
			</template>
		</EdgeReportShell>

		<SimplePaymentDialog
			v-if="['supplier_payables', 'purchase_register'].includes(reportType) && canPaySupplier"
			:open="supplierPaymentOpen"
			intent="pay-supplier"
			:initialContext="supplierPaymentContext"
			:nativeFallbackEnabled="canUseNativeDesk"
			:allowMultiReferenceSupplierPayment="reportType === 'supplier_payables'"
			@close="closeSupplierPayment"
			@saved="handleSupplierPaymentSaved"
			@open-native="openNativePayment"
		/>
	</EdgeAppShell>
</template>

<script>
import SimplePaymentDialog from "../retailedge_business_hub/SimplePaymentDialog.vue";

const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeReportShell", "EdgeLinkField", "EdgeDropdown", "EdgeSmartDateRange"];
const REPORT_PRODUCT = "RetailEdge";
const REPORT_CONFIG = {
	purchase_analysis: {
		title: "Purchase Analysis",
		subtitle: "Group submitted purchases and returns by time, item, category, supplier, Branch or warehouse.",
		providerKey: "purchase-analysis",
		route: "/app/purchase-analysis",
		analysis: true,
	},
	supplier_performance: {
		title: "Supplier Performance",
		subtitle: "Compare period purchasing, returns and current payable exposure by supplier without inventing a supplier score.",
		providerKey: "supplier-performance",
		route: "/app/supplier-performance",
		supplierPerformance: true,
	},
	purchase_register: {
		title: "Purchase Register",
		subtitle: "A clear invoice-level view of submitted purchases, returns, taxes, due dates, and outstanding balances.",
		providerKey: "purchase-register",
		route: "/app/purchase-register",
	},
	supplier_payables: {
		title: "Supplier Payables",
		subtitle: "See current unpaid supplier bills, overdue exposure, due dates, and ageing from ERPNext's live outstanding balances.",
		providerKey: "supplier-payables",
		route: "/app/supplier-payables",
	},
};

function runtimeComponents() { return window.EdgeSuiteUI?.components || {}; }
function callMethod(method, args = {}) {
	return new Promise((resolve, reject) => frappe.call({ method, args, callback: (response) => resolve(response.message || {}), error: reject }));
}
function errorMessage(error, fallback) { return error?.message || error?.exc || error?.exception || fallback; }

export default {
	name: "PurchaseReportingReport",
	props: { reportType: { type: String, default: "purchase_register" } },
	components: {
		...Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, runtimeComponents()[name]])),
		SimplePaymentDialog,
	},
	data() {
		return {
			edgeUIValid: true, missingComponents: [], metadataLoading: true, loading: false, error: "",
			rows: [], columns: [], summary: [], reportSort: null, appliedFilters: {}, requestSequence: 0,  pagination: {}, scan: {}, menuItems: [], tenantName: "", branchName: "", userName: "", companyCurrency: "",
			supplierLabel: "", itemLabel: "", payablesAgeingDate: "",
			smartDate: {}, smartDateReference: "",
			filters: { company: "", from_date: "", to_date: "", as_of_date: "", branch: "", supplier: "", supplier_group: "", item_code: "", item_group: "", warehouse: "", status: "", invoice_kind: "All", ageing_bucket: "All", overdue_only: 0, group_by: "Month", page_size: 50 },
			analysisPreset: "Purchase Trend",
			analysisPresets: ["Purchase Trend", "Purchases by Item", "Purchases by Category", "Purchases by Supplier", "Purchases by Supplier Group", "Purchases by Branch", "Purchases by Warehouse", "Daily Purchases", "Weekly Purchases", "Quarterly Purchases", "Yearly Purchases", "Custom"],
			groupByOptions: ["Day", "Week", "Month", "Quarter", "Year", "Item", "Item Group", "Supplier", "Supplier Group", "Branch", "Warehouse"],
			currentPage: 1,
			canUseNativeDesk: false,
			canPaySupplier: false,
			supplierPaymentOpen: false,
			supplierPaymentContext: {},
			selectedPayables: [],
			settlementNotice: "",
			ageingBuckets: ["All", "Current", "1-30 Days", "31-60 Days", "61-90 Days", "91+ Days"],
			invoiceStatuses: ["Paid", "Unpaid", "Overdue", "Partly Paid", "Return", "Credit Note"],
		};
	},
	computed: {
		config() { return REPORT_CONFIG[this.reportType] || REPORT_CONFIG.purchase_register; },
		activeRoute() { return this.config.route; },
		requiredReady() { return Boolean(this.filters.company && (this.reportType === "supplier_payables" || this.filters.from_date && this.filters.to_date)); },
		reportProvider() { return window.EdgeSuiteReports?.getProvider?.(REPORT_PRODUCT, this.config.providerKey) || window.EdgeSuiteUI?.reports?.getProvider?.(REPORT_PRODUCT, this.config.providerKey) || null; },
		providerDatasetLimit() { return Number(this.reportProvider?.max_dataset_rows || 0); },
		selectedPayableCount() { return this.selectedPayables.length; },
		selectedPayableTotal() { return this.selectedPayables.reduce((total, row) => total + (Number(row.outstanding) || 0), 0); },
		reportColumns() {
			const columns = (this.columns || []).filter((column) => !column.hidden).map((column) => ({
				...column,
				fieldtype: column.fieldtype || column.type || "Data",
				clickable: Boolean(column.clickable) || (this.canUseNativeDesk && ["invoice", "supplier", "return_against"].includes(column.fieldname)),
			}));
			if (this.reportType === "supplier_payables" && this.canPaySupplier) {
				columns.push({ label: "Settle", fieldname: "settlement_action", fieldtype: "Data", width: 90, clickable: true });
				columns.push({ label: "Payment", fieldname: "payment_action", fieldtype: "Data", width: 110, clickable: true });
			}
			return columns;
		},
	},
	created() {
		const components = runtimeComponents();
		this.missingComponents = REQUIRED_COMPONENTS.filter((name) => !components[name]);
		this.edgeUIValid = this.missingComponents.length === 0;
	},
	mounted() { this.fetchMetadata(); },
	methods: {
		formatDate(value, fallback = "—") { if (!value) return fallback; try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } },
		async fetchMetadata() {
			this.metadataLoading = true; this.error = "";
			try {
				const navigationPromise = typeof window.retailedgeGetBusinessHubContext === "function" ? window.retailedgeGetBusinessHubContext() : callMethod("retailedge.edgesuite_ui.get_retailedge_business_hub_context");
				const [context, navigation] = await Promise.all([callMethod("retailedge.purchase_reporting.get_purchase_reporting_context"), navigationPromise]);
				this.filters = { ...this.filters, ...(context.default_filters || {}) };
				const hubHandoff = this.reportType === "supplier_payables"
					? window.retailedgeConsumeBusinessHubRouteOptions?.("supplier-payables") || {}
					: {};
				const handoffPurchaseInvoice = String(hubHandoff.purchase_invoice || "").trim();
				const { purchase_invoice: _purchaseInvoice, ...reportHandoff } = hubHandoff;
				this.filters = { ...this.filters, ...reportHandoff };
				this.smartDateReference = reportHandoff.to_date || context.default_filters?.to_date || this.filters.to_date || "";
				if (this.reportType !== "supplier_payables") this.syncSmartDateFromFilters();
				this.tenantName = hubHandoff.company || context.tenant_name || this.filters.company || ""; this.branchName = hubHandoff.branch || context.branch_name || this.filters.branch || ""; this.userName = context.user_name || ""; this.companyCurrency = context.company_currency || "";
				this.menuItems = this.mapNavigationGroups(navigation.navigation_groups || []);
				this.canUseNativeDesk = Boolean(navigation?.access?.can_use_native_desk);
				this.canPaySupplier = Boolean(context.capabilities?.can_pay_supplier);
				if (this.requiredReady) await this.fetchData();
				if (
					this.reportType === "supplier_payables"
					&& this.canPaySupplier
					&& handoffPurchaseInvoice
					&& hubHandoff.supplier
				) {
					this.supplierPaymentContext = {
						company: hubHandoff.company || this.filters.company || "",
						branch: hubHandoff.branch || this.filters.branch || "",
						party: hubHandoff.supplier,
						reference_name: handoffPurchaseInvoice,
					};
					this.supplierPaymentOpen = true;
				}
			} catch (error) { this.error = errorMessage(error, "Failed to load Purchase report controls."); }
			finally { this.metadataLoading = false; }
		},
		mapNavigationGroups(groups) { return (groups || []).map((group) => ({ ...group, items: (group.items || []).map((item) => ({ ...item, route: this.routeForItem(item) })) })); },
		routeForItem(item) { if (item.target_type === "Page") return `/app/${item.target}`; if (item.target_type === "Report") return `/app/query-report/${encodeURIComponent(item.target)}`; if (item.target_type === "DocType") return `/app/${String(item.target || "").toLowerCase().replace(/\s+/g, "-")}`; return item.target || ""; },
		handleNavigation(route) { const item = this.menuItems.flatMap((group) => group.items || []).find((candidate) => candidate.route === route); if (!item) return; if ((item.target_type === "DocType" || item.target_type === "Report") && !this.canUseNativeDesk) return; if (item.target_type === "Page") frappe.set_route(item.target); else if (item.target_type === "Report") frappe.set_route("query-report", item.target); else if (item.target_type === "DocType") frappe.set_route("List", item.target); else if (item.target_type === "URL" && item.target) window.location.assign(item.target); },
		async searchOptions(kind, txt) { const result = await callMethod("retailedge.purchase_reporting.search_purchase_reporting_options", { kind, txt, company: this.filters.company, branch: this.filters.branch, item_group: this.filters.item_group, supplier_group: this.filters.supplier_group, report_type: ["purchase_analysis", "supplier_performance"].includes(this.reportType) ? "purchase_register" : this.reportType, from_date: this.filters.from_date, to_date: this.filters.to_date, as_of_date: this.filters.as_of_date, invoice_kind: this.filters.invoice_kind, status: this.filters.status }); return Array.isArray(result) ? result : []; },
		companySearch(txt) { return this.searchOptions("company", txt); }, branchSearch(txt) { return this.searchOptions("branch", txt); }, supplierSearch(txt) { return this.searchOptions("supplier", txt); }, supplierGroupSearch(txt) { return this.searchOptions("supplier_group", txt); }, itemGroupSearch(txt) { return this.searchOptions("item_group", txt); }, itemSearch(txt) { return this.searchOptions("item", txt); }, warehouseSearch(txt) { return this.searchOptions("warehouse", txt); },
		onCompanySelected(option) { this.filters.company = option.value; this.filters.branch = ""; this.filters.warehouse = ""; this.clearSupplier(); this.branchName = ""; this.currentPage = 1; },
		onBranchSelected(option) { this.filters.branch = option.value; this.filters.warehouse = ""; this.clearSupplier(); this.branchName = option.label || option.value; this.currentPage = 1; },
		clearBranch() { this.filters.branch = ""; this.filters.warehouse = ""; this.branchName = ""; this.currentPage = 1; },
		syncSmartDateFromFilters() {
			if (!this.filters.from_date || !this.filters.to_date) { this.smartDate = {}; return; }
			this.smartDate = { expression: "custom", from_date: this.filters.from_date, to_date: this.filters.to_date, label: this.filters.from_date === this.filters.to_date ? this.filters.from_date : `${this.filters.from_date} – ${this.filters.to_date}` };
		},
		onSmartDateResolved(value) {
			if (!value?.from_date || !value?.to_date) return;
			this.smartDate = { ...value };
			this.filters.from_date = value.from_date;
			this.filters.to_date = value.to_date;
			this.clearSupplier();
			this.currentPage = 1;
		},
		onAnalysisPresetChange() {
			const groups = {
				"Purchase Trend": "Month",
				"Purchases by Item": "Item",
				"Purchases by Category": "Item Group",
				"Purchases by Supplier": "Supplier",
				"Purchases by Supplier Group": "Supplier Group",
				"Purchases by Branch": "Branch",
				"Purchases by Warehouse": "Warehouse",
				"Daily Purchases": "Day",
				"Weekly Purchases": "Week",
				"Quarterly Purchases": "Quarter",
				"Yearly Purchases": "Year",
			};
			if (groups[this.analysisPreset]) this.filters.group_by = groups[this.analysisPreset];
			this.currentPage = 1;
		},
		onAnalysisGroupChange() {
			const presets = {
				Month: "Purchase Trend", Item: "Purchases by Item", "Item Group": "Purchases by Category",
				Supplier: "Purchases by Supplier", "Supplier Group": "Purchases by Supplier Group",
				Branch: "Purchases by Branch", Warehouse: "Purchases by Warehouse", Day: "Daily Purchases",
				Week: "Weekly Purchases", Quarter: "Quarterly Purchases", Year: "Yearly Purchases",
			};
			this.analysisPreset = presets[this.filters.group_by] || "Custom";
			this.currentPage = 1;
		},
		onSupplierFacetChange() { this.clearSupplier(); this.currentPage = 1; },
		onSupplierGroupSelected(option) { this.filters.supplier_group = option?.value || ""; this.clearSupplier(); this.currentPage = 1; },
		clearSupplierGroup() { this.filters.supplier_group = ""; this.clearSupplier(); this.currentPage = 1; },
		onSupplierSelected(option) { this.filters.supplier = option.value; this.supplierLabel = option.label || option.value; this.currentPage = 1; }, clearSupplier() { this.filters.supplier = ""; this.supplierLabel = ""; this.currentPage = 1; },
		onItemGroupSelected(option) { this.filters.item_group = option.value; this.filters.item_code = ""; this.itemLabel = ""; this.currentPage = 1; }, clearItemGroup() { this.filters.item_group = ""; this.filters.item_code = ""; this.itemLabel = ""; this.currentPage = 1; },
		onItemSelected(option) { this.filters.item_code = option.value; this.itemLabel = option.label || option.value; if (!this.filters.item_group && option.raw?.item_group) this.filters.item_group = option.raw.item_group; this.currentPage = 1; }, clearItem() { this.filters.item_code = ""; this.itemLabel = ""; this.currentPage = 1; },
		async onWarehouseSelected(option) { this.filters.warehouse = option.value; this.currentPage = 1; if (!this.filters.company) return; const previousBranch = this.filters.branch; try { const resolved = await callMethod("retailedge.guided_entry_context.resolve_branch_warehouse_selection", { company: this.filters.company, branch: this.filters.branch, warehouse: this.filters.warehouse, preference: "default" }); if (resolved.branch) { this.filters.branch = resolved.branch; this.branchName = resolved.branch; if (resolved.branch !== previousBranch) this.clearSupplier(); } } catch (error) { this.filters.warehouse = ""; this.error = errorMessage(error, "The selected Warehouse is not valid for this purchase context."); } },
		applyFilters() { this.currentPage = 1; return this.fetchData(); },
		providerFilters() { const { page_size: _pageSize, ...filters } = this.filters; if (this.reportType === "supplier_payables") { delete filters.from_date; delete filters.to_date; delete filters.item_code; delete filters.item_group; delete filters.warehouse; delete filters.invoice_kind; delete filters.group_by; } else if (this.config.supplierPerformance) { delete filters.as_of_date; delete filters.ageing_bucket; delete filters.item_code; delete filters.item_group; delete filters.warehouse; delete filters.invoice_kind; delete filters.status; delete filters.group_by; } else { delete filters.as_of_date; delete filters.ageing_bucket; if (!this.config.analysis) delete filters.group_by; } return filters; },
		async fetchData(useApplied = false) {
			const filters = useApplied === true ? { ...this.appliedFilters } : this.providerFilters();
			if (!filters.company || (useApplied !== true && !this.requiredReady)) return; if (!this.reportProvider?.load) { this.error = `The ${this.config.title} reporting service is unavailable.`; return; }
			const request = ++this.requestSequence;
			this.loading = true; this.error = "";
			try {
				const pageSize = Number(this.filters.page_size || 50); const start = Math.max(0, (this.currentPage - 1) * pageSize);
				const result = await this.reportProvider.load({ filters, start, page_length: pageSize, sort: this.reportSort });
				if (request !== this.requestSequence) return;
				this.appliedFilters = filters;
				const providerRows = result.rows || [];
				this.selectedPayables = [];
				this.settlementNotice = "";
				this.rows = this.reportType === "supplier_payables" && this.canPaySupplier
					? providerRows.map((row) => ({ ...row, settlement_action: "Select", payment_action: "Pay Supplier" }))
					: providerRows;
				this.columns = (result.columns || []).filter((column) => !column.hidden); this.summary = result.summary || []; this.reportSort = result.sort || null; this.scan = result.metadata?.scan || {}; this.companyCurrency = result.metadata?.company_currency || this.companyCurrency; this.payablesAgeingDate = result.metadata?.ageing_date || result.metadata?.payables_ageing_date || this.payablesAgeingDate;
				const totalRows = Number(result.total || this.rows.length); const totalPages = Math.max(1, Math.ceil(totalRows / pageSize)); if (this.currentPage > totalPages) this.currentPage = totalPages;
				this.pagination = { page: this.currentPage, page_size: pageSize, total_rows: totalRows, total_pages: totalPages, has_previous: this.currentPage > 1, has_next: this.currentPage < totalPages };
			} catch (error) {
				if (request !== this.requestSequence) return;
				this.appliedFilters = {}; this.rows = []; this.columns = []; this.summary = []; this.error = errorMessage(error, `${this.config.title} failed to load.`); }
			finally { if (request === this.requestSequence) this.loading = false; }
		},
		handleSortChange(sort) { this.reportSort = sort || null; this.currentPage = 1; return this.fetchData(true); },
		goToPage(page) { const next = Math.max(1, Number(page || 1)); if (next === Number(this.pagination?.page || this.currentPage)) return; this.currentPage = next; this.fetchData(true); },
		setPageSize(pageSize) { this.filters.page_size = Number(pageSize || 50); this.currentPage = 1; this.fetchData(true); },
		rowKey(row, index) { return row.group_key || row.supplier || row.invoice || `${this.reportType}:${index}`; },
		isPayableSelected(row) {
			return Boolean(row?.invoice && this.selectedPayables.some((selected) => selected.invoice === row.invoice));
		},
		togglePayableSelection(row) {
			if (!this.canPaySupplier || this.reportType !== "supplier_payables" || !row?.invoice || !row?.supplier) return;
			const existingIndex = this.selectedPayables.findIndex((selected) => selected.invoice === row.invoice);
			if (existingIndex >= 0) {
				this.settlementNotice = "";
				this.selectedPayables.splice(existingIndex, 1);
				row.settlement_action = "Select";
				return;
			}
			if (this.selectedPayables.length >= 20) {
				this.settlementNotice = "Supplier settlement supports at most 20 invoices at a time.";
				return;
			}
			const first = this.selectedPayables[0];
			if (first && first.supplier !== row.supplier) {
				this.settlementNotice = "Select invoices for one supplier at a time.";
				return;
			}
			const rowBranch = String(row.branch || this.filters.branch || "");
			const firstBranch = first ? String(first.branch || this.filters.branch || "") : rowBranch;
			if (first && firstBranch !== rowBranch) {
				this.settlementNotice = "Select invoices from one Branch at a time.";
				return;
			}
			this.settlementNotice = "";
			this.selectedPayables.push({
				invoice: row.invoice,
				supplier: row.supplier,
				branch: rowBranch,
				outstanding: Number(row.outstanding || 0),
			});
			row.settlement_action = "Selected";
		},
		openSelectedSupplierPayment() {
			if (!this.canPaySupplier || this.reportType !== "supplier_payables" || !this.selectedPayables.length) return;
			const first = this.selectedPayables[0];
			this.supplierPaymentContext = {
				company: this.filters.company || "",
				branch: first.branch || this.filters.branch || "",
				party: first.supplier,
				references: this.selectedPayables.map((row) => ({ reference_name: row.invoice })),
			};
			this.supplierPaymentOpen = true;
		},
		openSupplierPayment(row) {
			if (!this.canPaySupplier || !["supplier_payables", "purchase_register"].includes(this.reportType) || !row?.invoice || !row?.supplier) return;
			this.supplierPaymentContext = {
				company: this.filters.company || "",
				branch: row.branch || this.filters.branch || "",
				party: row.supplier,
				reference_name: row.invoice,
			};
			this.supplierPaymentOpen = true;
		},
		runPurchaseRegisterAction(row) {
			if (this.reportType !== "purchase_register" || !row?.invoice) return;
			if (row.next_action_key === "pay-supplier") {
				this.openSupplierPayment(row);
				return;
			}
			if (row.next_action_key === "review-payable") {
				window.__retailedgeBusinessHubRouteHandoff = {
					target: "supplier-payables",
					filters: { company: this.filters.company || "", branch: row.branch || this.filters.branch || "", supplier: row.supplier || "" },
					createdAt: Date.now(),
				};
				frappe.route_options = { company: this.filters.company || "", branch: row.branch || this.filters.branch || "", supplier: row.supplier || "" };
				frappe.set_route("supplier-payables");
				return;
			}
			if (row.next_action_key === "review-return" && this.canUseNativeDesk) {
				frappe.set_route("Form", "Purchase Invoice", row.invoice);
			}
		},
		closeSupplierPayment() { this.supplierPaymentOpen = false; this.supplierPaymentContext = {}; },
		async handleSupplierPaymentSaved(_result) {
			this.closeSupplierPayment();
			this.selectedPayables = [];
			await this.fetchData();
		},
		openNativePayment() { if (!this.canUseNativeDesk) return; this.closeSupplierPayment(); frappe.new_doc("Payment Entry"); },
		openReportCell(payload) {
			const column = payload?.column; const row = payload?.row;
			if (!column || !row) return;
			if (column.fieldname === "settlement_action") { this.togglePayableSelection(row); return; }
			if (column.fieldname === "payment_action") { this.openSupplierPayment(row); return; }
			if (column.fieldname === "next_action") { this.runPurchaseRegisterAction(row); return; }
			if (!this.canUseNativeDesk) return;
			const value = row[column.fieldname]; if (!value) return;
			if (["invoice", "return_against"].includes(column.fieldname)) frappe.set_route("Form", "Purchase Invoice", value);
			else if (column.fieldname === "supplier") frappe.set_route("Form", "Supplier", value);
		},
		formatCell(value, column) { return this.formatValue(value, column.fieldtype, column.options || this.companyCurrency); },
		formatValue(value, fieldtype, currency) { if (value === null || value === undefined || value === "") return "—"; if (fieldtype === "Currency") { const number = Number(value); if (!Number.isFinite(number)) return String(value); try { return window.retailedge.formatPlainValue(number, { fieldtype: "Currency", options: currency || this.companyCurrency }); } catch (_error) { return number.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); } } if (fieldtype === "Float") { const number = Number(value); return Number.isFinite(number) ? number.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(value); } if (fieldtype === "Int") return Number(value).toLocaleString(); if (fieldtype === "Percent") { const number = Number(value); return Number.isFinite(number) ? `${number.toLocaleString(undefined, { maximumFractionDigits: 2 })}%` : String(value); } if (fieldtype === "Date") { try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } } return String(value); },
	},
};
</script>

<style scoped>
.purchase-report-fallback { margin:20px; padding:24px; border:1px solid var(--edge-border,#d9d9d9); border-radius:var(--edge-radius-lg,10px); background:var(--edge-surface,#fff); display:flex; flex-direction:column; gap:8px; }
.purchase-filter-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:var(--edge-space-md,16px); align-items:end; width:100%; }
.advanced-filters { margin-top:var(--edge-space-md,16px); }
.advanced-filters summary { cursor:pointer; font-weight:600; color:var(--edge-text,#101828); }
.advanced-grid { margin-top:var(--edge-space-sm,10px); }
.edge-field { display:flex; flex-direction:column; gap:6px; min-width:0; }
.edge-field-label { font-size:.78rem; font-weight:600; color:var(--edge-text-muted,#667085); }
.edge-input,.edge-primary-button { min-height:38px; border:1px solid var(--edge-border,#d9d9d9); border-radius:var(--edge-radius-md,8px); background:var(--edge-surface,#fff); color:var(--edge-text,#101828); padding:0 10px; }
.edge-input--readonly { display:flex; align-items:center; color:var(--edge-text-muted,#667085); background:var(--edge-surface-subtle,#f8fafc); }
.edge-primary-button { background:var(--edge-primary,#0f766e); color:#fff; border-color:var(--edge-primary,#0f766e); font-weight:600; cursor:pointer; }
.edge-primary-button:disabled { opacity:.55; cursor:not-allowed; }
.settlement-button { min-height:30px; padding:0 10px; font-size:.78rem; }
.settlement-notice { color:var(--edge-warning-text,#92400e); font-size:.78rem; font-weight:600; }
@media (max-width:1180px) { .purchase-filter-grid { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media (max-width:860px) { .purchase-filter-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width:560px) { .purchase-filter-grid { grid-template-columns:1fr; } }
</style>