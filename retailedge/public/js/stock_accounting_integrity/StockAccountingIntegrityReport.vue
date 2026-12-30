<template>
	<div v-if="!edgeUIValid" class="integrity-fallback">
		<strong>Stock & Accounting Integrity could not start.</strong>
		<span>Required interface components are unavailable. Refresh the page or contact your administrator.</span>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		title="Stock & Accounting Integrity"
		:tenantName="tenantName || filters.company"
		branchName="Company-wide"
		:userName="userName"
		:menuItems="menuItems"
		activeRoute="/app/stock-accounting-integrity"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<EdgeReportShell
			title="Stock & Accounting Integrity"
			eyebrow="Accounting Control"
			subtitle="Read-only stock-versus-accounting exceptions. Values and mismatch logic come from the Stock and Account Value Comparison report."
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
			:emptyTitle="hasRun ? 'No stock/accounting mismatches' : 'Choose a review scope'"
			:emptyDescription="hasRun ? 'No stock-versus-accounting exceptions were returned for this Company, Stock Account, and date range.' : 'Review the Company, optional Stock Account, and period, then choose Apply / Refresh. This control does not run automatically.'"
			loadingMessage="Checking stock and accounting integrity…"
			@retry="fetchData"
			@page-change="goToPage"
			@page-size-change="setPageSize"
			@sort-change="handleSortChange"
			@cell-click="openReportCell"
		>
			<template #actions>
				<div class="integrity-actions">
					<button
						v-if="canOpenNativeReport"
						class="edge-secondary-button"
						type="button"
						:disabled="!canUseNativeDesk"
						:title="canUseNativeDesk ? 'Open Stock and Account Value Comparison' : 'Advanced report access is required'"
						@click="openNativeReport"
					>
						{{ canUseNativeDesk ? "Open Advanced Report" : "Advanced Report Unavailable" }}
					</button>
					<EdgeExportMenu
						v-if="rows.length && !loading && !metadataLoading"
						:dataset="exportDataset"
						:loadDataset="loadExportDataset"
					/>
				</div>
			</template>

			<template #filters>
				<div class="integrity-filter-grid">
					<EdgeLinkField
						v-model="filters.company"
						label="Company"
						required
						placeholder="Search company"
						:searcher="companySearch"
						@select="onCompanySelected"
					/>
					<EdgeLinkField
						v-model="filters.account"
						:selectedLabel="accountLabel"
						label="Stock Account"
						placeholder="All stock accounts"
						:searcher="accountSearch"
						@select="onAccountSelected"
						@clear="clearAccount"
					/>
					<EdgeSmartDateRange
						v-model="smartDate"
						class="integrity-period-filter"
						label="Period"
						placeholder="e.g. last 30 days, May to June 2026, YTD"
						:referenceDate="smartDateReference || null"
						dateOrder="DMY"
						@update:modelValue="onSmartDateModelChange"
						@resolved="onSmartDateResolved"
					/>
					<div class="filter-action">
						<button
							class="edge-primary-button"
							type="button"
							:disabled="loading || !filters.company || !filters.from_date || !filters.as_on_date"
							@click="applyFilters"
						>
							{{ loading ? "Checking…" : "Apply / Refresh" }}
						</button>
					</div>
				</div>
			</template>

			<template #resultMeta>
				<span>Company-wide accounting control · no Branch allocation</span>
				<span v-if="scope.account">Stock Account: {{ scope.account }}</span>
				<span v-if="scope.from_date && scope.as_on_date">{{ formatDate(scope.from_date) }} to {{ formatDate(scope.as_on_date) }}</span>
				<span v-if="scan.mismatch_rows !== undefined">{{ scan.mismatch_rows }} exception row{{ scan.mismatch_rows === 1 ? "" : "s" }}</span>
				<span v-if="companyCurrency">Amounts in {{ companyCurrency }}</span>
				<span>Read-only review: corrections and reposting remain in authorised accounting workflows.</span>
			</template>
		</EdgeReportShell>
	</EdgeAppShell>
</template>

<script>
const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeReportShell", "EdgeLinkField", "EdgeExportMenu", "EdgeSmartDateRange"];
const REPORT_PRODUCT = "RetailEdge";
const REPORT_KEY = "stock-accounting-integrity";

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
	name: "StockAccountingIntegrityReport",
	components: Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, runtimeComponents()[name]])),
	data() {
		return {
			edgeUIValid: true,
			missingComponents: [],
			metadataLoading: true,
			loading: false,
			loadToken: 0,
			hasRun: false,
			error: "",
			rows: [],
			columns: [],
			summary: [], reportSort: null, appliedFilters: {},
			pagination: {},
			scan: {},
			scope: {},
			menuItems: [],
			tenantName: "",
			userName: "",
			companyCurrency: "",
			accountLabel: "",
			nativeReportName: "Stock and Account Value Comparison",
			canOpenNativeReport: false,
			canUseNativeDesk: false,
			smartDate: {},
			smartDateReference: "",
			filters: {
				company: "",
				account: "",
				from_date: "",
				as_on_date: "",
				page_size: 50,
			},
			currentPage: 1,
		};
	},
	computed: {
		reportProvider() {
			return window.EdgeSuiteReports?.getProvider?.(REPORT_PRODUCT, REPORT_KEY)
				|| window.EdgeSuiteUI?.reports?.getProvider?.(REPORT_PRODUCT, REPORT_KEY)
				|| null;
		},
		reportColumns() {
			return (this.columns || []).map((column) => ({
				...column,
				fieldtype: column.fieldtype || column.type || "Data",
				clickable: this.canUseNativeDesk && ["name", "voucher_no"].includes(column.fieldname),
			}));
		},
		exportDataset() {
			return {
				title: "Stock & Accounting Integrity",
				filename: `ProcessEdge Retail Stock Accounting Integrity ${this.appliedFilters.company || ""}`.trim(),
				columns: this.columns,
				rows: this.rows,
				filters: this.exportFilters,
				summary: this.summary,
				metadata: this.exportMetadata,
			};
		},
		exportFilters() {
			return [
				{ label: "Company", value: this.appliedFilters.company },
				{ label: "Stock Account", value: this.appliedFilters.account },
				{ label: "From Date", value: this.appliedFilters.from_date },
				{ label: "As On Date", value: this.appliedFilters.as_on_date },
			].filter((entry) => entry.value);
		},
		exportMetadata() {
			return [
				{ label: "Source", value: "Stock and Account Value Comparison" },
				{ label: "Scope", value: "Company-wide accounting control" },
				{ label: "Correction Mode", value: "Read-only here" },
			].concat(this.companyCurrency ? [{ label: "Company Currency", value: this.companyCurrency }] : []);
		},
	},
	created() {
		const components = runtimeComponents();
		this.missingComponents = REQUIRED_COMPONENTS.filter((name) => !components[name]);
		this.edgeUIValid = this.missingComponents.length === 0;
	},
	mounted() {
		this.fetchMetadata();
	},
	methods: {
		formatDate(value, fallback = "—") { if (!value) return fallback; try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } },
		syncSmartDateFromFilters() {
			if (!this.filters.from_date || !this.filters.as_on_date) { this.smartDate = {}; return; }
			this.smartDate = {
				expression: "custom",
				from_date: this.filters.from_date,
				to_date: this.filters.as_on_date,
				label: this.filters.from_date === this.filters.as_on_date ? this.filters.from_date : `${this.filters.from_date} – ${this.filters.as_on_date}`,
			};
		},
		onSmartDateModelChange(value) {
			this.smartDate = value && typeof value === "object" ? { ...value } : {};
			if (value?.from_date && value?.to_date) return;
			this.filters.from_date = "";
			this.filters.as_on_date = "";
			this.resetReviewResults();
		},
		onSmartDateResolved(value) {
			if (!value?.from_date || !value?.to_date) {
				this.onSmartDateModelChange(value);
				return;
			}
			this.smartDate = { ...value };
			this.filters.from_date = value.from_date;
			this.filters.as_on_date = value.to_date;
			this.resetReviewResults();
		},
		async fetchMetadata() {
			this.metadataLoading = true;
			this.error = "";
			try {
				const navigationPromise = typeof window.retailedgeGetBusinessHubContext === "function"
					? window.retailedgeGetBusinessHubContext()
					: callMethod("retailedge.edgesuite_ui.get_retailedge_business_hub_context");
				const [context, navigation] = await Promise.all([
					callMethod("retailedge.stock_accounting_integrity.get_stock_accounting_integrity_context"),
					navigationPromise,
				]);
				this.filters = { ...this.filters, ...(context.default_filters || {}) };
				this.smartDateReference = context.default_filters?.as_on_date || this.filters.as_on_date || "";
				this.syncSmartDateFromFilters();
				this.tenantName = context.tenant_name || this.filters.company || "";
				this.userName = context.user_name || "";
				this.companyCurrency = context.company_currency || "";
				this.nativeReportName = context.native_report_name || this.nativeReportName;
				this.canOpenNativeReport = Boolean(Number(context.can_open_native_report));
				this.canUseNativeDesk = Boolean(navigation.access?.can_use_native_desk);
				this.menuItems = this.mapNavigationGroups(navigation.navigation_groups || []);
			} catch (error) {
				this.error = errorMessage(error, "Failed to load Stock & Accounting Integrity controls.");
			} finally {
				this.metadataLoading = false;
			}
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
			if ((item.target_type === "Report" || item.target_type === "DocType") && !this.canUseNativeDesk) return;
			if (item.target_type === "Page") frappe.set_route(item.target);
			else if (item.target_type === "Report") frappe.set_route("query-report", item.target);
			else if (item.target_type === "DocType") frappe.set_route("List", item.target);
			else if (item.target_type === "URL" && item.target) window.location.assign(item.target);
		},
		async searchOptions(kind, txt) {
			const result = await callMethod("retailedge.stock_accounting_integrity.search_stock_accounting_integrity_options", {
				kind,
				txt,
				company: this.filters.company,
			});
			return Array.isArray(result) ? result : [];
		},
		companySearch(txt) {
			return this.searchOptions("company", txt);
		},
		accountSearch(txt) {
			if (!this.filters.company) return [];
			return this.searchOptions("account", txt);
		},
		onCompanySelected(option) {
			this.filters.company = option.value;
			this.filters.account = "";
			this.accountLabel = "";
			this.tenantName = option.label || option.value;
			this.resetReviewResults();
		},
		onAccountSelected(option) {
			this.filters.account = option.value;
			this.accountLabel = option.label || option.value;
			this.resetReviewResults();
		},
		clearAccount() {
			this.filters.account = "";
			this.accountLabel = "";
			this.resetReviewResults();
		},
		resetReviewResults() {
			this.loadToken += 1;
			this.loading = false;
			this.hasRun = false;
			this.rows = [];
			this.columns = [];
			this.summary = [];
			this.reportSort = null;
			this.pagination = {};
			this.scan = {};
			this.scope = {};
			this.currentPage = 1;
		},
		applyFilters() {
			this.currentPage = 1;
			return this.fetchData();
		},
		providerFilters() {
			const { page_size: _pageSize, ...filters } = this.filters;
			return filters;
		},
		async fetchData(useApplied = false) {
			const filters = useApplied === true ? { ...this.appliedFilters } : this.providerFilters();
			if (!filters.company || !filters.from_date || !filters.as_on_date) return;
			if (!this.reportProvider?.load) {
				this.error = "The Stock & Accounting Integrity reporting service is unavailable.";
				return;
			}
			const requestToken = ++this.loadToken;
			this.hasRun = true;
			this.loading = true;
			this.error = "";
			try {
				const pageSize = Number(this.filters.page_size || 50);
				const start = Math.max(0, (this.currentPage - 1) * pageSize);
				const result = await this.reportProvider.load({
					filters,
					start,
					page_length: pageSize, sort: this.reportSort,
				});
				if (requestToken !== this.loadToken) return;
				this.appliedFilters = filters;
				this.rows = result.rows || [];
				this.columns = result.columns || [];
				this.summary = result.summary || []; this.reportSort = result.sort || null;
				this.scan = result.metadata?.scan || {};
				this.scope = result.metadata?.scope || {};
				this.companyCurrency = result.metadata?.company_currency || this.companyCurrency;
				this.nativeReportName = result.metadata?.native_report_name || this.nativeReportName;
				const totalRows = Number(result.total || this.rows.length);
				const totalPages = Math.max(1, Math.ceil(totalRows / pageSize));
				if (this.currentPage > totalPages) this.currentPage = totalPages;
				this.pagination = {
					page: this.currentPage,
					page_size: pageSize,
					total_rows: totalRows,
					total_pages: totalPages,
					has_previous: this.currentPage > 1,
					has_next: this.currentPage < totalPages,
				};
			} catch (error) {
				if (requestToken !== this.loadToken) return;
				this.appliedFilters = {};
				this.rows = [];
				this.columns = [];
				this.summary = [];
				this.pagination = {};
				this.error = errorMessage(error, "Stock & Accounting Integrity failed to load.");
			} finally {
				if (requestToken === this.loadToken) this.loading = false;
			}
		},
		async loadExportDataset() {
			const result = this.reportProvider?.export
				? await this.reportProvider.export({ filters: { ...this.appliedFilters }, sort: this.reportSort })
				: {};
			return {
				columns: result.columns || this.columns,
				rows: result.rows || [],
				summary: result.summary || this.summary,
				metadata: [
					{ label: "Source", value: "Stock and Account Value Comparison" },
					{ label: "Scope", value: "Company-wide accounting control" },
					{ label: "Correction Mode", value: "Read-only here" },
				].concat(result.company_currency ? [{ label: "Company Currency", value: result.company_currency }] : []),
			};
		},
		handleSortChange(sort) { this.reportSort = sort || null; this.currentPage = 1; return this.fetchData(true); },
		goToPage(page) {
			const next = Math.max(1, Number(page || 1));
			if (next === Number(this.pagination?.page || this.currentPage)) return;
			this.currentPage = next;
			this.fetchData(true);
		},
		setPageSize(pageSize) {
			this.filters.page_size = Number(pageSize || 50);
			this.currentPage = 1;
			this.fetchData(true);
		},
		openReportCell(payload) {
			if (!this.canUseNativeDesk) return;
			if (payload?.column?.fieldname === "voucher_no" && payload?.row?.voucher_type && payload.value) {
				frappe.set_route("Form", payload.row.voucher_type, payload.value);
				return;
			}
			if (payload?.column?.fieldname === "name" && payload?.row?.ledger_type && payload.value) {
				frappe.set_route("Form", payload.row.ledger_type, payload.value);
			}
		},
		openNativeReport() {
			if (!this.canUseNativeDesk || !this.canOpenNativeReport || !this.nativeReportName) return;
			frappe.route_options = {
				company: this.filters.company,
				account: this.filters.account || undefined,
				from_date: this.filters.from_date,
				as_on_date: this.filters.as_on_date,
			};
			frappe.set_route("query-report", this.nativeReportName);
		},
		rowKey(row, index) {
			return `${row.ledger_type || "ledger"}:${row.name || row.voucher_no || index}`;
		},
		formatCell(value, column) {
			return this.formatValue(value, column.fieldtype, column.options || this.companyCurrency);
		},
		formatValue(value, fieldtype, currency) {
			if (value === null || value === undefined || value === "") return "—";
			if (fieldtype === "Date") {
				try { return frappe.datetime.str_to_user(value); }
				catch (_error) { return value; }
			}
			if (fieldtype === "Currency") {
				try { return window.retailedge.formatPlainValue(value, { fieldtype: "Currency", options: currency || this.companyCurrency }); }
				catch (_error) { return Number(value || 0).toLocaleString(); }
			}
			try { return window.retailedge.formatPlainValue(value, { fieldtype: fieldtype || "Data" }); }
			catch (_error) { return String(value); }
		},
	},
};
</script>

<style scoped>
.integrity-fallback {
	display: grid;
	gap: 8px;
	padding: 24px;
}
.integrity-filter-grid {
	display: grid;
	grid-template-columns: repeat(3, minmax(0, 1fr)) auto;
	gap: 12px;
	align-items: end;
	width: 100%;
}
.integrity-period-filter {
	min-width: 0;
	width: 100%;
}
.integrity-actions {
	display: flex;
	gap: 8px;
	align-items: center;
	flex-wrap: wrap;
}
.edge-field {
	display: flex;
	flex-direction: column;
	gap: 6px;
	min-width: 0;
}
.edge-field-label {
	font-size: 0.78rem;
	font-weight: 600;
	color: var(--edge-text-muted, #667085);
}
.edge-input,
.edge-primary-button,
.edge-secondary-button {
	min-height: 38px;
	border: 1px solid var(--edge-border, #d0d5dd);
	border-radius: var(--edge-radius-md, 8px);
	background: var(--edge-surface, #fff);
	color: var(--edge-text, #101828);
	padding: 8px 10px;
}
.edge-input,
.edge-primary-button {
	width: 100%;
}
.edge-primary-button {
	font-weight: 600;
}
.edge-secondary-button {
	font-weight: 600;
}
@media (max-width: 980px) {
	.integrity-filter-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
	.integrity-filter-grid { grid-template-columns: 1fr; }
	.filter-action button { width: 100%; }
}
</style>