<template>
	<div v-if="!edgeUIValid" class="p-6 text-center">
		<strong>Profitability Intelligence could not start.</strong>
		<div>Required interface components are unavailable. Refresh the page or contact your administrator.</div>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		title="Profitability Intelligence"
		:tenantName="tenantName || filters.company"
		:branchName="filters.branch"
		:userName="userName"
		:menuItems="menuItems"
		activeRoute="/app/profitability-intelligence"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<EdgeDashboardShell
			title="Profitability Intelligence"
			eyebrow="Owner Intelligence"
			subtitle="Gross profit, contribution, period movement and margin leakage from submitted ERPNext sales and recorded item cost."
			:summary="summary"
			:loading="loading || metadataLoading"
			:error="error"
			:exportEnabled="summary.length > 0 && capabilities.can_export"
			:printEnabled="summary.length > 0 && capabilities.can_print"
			:exportBusy="exportBusy"
			:printBusy="printBusy"
			:exportInitialOptions="exportOptions"
			loadingMessage="Calculating profitability…"
			@retry="fetchData"
			@export="handleExport"
			@print="handlePrint"
		>
			<template #filters>
				<div class="profitability-filters">
					<EdgeLinkField
						v-model="filters.company"
						label="Company"
						required
						placeholder="Search company"
						:searcher="companySearch"
						@select="onCompanySelected"
					/>
					<EdgeLinkField
						v-model="filters.branch"
						label="Branch"
						placeholder="All permitted branches"
						:searcher="branchSearch"
						@select="onBranchSelected"
						@clear="clearBranch"
					/>
					<EdgeSmartDateRange v-model="smartDate" label="Date Range" :referenceDate="smartDateReference || null" dateOrder="DMY" @resolved="onSmartDateResolved" />
					<button class="edge-button edge-button--primary" type="button" :disabled="loading || !filters.company" @click="fetchData">{{ loading ? "Refreshing…" : "Apply / Refresh" }}</button>
				</div>
			</template>

			<EdgeDashboardGrid minColumnWidth="24rem">
				<EdgeDashboardSection title="Previous Period" :description="comparisonDescription">
					<div class="comparison-grid">
						<div v-for="metric in comparison.metrics || []" :key="metric.key" class="comparison-card">
							<span>{{ metric.label }}</span>
							<strong>{{ formatMetric(metric.current, metric.datatype) }}</strong>
							<small>{{ formatChange(metric) }} vs previous period</small>
						</div>
					</div>
				</EdgeDashboardSection>

				<EdgeDashboardSection title="ERPNext Accounting Reconciliation" :description="reconciliationDescription">
					<div v-if="reconciliation.available" class="comparison-grid">
						<div class="comparison-card"><span>Transactional Gross Profit</span><strong>{{ money(reconciliation.transaction_gross_profit) }}</strong><small>Submitted invoice item margin</small></div>
						<div class="comparison-card"><span>ERPNext Accounting Gross Profit</span><strong>{{ money(reconciliation.accounting_gross_profit) }}</strong><small>ERPNext Gross and Net Profit report</small></div>
						<div class="comparison-card"><span>Difference</span><strong>{{ money(reconciliation.difference) }}</strong><small>{{ reconciliation.matches ? "Reconciled within 0.01 currency-unit tolerance" : "Review accounting adjustments and valuation differences" }}</small></div>
					</div>
					<div v-else class="reconciliation-note">{{ reconciliation.reason || "Accounting reconciliation is unavailable for this scope." }}</div>
				</EdgeDashboardSection>

				<EdgeDashboardSection title="Top Profit Contributors" description="Items ranked by gross-profit contribution in the selected period.">
					<div class="profit-table-wrap">
						<table class="profit-table">
							<thead><tr><th>Item</th><th>Net Sales</th><th>Gross Profit</th><th>Margin</th></tr></thead>
							<tbody>
								<tr v-for="row in topContributors" :key="row.item_code">
									<td><strong>{{ row.item_name || row.item_code }}</strong><small>{{ row.item_code }}</small></td>
									<td>{{ money(row.net_sales) }}</td><td>{{ money(row.gross_profit) }}</td><td>{{ percent(row.gross_margin_percent) }}</td>
								</tr>
								<tr v-if="!topContributors.length"><td colspan="4" class="empty-cell">No profitability rows for this period.</td></tr>
							</tbody>
						</table>
					</div>
				</EdgeDashboardSection>

				<EdgeDashboardSection v-if="filters.focus !== 'missing_cost'" title="Margin Leakage" description="Negative and low-margin items requiring owner review. Evidence opens only for the selected item.">
					<div class="profit-table-wrap">
						<table class="profit-table">
							<thead><tr><th>Item</th><th>Net Sales</th><th>Cost</th><th>Profit</th><th>Margin</th><th></th></tr></thead>
							<tbody>
								<tr v-for="row in marginLeakage" :key="row.item_code">
									<td><strong>{{ row.item_name || row.item_code }}</strong><small>{{ row.item_code }}</small></td>
									<td>{{ money(row.net_sales) }}</td><td>{{ money(row.cost_of_sales) }}</td><td>{{ money(row.gross_profit) }}</td><td>{{ percent(row.gross_margin_percent) }}</td>
									<td><button type="button" class="edge-button edge-button--secondary" :disabled="evidenceBusy === row.item_code" @click="reviewLeakage(row)">{{ evidenceBusy === row.item_code ? "Loading…" : "Review Evidence" }}</button></td>
								</tr>
								<tr v-if="!marginLeakage.length"><td colspan="6" class="empty-cell">No low-margin leakage detected in this period.</td></tr>
							</tbody>
						</table>
					</div>
				</EdgeDashboardSection>

				<EdgeDashboardSection v-if="!['negative_margin', 'low_margin'].includes(filters.focus)" title="Missing Recorded Cost" description="Sold items with positive net sales but no recorded incoming cost. Treat their transactional margin as incomplete until cost is corrected.">
					<div class="profit-table-wrap">
						<table class="profit-table">
							<thead><tr><th>Item</th><th>Net Sales</th><th>Recorded Cost</th><th></th></tr></thead>
							<tbody>
								<tr v-for="row in missingCostRows" :key="row.item_code">
									<td><strong>{{ row.item_name || row.item_code }}</strong><small>{{ row.item_code }}</small></td>
									<td>{{ money(row.net_sales) }}</td><td>{{ money(row.cost_of_sales) }}</td>
									<td><button type="button" class="edge-button edge-button--secondary" :disabled="evidenceBusy === row.item_code" @click="reviewLeakage(row)">{{ evidenceBusy === row.item_code ? "Loading…" : "Review Evidence" }}</button></td>
								</tr>
								<tr v-if="!missingCostRows.length"><td colspan="4" class="empty-cell">No sold items with missing recorded cost were detected.</td></tr>
							</tbody>
						</table>
					</div>
				</EdgeDashboardSection>

				<EdgeDashboardSection v-for="dimension in dimensionSections" :key="dimension.key" :title="dimension.label" :description="dimension.description">
					<div class="profit-table-wrap">
						<table class="profit-table">
							<thead><tr><th>{{ dimension.entityLabel }}</th><th>Net Sales</th><th>Gross Profit</th><th>Margin</th></tr></thead>
							<tbody>
								<tr v-for="row in dimension.rows" :key="row.key">
									<td><strong>{{ row.key }}</strong></td><td>{{ money(row.net_sales) }}</td><td>{{ money(row.gross_profit) }}</td><td>{{ percent(row.gross_margin_percent) }}</td>
								</tr>
								<tr v-if="!dimension.rows.length"><td colspan="4" class="empty-cell">No data for this dimension.</td></tr>
							</tbody>
						</table>
					</div>
				</EdgeDashboardSection>
			</EdgeDashboardGrid>
		</EdgeDashboardShell>
	</EdgeAppShell>
</template>

<script>
import {
	defaultDashboardExportOptions,
	exportDashboard,
	getDashboardCapabilities,
	printDashboard,
} from "../retailedge_dashboard_actions";

const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeDashboardShell", "EdgeDashboardGrid", "EdgeDashboardSection", "EdgeLinkField", "EdgeSmartDateRange"];
const DASHBOARD_KEY = "profitability-intelligence";
function runtimeComponents() { return window.EdgeSuiteUI?.components || {}; }
function callMethod(method, args = {}) { return new Promise((resolve, reject) => frappe.call({ method, args, callback: (response) => resolve(response.message || {}), error: reject })); }
function errorMessage(error, fallback) { return error?.message || error?.exc || error?.exception || fallback; }

export default {
	name: "ProfitabilityIntelligence",
	components: Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, runtimeComponents()[name]])),
	data() {
		return {
			edgeUIValid: true, missingComponents: [], metadataLoading: true, loading: false, error: "",
			exportBusy: false, printBusy: false, evidenceBusy: "",
			capabilities: { can_view: true, can_print: false, can_export: false },
			exportOptions: defaultDashboardExportOptions(),
			summary: [], topContributors: [], marginLeakage: [], missingCostRows: [], dimensions: {}, comparison: {}, reconciliation: {}, menuItems: [], tenantName: "", userName: "", companyCurrency: "", canUseNativeDesk: false,
			smartDate: {}, smartDateReference: "",
			filters: { company: "", branch: "", from_date: "", to_date: "", focus: "" },
		};
	},
	computed: {
		comparisonDescription() {
			if (!this.comparison.previous_from_date) return "Selected period compared with the immediately preceding equal-length period.";
			return `${this.formatDate(this.comparison.previous_from_date)} to ${this.formatDate(this.comparison.previous_to_date)}`;
		},
		reconciliationDescription() {
			if (!this.reconciliation.available) return this.reconciliation.reason || "ERPNext accounting reconciliation is unavailable for this scope.";
			return this.reconciliation.explanation || "Transactional item margin compared with ERPNext accounting gross profit for the same Company and period.";
		},
		dimensionSections() {
			return [
				{ key: "branch", label: "Profitability by Branch", entityLabel: "Branch", description: "Gross-profit contribution by permitted branch.", rows: this.dimensions.branch || [] },
				{ key: "item_group", label: "Profitability by Item Group", entityLabel: "Item Group", description: "Product-category contribution and margin.", rows: this.dimensions.item_group || [] },
				{ key: "customer", label: "Profitability by Customer", entityLabel: "Customer", description: "Customer contribution ranked by gross profit.", rows: this.dimensions.customer || [] },
				{ key: "salesperson", label: "Profitability by Salesperson", entityLabel: "Salesperson", description: "Profit contribution allocated using ERPNext Sales Team percentages.", rows: this.dimensions.salesperson || [] },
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
			this.metadataLoading = true; this.error = "";
			try {
				const navigationPromise = typeof window.retailedgeGetBusinessHubContext === "function" ? window.retailedgeGetBusinessHubContext() : callMethod("retailedge.edgesuite_ui.get_retailedge_business_hub_context");
				const [context, navigation] = await Promise.all([callMethod("retailedge.owner_dashboard.get_owner_dashboard_context"), navigationPromise]);
				this.filters = { ...this.filters, ...(context.default_filters || {}) };
				const hubHandoff = window.retailedgeConsumeBusinessHubRouteOptions?.("profitability-intelligence") || {};
				this.filters = { ...this.filters, ...hubHandoff };
				this.smartDateReference = hubHandoff.to_date || context.default_filters?.to_date || this.filters.to_date || "";
				this.syncSmartDateFromFilters();
				this.tenantName = hubHandoff.company || context.tenant_name || this.filters.company || "";
				this.userName = context.user_name || "";
				this.menuItems = this.mapNavigationGroups(navigation.navigation_groups || []);
				this.canUseNativeDesk = Boolean(navigation.access?.can_use_native_desk);
				if (this.filters.company) await this.fetchData();
			} catch (error) { this.error = errorMessage(error, "Failed to load profitability controls."); }
			finally { this.metadataLoading = false; }
		},
		async fetchData() {
			if (!this.filters.company) return;
			this.loading = true; this.error = "";
			try {
				const [result, capabilities] = await Promise.all([
					callMethod("retailedge.profitability_intelligence.get_profitability_intelligence", { filters: this.filters }),
					getDashboardCapabilities(DASHBOARD_KEY, this.filters),
				]);
				this.summary = result.summary || [];
				this.topContributors = result.top_contributors || [];
				const allRows = result.rows || [];
				const threshold = Number(result.metadata?.low_margin_threshold_percent ?? 10);
				if (this.filters.focus === "negative_margin") {
					this.marginLeakage = allRows.filter((row) => Number(row.net_sales || 0) > 0 && Number(row.gross_profit || 0) < 0).slice(0, 25);
				} else if (this.filters.focus === "low_margin") {
					this.marginLeakage = allRows.filter((row) => Number(row.net_sales || 0) > 0 && Number(row.gross_margin_percent || 0) < threshold).slice(0, 25);
				} else {
					this.marginLeakage = result.margin_leakage || [];
				}
				this.missingCostRows = allRows.filter((row) => row.missing_recorded_cost).slice(0, 25);
				this.dimensions = result.dimensions || {};
				this.comparison = result.comparison || {};
				this.reconciliation = result.reconciliation || {};
				this.companyCurrency = result.company_currency || "";
				this.capabilities = capabilities || this.capabilities;
			} catch (error) {
				this.summary = []; this.topContributors = []; this.marginLeakage = []; this.missingCostRows = []; this.dimensions = {}; this.comparison = {}; this.reconciliation = {};
				this.error = errorMessage(error, "Profitability Intelligence failed to load.");
			} finally { this.loading = false; }
		},
		async searchOptions(kind, txt) {
			const result = await callMethod("retailedge.sales_reporting.search_sales_reporting_options", {
				kind,
				txt: txt || "",
				company: this.filters.company,
				branch: this.filters.branch,
			});
			return Array.isArray(result) ? result : [];
		},
		companySearch(txt) { return this.searchOptions("company", txt); },
		branchSearch(txt) { return this.searchOptions("branch", txt); },
		syncSmartDateFromFilters() {
			if (!this.filters.from_date || !this.filters.to_date) { this.smartDate = {}; return; }
			this.smartDate = { expression: "custom", from_date: this.filters.from_date, to_date: this.filters.to_date, label: this.filters.from_date === this.filters.to_date ? this.filters.from_date : `${this.filters.from_date} – ${this.filters.to_date}` };
		},
		onSmartDateResolved(value) {
			if (!value?.from_date || !value?.to_date) return;
			this.smartDate = { ...value };
			this.filters.from_date = value.from_date;
			this.filters.to_date = value.to_date;
		},
		onCompanySelected(option) {
			this.filters.company = option.value;
			this.filters.branch = "";
			this.tenantName = option.label || option.value;
		},
		onBranchSelected(option) { this.filters.branch = option.value; },
		clearBranch() { this.filters.branch = ""; },
		async handleExport(options) {
			if (!this.capabilities.can_export) return;
			this.exportBusy = true;
			try { await exportDashboard(DASHBOARD_KEY, this.filters, options); }
			catch (error) { frappe.msgprint({ title: __("Profitability Export Failed"), message: errorMessage(error, "Profitability Intelligence could not be exported."), indicator: "red" }); }
			finally { this.exportBusy = false; }
		},
		async handlePrint() {
			if (!this.capabilities.can_print) return;
			this.printBusy = true;
			try { await printDashboard(DASHBOARD_KEY, this.filters); }
			catch (error) { frappe.msgprint({ title: __("Profitability Print Failed"), message: errorMessage(error, "The profitability print view could not be prepared."), indicator: "red" }); }
			finally { this.printBusy = false; }
		},
		async reviewLeakage(row) {
			if (!row?.item_code) return;
			this.evidenceBusy = row.item_code;
			try {
				const evidence = await callMethod("retailedge.profitability_leakage.get_margin_leakage_evidence", { item_code: row.item_code, filters: this.filters });
				this.showEvidenceDialog(evidence);
			} catch (error) { frappe.msgprint({ title: __("Margin Evidence Failed"), message: errorMessage(error, "Margin evidence could not be loaded."), indicator: "red" }); }
			finally { this.evidenceBusy = ""; }
		},
		showEvidenceDialog(evidence) {
			const rows = evidence?.rows || [];
			if (!rows.length) { frappe.msgprint(__("No submitted invoice evidence was found for this item in the selected scope.")); return; }
			const options = rows.map((row) => row.invoice).join("\n");
			const dialog = new frappe.ui.Dialog({
				title: __(`Margin Evidence — ${evidence.item_name || evidence.item_code}`),
				fields: [
					{ fieldtype: "Data", fieldname: "evidence_coverage", label: __("Evidence Coverage"), read_only: 1, default: __("Showing {0} of {1} matching invoices", [rows.length, evidence.matching_invoice_count ?? rows.length]) },
					{ fieldtype: "Select", fieldname: "invoice", label: __("Sales Invoice"), options, default: rows[0].invoice, reqd: 1 },
					{ fieldtype: "Data", fieldname: "customer", label: __("Customer"), read_only: 1 },
					{ fieldtype: "Date", fieldname: "posting_date", label: __("Posting Date"), read_only: 1 },
					{ fieldtype: "Int", fieldname: "line_count", label: __("Matching Item Lines"), read_only: 1 },
					{ fieldtype: "Currency", fieldname: "net_sales", label: __("Net Sales"), read_only: 1 },
					{ fieldtype: "Currency", fieldname: "cost_of_sales", label: __("Recorded Cost"), read_only: 1 },
					{ fieldtype: "Currency", fieldname: "gross_profit", label: __("Transactional Gross Profit"), read_only: 1 },
					{ fieldtype: "Percent", fieldname: "gross_margin_percent", label: __("Transactional Gross Margin"), read_only: 1 },
					{ fieldtype: "Percent", fieldname: "effective_discount_percent", label: __("Effective Discount vs Price List"), read_only: 1 },
					{ fieldtype: "Check", fieldname: "missing_recorded_cost", label: __("Missing Recorded Cost"), read_only: 1 },
				],
				...(this.canUseNativeDesk ? {
					primary_action_label: __("Open Sales Invoice"),
					primary_action: (values) => {
						if (!this.canUseNativeDesk) return;
						const selected = rows.find((candidate) => candidate.invoice === values.invoice);
						if (selected?.route) window.open(selected.route, "_blank", "noopener,noreferrer");
					},
				} : {}),
			});
			const sync = () => {
				const invoice = dialog.get_value("invoice");
				const selected = rows.find((candidate) => candidate.invoice === invoice) || rows[0];
				for (const field of ["customer", "posting_date", "line_count", "net_sales", "cost_of_sales", "gross_profit", "gross_margin_percent", "effective_discount_percent", "missing_recorded_cost"]) dialog.set_value(field, selected[field] ?? "");
			};
			dialog.fields_dict.invoice.df.onchange = sync;
			dialog.show();
			sync();
		},
		mapNavigationGroups(groups) { return (groups || []).map((group) => ({ ...group, items: (group.items || []).map((item) => ({ ...item, route: this.routeForItem(item) })) })); },
		routeForItem(item) { if (item.target_type === "Page") return `/app/${item.target}`; if (item.target_type === "Report") return `/app/query-report/${encodeURIComponent(item.target)}`; if (item.target_type === "DocType") return `/app/${String(item.target || "").toLowerCase().replace(/\s+/g, "-")}`; return item.target || ""; },
		handleNavigation(route) { const item = this.menuItems.flatMap((group) => group.items || []).find((candidate) => candidate.route === route); if (!item) return; if (["DocType", "Report"].includes(item.target_type) && !this.canUseNativeDesk) return; if (item.target_type === "Page") frappe.set_route(item.target); else if (item.target_type === "Report") frappe.set_route("query-report", item.target); else if (item.target_type === "DocType") frappe.set_route("List", item.target); },
		money(value) { try { return window.retailedge.formatPlainValue(value, { fieldtype: "Currency", options: this.companyCurrency }); } catch (_error) { return value ?? "—"; } },
		percent(value) { return `${Number(value || 0).toFixed(1)}%`; },
		formatMetric(value, datatype) { return datatype === "Percent" ? this.percent(value) : this.money(value); },
		formatChange(metric) {
			if (metric.change_percent === null || metric.change_percent === undefined) return "No comparable base";
			const sign = Number(metric.change_percent) > 0 ? "+" : "";
			return `${sign}${Number(metric.change_percent).toFixed(1)}%`;
		},
	},
};
</script>

<style scoped>
.profitability-filters { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; align-items: end; }
.comparison-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.comparison-card { display: grid; gap: 4px; padding: 12px; border: 1px solid var(--edge-border); border-radius: 8px; background: var(--edge-surface); }
.comparison-card span, .comparison-card small, .reconciliation-note { color: var(--edge-text-muted); }
.profit-table-wrap { overflow-x: auto; }
.profit-table { width: 100%; border-collapse: collapse; min-width: 700px; }
.profit-table th, .profit-table td { padding: 10px 12px; border-bottom: 1px solid var(--edge-border); text-align: right; vertical-align: top; }
.profit-table th:first-child, .profit-table td:first-child { text-align: left; }
.profit-table td small { display: block; color: var(--edge-text-muted); margin-top: 2px; }
.empty-cell { color: var(--edge-text-muted); text-align: center !important; padding: 18px !important; }
@media (max-width: 900px) { .profitability-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 720px) { .profitability-filters, .comparison-grid { grid-template-columns: 1fr; } }
</style>