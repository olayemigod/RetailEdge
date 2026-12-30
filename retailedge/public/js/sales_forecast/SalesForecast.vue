<template>
	<div v-if="!edgeUIValid" class="forecast-fallback">
		<strong>Sales Forecast could not start.</strong>
		<span>Required interface components are unavailable. Refresh the page or contact your administrator.</span>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		title="Sales Forecast"
		:tenantName="tenantName"
		:branchName="branchName || filters.branch"
		:userName="userName"
		:menuItems="menuItems"
		activeRoute="/app/retailedge-sales-forecast"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<EdgeReportShell
			title="Sales Forecast"
			eyebrow="Forecasting & Planning"
			subtitle="Estimate future net sales from completed months of sales history."
			:columns="reportColumns"
			:rows="rows"
			:sort="reportSort"
			@sort-change="handleSortChange"
			:summary="summary"
			:loading="loading || metadataLoading"
			:error="error"
			rowKey="period_start"
			:formatter="formatCell"
			emptyTitle="No completed sales history matched these filters"
			emptyDescription="Adjust Company, Branch, customer, salesperson, item or warehouse filters and try again."
			loadingMessage="Calculating sales forecast…"
			@retry="fetchData"
		>
			<template #actions>
				<EdgeExportMenu v-if="rows.length && !loading && !metadataLoading" :dataset="exportDataset" :loadDataset="loadExportDataset" />
				<button class="edge-button edge-button--secondary" type="button" @click="openPlanningWorkspace">Planning Workspace</button>
			</template>

			<template #filters>
				<div class="forecast-filter-grid">
					<EdgeLinkField v-model="filters.company" label="Company" required placeholder="Search company" :searcher="companySearch" @select="onCompanySelected" @clear="onCompanySelected(null)" />
					<EdgeLinkField v-model="filters.branch" :context="{ company: filters.company }" label="Branch" placeholder="All permitted branches" :searcher="branchSearch" @select="onBranchSelected" @clear="clearBranch" />
					<label class="edge-field"><span class="edge-field-label">As of Date</span><input v-model="filters.as_of_date" class="edge-input" type="date" /></label>
					<EdgeDropdown :modelValue="String(filters.history_months)" :options="historyOptions.map(String)" label="History Months" @update:modelValue="filters.history_months = Number($event || 12)" />
					<EdgeDropdown :modelValue="String(filters.forecast_months)" :options="Array.from({ length: 12 }, (_, index) => String(index + 1))" label="Forecast Months" @update:modelValue="filters.forecast_months = Number($event || 1)" />
					<EdgeLinkField v-model="filters.customer" :context="{ company: filters.company, branch: filters.branch, as_of_date: filters.as_of_date, history_months: filters.history_months }" label="Customer" placeholder="All customers" :searcher="customerSearch" @select="onCustomerSelected" @clear="clearCustomer" />
					<EdgeLinkField v-model="filters.salesperson" :context="{ company: filters.company, branch: filters.branch, as_of_date: filters.as_of_date, history_months: filters.history_months }" label="Salesperson" placeholder="All salespeople" :searcher="salespersonSearch" @select="onSalespersonSelected" @clear="clearSalesperson" />
					<EdgeLinkField v-model="filters.item_group" label="Item Group" placeholder="All item groups" :searcher="itemGroupSearch" @select="onItemGroupSelected" @clear="clearItemGroup" />
					<EdgeLinkField v-model="filters.item_code" :context="{ item_group: filters.item_group }" label="Item" placeholder="All items" :searcher="itemSearch" @select="onItemSelected" @clear="clearItem" />
					<EdgeLinkField v-model="filters.warehouse" :context="{ company: filters.company, branch: filters.branch }" label="Warehouse" placeholder="All permitted warehouses" :searcher="warehouseSearch" @select="onWarehouseSelected" @clear="clearWarehouse" />
					<div class="filter-action"><button class="edge-primary-button" type="button" :disabled="loading || !filters.company" @click="fetchData">{{ loading ? "Forecasting…" : "Apply / Refresh" }}</button></div>
				</div>
			</template>

			<template #resultMeta>
				<span v-if="scope.company">Company: {{ scope.company }} · Branch: {{ scope.branch || "All permitted branches" }}</span>
				<span>History: {{ formatDate(scope.history_from_date) }} to {{ formatDate(scope.history_to_date) }}</span>
				<span>Forecast starts: {{ formatDate(scope.forecast_start) }}</span>
				<span>{{ metadata.history_policy || "Completed calendar months only." }}</span>
				<span>{{ forecastMethod }}</span>
				<span>{{ metadata.profit_truth || "This report estimates sales, not profit." }}</span>
			</template>
		</EdgeReportShell>
	</EdgeAppShell>
</template>

<script>
const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeReportShell", "EdgeLinkField", "EdgeExportMenu", "EdgeDropdown"];
function runtimeComponents() { return window.EdgeSuiteUI?.components || {}; }
function callMethod(method, args = {}) { return new Promise((resolve, reject) => frappe.call({ method, args, callback: (response) => resolve(response.message || {}), error: reject })); }
function errorMessage(error, fallback) { return error?.message || error?.exc || error?.exception || fallback; }

export default {
	name: "SalesForecast",
	props: { pageMethod: { type: String, required: true }, exportMethod: { type: String, required: true } },
	components: Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, runtimeComponents()[name]])),
	data() {
		return {
			reportSort: null,
			edgeUIValid: true, missingComponents: [], metadataLoading: true, loading: false, error: "",
			rows: [], columns: [], summary: [], metadata: {}, scope: {}, menuItems: [], tenantName: "", branchName: "", userName: "", canUseNativeDesk: false,
			filters: { company: "", branch: "", as_of_date: "", history_months: 6, forecast_months: 3, customer: "", salesperson: "", item_group: "", item_code: "", warehouse: "" },
			historyOptions: Array.from({ length: 24 }, (_, index) => index + 1), appliedFilters: {}, requestSequence: 0,
		};
	},
	computed: {
		reportColumns() { return (this.columns || []).map((column) => ({ ...column })); },
		forecastMethod() {
			const method = this.metadata.forecast_engine?.method;
			if (method === "Last Actual") return "Latest completed month's net sales (fewer than 3 months of history)";
			if (method === "Moving Average + Trend") return "Recent average net sales adjusted for the monthly trend";
			return "Forecast based on completed months";
		},
		exportDataset() { return { title: "Sales Forecast", filename: `ProcessEdge Retail Sales Forecast ${this.appliedFilters.company || ""}`.trim(), columns: this.columns, rows: this.rows, filters: this.exportFilters, summary: this.summary, metadata: this.exportMetadata }; },
		exportFilters() {
			const labels = { company: "Company", branch: "Branch", as_of_date: "As of Date", history_months: "History Months", forecast_months: "Forecast Months", customer: "Customer", salesperson: "Salesperson", item_group: "Item Group", item_code: "Item", warehouse: "Warehouse" };
			return Object.entries(labels).map(([key, label]) => ({ label, value: this.appliedFilters[key] })).filter((entry) => entry.value !== "" && entry.value !== null && entry.value !== undefined);
		},
		exportMetadata() { return [ { label: "Sales Basis", value: this.metadata.sales_truth || "Submitted Sales Invoices" }, { label: "History Policy", value: this.metadata.history_policy || "Completed months" }, { label: "Forecast Method", value: this.forecastMethod }, { label: "Accounting Changes", value: "None" } ]; },
	},
	created() { const components = runtimeComponents(); this.missingComponents = REQUIRED_COMPONENTS.filter((name) => !components[name]); this.edgeUIValid = this.missingComponents.length === 0; },
	mounted() { this.fetchMetadata(); },
	methods: {
		formatDate(value) { if (!value) return "—"; try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } },
		async fetchMetadata() {
			this.metadataLoading = true; this.error = "";
			try {
				const navigationPromise = typeof window.retailedgeGetBusinessHubContext === "function" ? window.retailedgeGetBusinessHubContext() : callMethod("retailedge.edgesuite_ui.get_retailedge_business_hub_context");
				const [context, navigation] = await Promise.all([callMethod("retailedge.sales_reporting.get_sales_reporting_context"), navigationPromise]);
				const defaults = context.default_filters || {};
				this.filters.company = defaults.company || ""; this.filters.branch = defaults.branch || ""; this.filters.as_of_date = defaults.to_date || frappe.datetime.get_today();
				this.tenantName = context.tenant_name || this.filters.company || ""; this.branchName = context.branch_name || this.filters.branch || ""; this.userName = context.user_name || "";
				this.menuItems = this.mapNavigationGroups(navigation.navigation_groups || []);
				this.canUseNativeDesk = Boolean(navigation.access?.can_use_native_desk);
				if (this.filters.company) await this.fetchData();
			} catch (error) { this.error = errorMessage(error, "Sales Forecast controls could not be loaded."); }
			finally { this.metadataLoading = false; }
		},
		mapNavigationGroups(groups) { return (groups || []).map((group) => ({ ...group, items: (group.items || []).map((item) => ({ ...item, route: this.routeForItem(item) })) })); },
		routeForItem(item) { if (item.target_type === "Page") return `/app/${item.target}`; if (item.target_type === "Report") return `/app/query-report/${encodeURIComponent(item.target)}`; if (item.target_type === "DocType") return `/app/${String(item.target || "").toLowerCase().replace(/\s+/g, "-")}`; return item.target || ""; },
		handleNavigation(route) { const item = this.menuItems.flatMap((group) => group.items || []).find((candidate) => candidate.route === route); if (!item) return; if (["DocType", "Report"].includes(item.target_type) && !this.canUseNativeDesk) return; if (item.target_type === "Page") frappe.set_route(item.target); else if (item.target_type === "Report" || item.target_type === "DocType") window.open(route, "_blank", "noopener,noreferrer"); else if (item.target_type === "URL" && item.target) window.open(item.target, "_blank", "noopener,noreferrer"); },
		openPlanningWorkspace() { frappe.set_route("forecasting-planning"); },
		async searchOptions(kind, txt) {
			const filters = { ...this.filters };
			const result = await callMethod("retailedge.sales_forecasting.search_sales_forecast_options", { kind, txt, filters });
			const keys = kind === "customer" || kind === "salesperson" ? ["company", "branch", "as_of_date", "history_months"] : ["company", "branch", "item_group"];
			return keys.every((key) => filters[key] === this.filters[key]) && Array.isArray(result) ? result : [];
		},
		companySearch(txt) { return this.searchOptions("company", txt); }, branchSearch(txt) { return this.searchOptions("branch", txt); }, customerSearch(txt) { return this.searchOptions("customer", txt); }, salespersonSearch(txt) { return this.searchOptions("salesperson", txt); }, itemGroupSearch(txt) { return this.searchOptions("item_group", txt); }, itemSearch(txt) { return this.searchOptions("item", txt); }, warehouseSearch(txt) { return this.searchOptions("warehouse", txt); },
		onCompanySelected(option) { this.filters.company = option?.value || ""; this.filters.branch = ""; this.filters.customer = ""; this.filters.salesperson = ""; this.filters.item_group = ""; this.filters.item_code = ""; this.filters.warehouse = ""; },
		onBranchSelected(option) { this.filters.branch = option?.value || ""; this.filters.customer = ""; this.filters.salesperson = ""; this.filters.warehouse = ""; }, clearBranch() { this.filters.branch = ""; this.filters.warehouse = ""; },
		onCustomerSelected(option) { this.filters.customer = option?.value || ""; }, clearCustomer() { this.filters.customer = ""; },
		onSalespersonSelected(option) { this.filters.salesperson = option?.value || ""; }, clearSalesperson() { this.filters.salesperson = ""; },
		onItemGroupSelected(option) { this.filters.item_group = option?.value || ""; this.filters.item_code = ""; }, clearItemGroup() { this.filters.item_group = ""; this.filters.item_code = ""; },
		onItemSelected(option) { this.filters.item_code = option?.value || ""; }, clearItem() { this.filters.item_code = ""; },
		onWarehouseSelected(option) { this.filters.warehouse = option?.value || ""; }, clearWarehouse() { this.filters.warehouse = ""; },
		handleSortChange(sort) { if (!this.appliedFilters.company) return; this.reportSort = sort || null; return this.fetchData(true); },
		async fetchData(useApplied = false) {
			if (!(useApplied === true ? this.appliedFilters.company : this.filters.company)) return;
			const request = ++this.requestSequence;
			const filters = { ...(useApplied === true ? this.appliedFilters : this.filters) };
			this.loading = true; this.error = "";
			try {
				const result = await callMethod(this.pageMethod, { filters, sort: this.reportSort });
				if (request !== this.requestSequence) return;
				this.reportSort = result.sort || null;
				this.scope = result.scope || {};
				this.appliedFilters = { ...filters, as_of_date: this.scope.as_of_date || filters.as_of_date };
				this.rows = result.rows || []; this.columns = result.columns || []; this.summary = result.summary || []; this.metadata = result.metadata || {};
			} catch (error) {
				if (request !== this.requestSequence) return;
				this.rows = []; this.columns = []; this.summary = []; this.metadata = {}; this.scope = {}; this.appliedFilters = {};
				this.error = errorMessage(error, "Sales Forecast failed to load.");
			} finally {
				if (request === this.requestSequence) this.loading = false;
			}
		},
		async loadExportDataset() { return callMethod(this.exportMethod, { filters: { ...this.appliedFilters }, sort: this.reportSort }); },
		formatCurrency(value) { try { return window.retailedge.formatPlainValue(Number(value || 0), { fieldtype: "Currency" }); } catch (_error) { return Number(value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); } },
		formatCell(value, column) { if (column?.fieldtype === "Currency") return value === null || value === undefined ? "—" : this.formatCurrency(value); if (column?.fieldtype === "Date" && value) { try { return frappe.datetime.str_to_user(value); } catch (_error) { return String(value); } } if (value === null || value === undefined || value === "") return "—"; return String(value); },
	},
};
</script>

<style scoped>
.forecast-fallback { display: grid; gap: 6px; padding: 24px; }
.forecast-filter-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; align-items: end; }
.filter-action { display: flex; align-items: end; min-height: 42px; }
@media (max-width: 1100px) { .forecast-filter-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 680px) { .forecast-filter-grid { grid-template-columns: 1fr; } }
</style>
