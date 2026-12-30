<template>
	<div v-if="!edgeUIValid" class="customer-sales-intelligence-fallback">
		<strong>Customer & Sales Intelligence could not start.</strong>
		<span>Required interface components are unavailable. Refresh the page or contact your administrator.</span>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		title="Customer & Sales Intelligence"
		:tenantName="tenantName"
		:branchName="branchName || filters.branch"
		:userName="userName"
		:menuItems="menuItems"
		activeRoute="/app/customer-sales-intelligence"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<EdgeReportShell
			title="Customer & Sales Intelligence"
			eyebrow="Customer Performance"
			subtitle="Understand who is buying, who is returning, customer value, receivable exposure and transactional profitability from submitted sales and receivable records."
			:columns="reportColumns"
			:rows="rows"
			:sort="reportSort"
			@sort-change="handleSortChange"
			:summary="summary"
			:pagination="pagination"
			:loading="loading || metadataLoading"
			:error="error"
			rowKey="customer"
			:formatter="formatCell"
			:pageSizes="[25, 50, 100]"
			emptyTitle="No customer activity found"
			emptyDescription="Adjust the period, company, branch, customer or customer segment and try again."
			loadingMessage="Loading customer intelligence…"
			@retry="fetchData"
			@page-change="goToPage"
			@page-size-change="setPageSize"
			@cell-click="openReportCell"
		>
			<template #actions>
				<EdgeExportMenu
					v-if="rows.length && !loading && !metadataLoading"
					:dataset="exportDataset"
					:loadDataset="loadExportDataset"
				/>
			</template>

			<template #filters>
				<div class="customer-intelligence-filter-grid">
					<EdgeLinkField v-model="filters.company" label="Company" required placeholder="Search company" :searcher="companySearch" @select="onCompanySelected" />
					<EdgeLinkField v-model="filters.branch" label="Branch" placeholder="All permitted branches" :searcher="branchSearch" @select="onBranchSelected" @clear="clearBranch" />
					<EdgeSmartDateRange
						v-model="smartDate"
						class="customer-period-filter"
						label="Period"
						placeholder="e.g. last 30 days, May to June 2026, YTD"
						:referenceDate="smartDateReference || null"
						dateOrder="DMY"
						@resolved="onSmartDateResolved"
					/>
					<EdgeLinkField v-model="filters.customer" :selectedLabel="customerLabel" label="Customer" placeholder="All customers" :searcher="customerSearch" @select="onCustomerSelected" @clear="clearCustomer" />
					<EdgeDropdown v-model="filters.segment" :options="segments" label="Customer Segment" />
					<div class="filter-action">
						<button class="edge-primary-button" type="button" :disabled="loading || !filters.company" @click="applyFilters">
							{{ loading ? "Loading…" : "Apply Filters" }}
						</button>
					</div>
				</div>
			</template>

			<template #resultMeta>
				<span>{{ scopeLabel }}</span>
				<span v-if="scope.from_date && scope.to_date">Sales period: {{ formatDate(scope.from_date) }} to {{ formatDate(scope.to_date) }}</span>
				<span>New/returning uses first submitted sale in the same permitted company/branch scope</span>
				<span>Outstanding values are current receivable exposure, not historical period-end balances</span>
				<span v-if="!showProfitability">Profitability hidden by cost-visibility settings</span>
				<span v-else>Profitability uses recorded transactional cost values</span>
			</template>
		</EdgeReportShell>
	</EdgeAppShell>
</template>

<script>
const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeReportShell", "EdgeLinkField", "EdgeExportMenu", "EdgeDropdown", "EdgeSmartDateRange"];

function runtimeComponents() {
	return window.EdgeSuiteUI?.components || {};
}

function callMethod(method, args = {}) {
	return new Promise((resolve, reject) => {
		frappe.call({
			method,
			args,
			callback: (response) => resolve(response.message || {}),
			error: (error) => reject(error),
		});
	});
}

function errorMessage(error, fallback) {
	return error?.message || error?.exc || error?.exception || fallback;
}

export default {
	name: "CustomerSalesIntelligence",
	props: {
		pageMethod: { type: String, required: true },
		exportMethod: { type: String, required: true },
	},
	components: Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, runtimeComponents()[name]])),
	data() {
		return {
			reportSort: null, appliedFilters: {}, requestSequence: 0,
			edgeUIValid: true,
			missingComponents: [],
			metadataLoading: true,
			loading: false,
			error: "",
			rows: [],
			columns: [],
			summary: [],
			pagination: {},
			scope: {},
			metadata: {},
			menuItems: [],
			canUseNativeDesk: false,
			tenantName: "",
			branchName: "",
			userName: "",
			companyCurrency: "",
			showProfitability: false,
			customerLabel: "",
			smartDate: {},
			smartDateReference: "",
			filters: {
				company: "",
				branch: "",
				from_date: "",
				to_date: "",
				customer: "",
				segment: "All",
				page_size: 50,
			},
			currentPage: 1,
			segments: ["All", "New", "Returning"],
		};
	},
	computed: {
		reportColumns() {
			return (this.columns || []).map((column) => ({
				...column,
				fieldtype: column.fieldtype || column.type || "Data",
				clickable: column.fieldname === "customer",
			}));
		},
		scopeLabel() {
			if (this.scope.customer) return `Customer: ${this.scope.customer}`;
			if (this.scope.branch) return `Branch: ${this.scope.branch}`;
			return this.scope.company ? `Company: ${this.scope.company}` : "Permitted customer scope";
		},
		exportDataset() {
			return {
				title: "Customer & Sales Intelligence",
				filename: `ProcessEdge Retail Customer Sales Intelligence ${this.appliedFilters.company || ""}`.trim(),
				columns: this.columns,
				rows: this.rows,
				filters: this.exportFilters,
				summary: this.summary,
				metadata: this.exportMetadata,
			};
		},
		exportFilters() {
			const labels = {
				company: "Company",
				branch: "Branch",
				from_date: "From Date",
				to_date: "To Date",
				customer: "Customer",
				segment: "Customer Segment",
			};
			return Object.entries(labels)
				.map(([key, label]) => ({ label, value: this.appliedFilters[key] }))
				.filter((entry) => entry.value !== "" && entry.value !== null && entry.value !== undefined && entry.value !== "All");
		},
		exportMetadata() {
			return [
				{ label: "Sales Source", value: "Submitted sales invoices" },
				{ label: "Customer Status", value: "Earliest submitted non-return sale in permitted scope" },
				{ label: "Receivables", value: "Current outstanding receivables" },
				{ label: "Profitability", value: this.showProfitability ? "Recorded transactional profitability" : "Hidden by cost-visibility settings" },
			];
		},
	},
	created() {
		const components = runtimeComponents();
		this.missingComponents = REQUIRED_COMPONENTS.filter((name) => !components[name]);
		this.edgeUIValid = this.missingComponents.length === 0;
	},
	mounted() { this.fetchMetadata(); },
	methods: {
		formatDate(value) { if (!value) return "—"; try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } },
		async fetchMetadata() {
			this.metadataLoading = true;
			this.error = "";
			try {
				const navigationPromise = typeof window.retailedgeGetBusinessHubContext === "function"
					? window.retailedgeGetBusinessHubContext()
					: callMethod("retailedge.edgesuite_ui.get_retailedge_business_hub_context");
				const [context, navigation] = await Promise.all([
					callMethod("retailedge.sales_reporting.get_sales_reporting_context"),
					navigationPromise,
				]);
				this.filters = {
					...this.filters,
					...(context.default_filters || {}),
					segment: "All",
				};
				this.smartDateReference = context.default_filters?.to_date || this.filters.to_date || "";
				this.syncSmartDateFromFilters();
				this.tenantName = context.tenant_name || this.filters.company || "";
				this.branchName = context.branch_name || this.filters.branch || "";
				this.userName = context.user_name || "";
				this.companyCurrency = context.company_currency || "";
				this.menuItems = this.mapNavigationGroups(navigation.navigation_groups || []);
				this.canUseNativeDesk = Boolean(navigation.access?.can_use_native_desk);
				if (this.filters.company) await this.fetchData();
			} catch (error) {
				this.error = errorMessage(error, "Failed to load Customer & Sales Intelligence controls.");
			} finally {
				this.metadataLoading = false;
			}
		},
		syncSmartDateFromFilters() {
			if (!this.filters.from_date || !this.filters.to_date) { this.smartDate = {}; return; }
			this.smartDate = {
				expression: "custom",
				from_date: this.filters.from_date,
				to_date: this.filters.to_date,
				label: this.filters.from_date === this.filters.to_date ? this.filters.from_date : `${this.filters.from_date} – ${this.filters.to_date}`,
			};
		},
		onSmartDateResolved(value) {
			if (!value?.from_date || !value?.to_date) return;
			this.smartDate = { ...value };
			this.filters.from_date = value.from_date;
			this.filters.to_date = value.to_date;
			this.filters.customer = "";
			this.customerLabel = "";
			this.currentPage = 1;
		},
		mapNavigationGroups(groups) {
			return (groups || []).map((group) => ({
				...group,
				items: (group.items || []).map((item) => ({ ...item, route: this.routeForItem(item) })),
			}));
		},
		routeForItem(item) {
			if (item.target_type === "Page") return `/app/${item.target}`;
			if (item.target_type === "Report") return `/app/query-report/${encodeURIComponent(item.target)}`;
			if (item.target_type === "DocType") return `/app/${String(item.target || "").toLowerCase().replace(/\s+/g, "-")}`;
			return item.target || "";
		},
		handleNavigation(route) {
			const item = this.menuItems.flatMap((group) => group.items || []).find((candidate) => candidate.route === route);
			if (!item) return;
			if (["DocType", "Report"].includes(item.target_type) && !this.canUseNativeDesk) return;
			if (item.target_type === "Page") frappe.set_route(item.target);
			else if (item.target_type === "Report" || item.target_type === "DocType") window.open(route, "_blank", "noopener,noreferrer");
			else if (item.target_type === "URL" && item.target) window.open(item.target, "_blank", "noopener,noreferrer");
		},
		async searchOptions(kind, txt) {
			const result = await callMethod("retailedge.sales_reporting.search_sales_reporting_options", {
				kind,
				txt,
				company: this.filters.company,
				branch: this.filters.branch,
				from_date: this.filters.from_date,
				to_date: this.filters.to_date,
			});
			return Array.isArray(result) ? result : [];
		},
		companySearch(txt) { return this.searchOptions("company", txt); },
		branchSearch(txt) { return this.searchOptions("branch", txt); },
		customerSearch(txt) { return this.searchOptions("customer", txt); },
		onCompanySelected(option) {
			this.filters.company = option?.value || "";
			this.filters.branch = "";
			this.filters.customer = "";
			this.customerLabel = "";
		},
		onBranchSelected(option) {
			this.filters.branch = option?.value || "";
			this.filters.customer = "";
			this.customerLabel = "";
		},
		clearBranch() { this.filters.branch = ""; },
		onCustomerSelected(option) {
			this.filters.customer = option?.value || "";
			this.customerLabel = option?.label || option?.value || "";
		},
		clearCustomer() {
			this.filters.customer = "";
			this.customerLabel = "";
		},
		async applyFilters() {
			this.currentPage = 1;
			await this.fetchData();
		},
		handleSortChange(sort) { if (!this.appliedFilters.company) return; this.reportSort = sort || null; this.currentPage = 1; return this.fetchData(true); },
		async fetchData(useApplied = false) {
			const filters = { ...(useApplied === true ? this.appliedFilters : this.filters) };
			if (!filters.company) return;
			const request = ++this.requestSequence;
			this.loading = true;
			this.error = "";
			try {
				const result = await callMethod(this.pageMethod, {
					filters,
					page: this.currentPage,
					page_size: this.filters.page_size,
					sort: this.reportSort,
				});
				if (request !== this.requestSequence) return;
				this.appliedFilters = filters;
				this.reportSort = result.sort || null;
				this.rows = result.rows || [];
				this.columns = result.columns || [];
				this.summary = result.summary || [];
				this.pagination = result.pagination || {};
				this.scope = result.scope || {};
				this.metadata = result.metadata || {};
				this.companyCurrency = result.company_currency || this.companyCurrency;
				this.showProfitability = Boolean(Number(result.show_profitability));
			} catch (error) {
				if (request !== this.requestSequence) return;
				this.rows = []; this.columns = []; this.summary = []; this.scope = {}; this.metadata = {}; this.appliedFilters = {}; this.pagination = {};
				this.error = errorMessage(error, "Failed to load Customer & Sales Intelligence.");
			} finally {
				if (request === this.requestSequence) this.loading = false;
			}
		},
		async goToPage(page) {
			this.currentPage = Number(page) || 1;
			await this.fetchData(true);
		},
		async setPageSize(pageSize) {
			this.filters.page_size = Number(pageSize) || 50;
			this.currentPage = 1;
			await this.fetchData(true);
		},
		async loadExportDataset() {
			return callMethod(this.exportMethod, { filters: { ...this.appliedFilters }, sort: this.reportSort });
		},
		openReportCell({ column, row }) {
			if (this.loading || !this.appliedFilters.company || column?.fieldname !== "customer" || !row?.customer) return;
			frappe.route_options = {
				customer: row.customer,
				customer_name: row.customer_name || row.customer,
				company: this.scope.company || this.appliedFilters.company,
				branch: this.scope.branch ?? this.appliedFilters.branch,
				from_date: this.scope.from_date || this.appliedFilters.from_date,
				to_date: this.scope.to_date || this.appliedFilters.to_date,
			};
			frappe.set_route("customer-360");
		},
		formatCell(value, column) {
			if (value === null || value === undefined || value === "") return "—";
			const fieldtype = column?.fieldtype || column?.type;
			if (fieldtype === "Currency") return format_currency(Number(value || 0), this.companyCurrency || undefined);
			if (fieldtype === "Percent") return `${Number(value || 0).toFixed(1)}%`;
			if (fieldtype === "Int") return String(Number(value || 0));
			return String(value);
		},
	},
};
</script>

<style scoped>
.customer-sales-intelligence-fallback {
	display: grid;
	gap: 0.5rem;
	padding: 1.5rem;
}
.customer-intelligence-filter-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
	gap: 0.85rem;
	align-items: end;
	flex: 1 1 100%;
	min-width: 0;
	width: 100%;
}
.customer-period-filter {
	min-width: 0;
	width: 100%;
}
.edge-field {
	display: grid;
	gap: 0.35rem;
}
.edge-field-label {
	font-size: 0.78rem;
	font-weight: 600;
}
.edge-input {
	width: 100%;
	min-height: 38px;
	border: 1px solid var(--border-color, #dfe3e8);
	border-radius: 8px;
	padding: 0.45rem 0.65rem;
	background: var(--control-bg, transparent);
	color: inherit;
}
.filter-action {
	display: flex;
	align-items: end;
}
.edge-primary-button {
	width: 100%;
	min-height: 38px;
	border: 0;
	border-radius: 8px;
	padding: 0.5rem 0.9rem;
	font-weight: 600;
	background: var(--primary, #171717);
	color: var(--primary-foreground, #fff);
}
.edge-primary-button:disabled {
	opacity: 0.55;
	cursor: not-allowed;
}
</style>