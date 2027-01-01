<template>
	<div v-if="!edgeUIValid" class="planning-fallback">
		<strong>Forecasting & Planning could not start.</strong>
		<span>Required interface components are unavailable. Refresh the page or contact your administrator.</span>
	</div>
	<EdgeAppShell
		v-else
		product="RetailEdge"
		title="Forecasting & Planning"
		:tenantName="tenantName"
		:branchName="branchName || filters.branch"
		:userName="userName"
		:menuItems="menuItems"
		activeRoute="/app/forecasting-planning"
		:hideNativeSidebar="true"
		@navigate="handleNavigation"
	>
		<div class="planning-page">
			<header class="planning-header">
				<div>
					<h2>Forecasting & Planning</h2>
					<p class="muted">Posted accounting and stock records remain the source of truth. Forecast and Plan are analytical only and do not create transactions.</p>
				</div>
				<div class="header-actions">
					<button
						class="edge-button"
						type="button"
						v-if="canUseNativeDesk && canCreateScenario"
						@click="newScenario"
						:disabled="!canSaveScenario"
						title="Save the applied assumptions as a Planning Scenario"
					>Advanced: Save Scenario</button>
					<EdgeExportMenu v-if="hasAppliedPlan" :dataset="exportDataset" :loadDataset="loadExportDataset" @export-error="onExportError" />
				</div>
			</header>

			<section class="panel">
				<div class="filter-grid">
					<EdgeLinkField :modelValue="filters.company" label="Company" required placeholder="Search company" :searcher="companySearch" :disabled="metadataLoading" @update:modelValue="changeCompany" />
					<EdgeLinkField :key="filters.company" :modelValue="filters.branch" label="Branch" placeholder="Company-wide (if permitted)" :searcher="branchSearch" :disabled="metadataLoading || !filters.company" @update:modelValue="changeBranch" />
					<EdgeLinkField :key="`scenario-${filters.company}-${filters.branch}`" :modelValue="scenarioName" :selectedLabel="scenarioLabel" label="Planning Scenario" placeholder="Load saved scenario" :searcher="scenarioSearch" :disabled="metadataLoading || !filters.company" @select="onScenarioSelected" @clear="clearScenario" />
				</div>
				<EdgeDocumentForm :schema="assumptionSchema" :modelValue="filters" :readonly="metadataLoading" @update:modelValue="updateAssumptions" />
				<div class="filter-action"><button class="edge-button primary" type="button" @click="fetchData" :disabled="metadataLoading || loading || scenarioLoading || !filters.company">{{ loading ? "Loading…" : "Apply Plan" }}</button></div>
				<p v-if="hasAppliedPlan && hasUnappliedChanges" class="muted" role="status">Changes have not been applied. The results and download still use the applied plan below. Apply Plan to update them.</p>
				<p v-if="exportError" class="muted" role="alert">{{ exportError }}</p>
			</section>

			<EdgeErrorState v-if="metadataError" title="Forecasting & Planning could not start" :message="metadataError" @retry="bootstrap" />
			<EdgeLoadingState v-else-if="metadataLoading" message="Loading Forecasting & Planning controls…" :skeleton="true" />
			<EdgeLoadingState v-else-if="scenarioLoading" message="Loading saved scenario…" :skeleton="true" />
			<EdgeErrorState v-else-if="scenarioError" title="Planning Scenario could not load" :message="scenarioError" @retry="retryScenario" />
			<EdgeErrorState v-else-if="dataError" title="Forecasting & Planning could not load" :message="dataError" @retry="fetchData" />
			<EdgeLoadingState v-else-if="loading" message="Building forecast and plan…" :skeleton="true" />
			<EdgeEmptyState v-else-if="!filters.company" title="Select a company" description="Choose a company to build a forecast and operating plan." />

			<EdgeEmptyState v-else-if="!hasAppliedPlan" title="Apply your plan" description="Select the planning date and assumptions, then Apply Plan." />

			<template v-else>
				<section v-if="summary.length" class="metric-grid">
					<div v-for="card in summary" :key="card.key || card.label" class="metric-card"><span>{{ card.label }}</span><strong>{{ formatCard(card) }}</strong></div>
				</section>

				<section class="panel monthly-panel">
					<h3>Monthly planning view</h3>
					<p class="muted">{{ scopeLabel }} · {{ assumptionLabel }}</p>
					<div class="monthly-filter">
						<EdgeDropdown :modelValue="planningArea" :options="planningAreaOptions" label="Area" @update:modelValue="planningArea = $event" />
						<span v-if="planningArea !== 'all'" class="muted">Downloads include all areas in the applied plan.</span>
					</div>
					<div v-if="!monthlySections.length" class="empty">No planning rows are available for this selection.</div>
					<div v-else class="table-wrap monthly-table-wrap" tabindex="0" role="region" aria-label="Monthly planning table">
						<table>
							<thead><tr><th scope="col">Month</th><th scope="col">Area</th><th scope="col" class="num">Actual</th><th scope="col" class="num">Forecast</th><th scope="col" class="num">Plan</th><th scope="col" class="num">Plan vs Forecast</th></tr></thead>
							<tbody v-for="section in monthlySections" :key="section.label">
								<tr class="period-band"><th scope="rowgroup" colspan="6">{{ section.label }}</th></tr>
								<tr v-for="row in section.rows" :key="`${row.period_start}-${row.domain}-${row.row_type}`">
									<td class="period">{{ formatMonth(row.period_start) }}</td><td>{{ row.domain }}</td><td class="num">{{ money(row.actual) }}</td><td class="num">{{ money(row.forecast) }}</td><td class="num">{{ money(row.plan) }}</td><td class="num">{{ money(row.variance) }}</td>
								</tr>
							</tbody>
						</table>
					</div>
				</section>

				<section v-if="domainWarnings.length" class="panel">
					<div class="panel-heading">
						<div><p class="eyebrow">Availability</p><h3>Planning setup & availability</h3></div>
						<span class="muted">Unavailable areas stay separate so the rest of the plan can still be used safely.</span>
					</div>
					<div class="warning-grid">
						<div v-for="item in domainWarnings" :key="item.key" class="warning-card">
							<strong>{{ item.title }}</strong>
							<span>{{ item.reason }}</span>
							<small v-if="item.guidance">{{ item.guidance }}</small>
						</div>
					</div>
				</section>

				<section class="panel">
					<div class="panel-heading"><div><p class="eyebrow">Cash Planning</p><h3>Known due commitments</h3></div><span class="muted">Amounts due are shown separately from projected cash movement. On-time payment is not assumed.</span></div>
					<div v-if="cashCommitmentReason" class="empty">{{ cashCommitmentReason }}</div>
					<div v-else-if="cashCommitments.length" class="table-wrap"><table><thead><tr><th>Month</th><th class="num">Receivables Due</th><th class="num">Payables Due</th><th class="num">Net Known Due</th></tr></thead><tbody><tr v-for="row in cashCommitments" :key="row.period_start"><td class="period">{{ formatMonth(row.period_start) }}</td><td class="num">{{ money(row.receivables_due) }}</td><td class="num">{{ money(row.payables_due) }}</td><td class="num">{{ money(row.net_known_due) }}</td></tr></tbody></table></div>
					<div v-else class="empty">No known due commitments fall inside this forecast horizon.</div>
				</section>

				<section class="panel">
					<div class="panel-heading"><div><p class="eyebrow">Budget Governance</p><h3>Budget reference</h3></div><span class="muted">Planning uses existing submitted budgets; missing budget comparison does not block the rest of the forecast.</span></div>
					<div v-if="budgetReason" class="setup-message">
						<strong>Budget comparison unavailable</strong>
						<span>{{ budgetReason }}</span>
						<small>{{ budgetGuidance }}</small>
						<div v-if="budgetAction" class="setup-actions">
							<button class="edge-button" type="button" @click="handleBudgetAction">{{ budgetAction.label }}</button>
						</div>
					</div>
					<div v-else class="metric-grid compact"><div v-for="card in budgetSummary" :key="card.key || card.label" class="metric-card"><span>{{ card.label }}</span><strong>{{ formatCard(card) }}</strong></div></div>
				</section>

				<section class="panel inventory-panel">
					<div class="panel-heading"><div><p class="eyebrow">Inventory Planning</p><h3>Cumulative demand vs projected stock</h3></div><span class="muted" v-if="domains.inventory?.metadata?.lookback_days">Based on {{ domains.inventory.metadata.lookback_days }} days of stock demand. No stock requests are created.</span></div>
					<div v-if="inventoryReason" class="empty">{{ inventoryReason }}</div>
					<template v-else-if="inventoryRows.length">
						<div class="filter-grid">
							<EdgeLinkField :modelValue="inventoryItem" :options="inventoryItemOptions" label="Find item" placeholder="Search item name or code" @update:modelValue="filterInventoryItem" />
							<EdgeDropdown :modelValue="inventoryRisk" :options="inventoryRiskOptions" label="Coverage" @update:modelValue="filterInventoryRisk" />
						</div>
						<div class="inventory-navigation" role="group" aria-label="Inventory coverage pages">
							<span role="status">{{ filteredInventoryRows.length ? inventoryStart + 1 : 0 }}–{{ Math.min(inventoryStart + inventoryPageSize, filteredInventoryRows.length) }} of {{ filteredInventoryRows.length }} item-month records</span>
							<button class="edge-button" type="button" :disabled="inventoryPage <= 1" @click="inventoryPage--">Previous</button>
							<button class="edge-button" type="button" :disabled="inventoryStart + inventoryPageSize >= filteredInventoryRows.length" @click="inventoryPage++">Next</button>
						</div>
						<EdgeDataTable :columns="inventoryColumns" :rows="inventoryPageRows" rowKey="row_key" compact emptyTitle="No matching coverage records" emptyDescription="Change the item or coverage filter." />
						<p class="muted" v-if="inventoryItem || inventoryRisk !== 'all'">Downloads include all records in the applied plan.</p>
					</template>
					<div v-else class="empty">No observed inventory demand is available for this scope.</div>
				</section>

				<section v-if="scenarioName" class="panel">
					<div class="panel-heading"><div><p class="eyebrow">Forecast vs Actual</p><h3>{{ scenarioLabel || scenarioName }}</h3></div><button v-if="canUseNativeDesk" class="edge-button" type="button" @click="openScenario">Advanced: Open Scenario</button></div>
					<p class="muted">Compared with the forecast and plan saved in this scenario, not the recalculated monthly view above.</p>
					<EdgeLoadingState v-if="performanceLoading" message="Loading scenario performance…" :skeleton="true" />
					<EdgeErrorState v-else-if="performanceError" title="Scenario performance could not load" :message="performanceError" @retry="fetchPerformance" />
					<EdgeEmptyState v-else-if="!performanceRows.length" title="No completed scenario periods" description="No forecast months in this scenario have completed actuals yet." />
					<template v-else><div class="metric-grid compact"><div v-for="card in performanceSummary" :key="card.key || card.label" class="metric-card"><span>{{ card.label }}</span><strong>{{ formatCard(card) }}</strong></div></div><div class="table-wrap"><table><thead><tr><th>Month</th><th>Area</th><th class="num">Forecast</th><th class="num">Plan</th><th class="num">Actual</th><th class="num">Forecast Accuracy</th><th class="num">Plan Accuracy</th></tr></thead><tbody><tr v-for="row in performanceRows" :key="`${row.period_start}-${row.domain}`"><td class="period">{{ formatMonth(row.period_start) }}</td><td>{{ row.domain }}</td><td class="num">{{ money(row.forecast) }}</td><td class="num">{{ money(row.plan) }}</td><td class="num">{{ money(row.actual) }}</td><td class="num">{{ percent(row.forecast_accuracy_percent) }}</td><td class="num">{{ percent(row.plan_accuracy_percent) }}</td></tr></tbody></table></div></template>
				</section>
			</template>
		</div>
	</EdgeAppShell>
</template>

<script>
const REQUIRED_COMPONENTS = ["EdgeAppShell", "EdgeLinkField", "EdgeDropdown", "EdgeDocumentForm", "EdgeDataTable", "EdgeExportMenu", "EdgeLoadingState", "EdgeErrorState", "EdgeEmptyState"];
const FILTER_LABELS = { company: "Company", branch: "Branch", as_of_date: "As of Date", history_months: "History Months", forecast_months: "Forecast Months", sales_adjustment_percent: "Sales Adjustment (%)", expense_adjustment_percent: "Expense Adjustment (%)", cash_adjustment_percent: "Cash Adjustment (%)", inventory_safety_percent: "Inventory Safety (%)" };
const filterKeys = Object.keys(FILTER_LABELS);
const sameFilters = (a, b) => filterKeys.every(key => String(a?.[key] ?? "") === String(b?.[key] ?? ""));
function components() { return window.EdgeSuiteUI?.components || {}; }
function call(method, args = {}) { return new Promise((resolve, reject) => frappe.call({ method, args, callback: (r) => resolve(r.message ?? {}), error: reject })); }
function customerFacingCopy(value, fallback = "") {
	return String(value || fallback || "")
		.replace(/\bERPNext(?:\/Frappe)?\b/gi, "")
		.replace(/\bFrappe\b/gi, "")
		.replace(/\bEdgeSuite UI\b/gi, "the application")
		.replace(/\bEdgeSuite\b/gi, "the application")
		.replace(/\bCoreEdge\b/gi, "Platform")
		.replace(/\bNative Desk\b/gi, "advanced records")
		.replace(/\bR(?:8|9|10|11|12)\b/gi, "")
		.replace(/\s{2,}/g, " ")
		.replace(/\s+([,.;:])/g, "$1")
		.trim();
}
function message(error, fallback) {
	const safe = window.retailedge?.userErrorMessage?.(error, fallback);
	return customerFacingCopy(safe || error?.message || error?.exc || error?.exception || fallback, fallback);
}

function openCreateSurface(doctype, defaults = {}) {
	const openCreate = window.EdgeSuiteUI?.openCreateSurface;
	if (typeof openCreate !== "function") {
		frappe.show_alert?.({ message: __("The create form is unavailable right now."), indicator: "red" }, 7);
		return Promise.resolve(false);
	}
	return Promise.resolve(openCreate(doctype, { defaults })).catch((error) => {
		frappe.show_alert?.({ message: message(error, "Unable to open the create form."), indicator: "red" }, 7);
		return false;
	});
}

export default {
	name: "ForecastingPlanning",
	props: { pageMethod: { type: String, required: true }, exportMethod: { type: String, required: true } },
	components: Object.fromEntries(REQUIRED_COMPONENTS.map((name) => [name, components()[name]])),
	data() { return {
		edgeUIValid: true, missingComponents: [], metadataLoading: true, metadataError: "", loading: false, dataError: "",
		rows: [], columns: [], summary: [], domains: {}, scope: {}, metadata: {}, companyCurrency: "",
		planSequence: 0, scenarioSequence: 0, performanceSequence: 0, appliedInput: null, appliedFilters: null, exportError: "",
		planningArea: "all", inventoryPage: 1, inventoryPageSize: 50, inventoryItem: "", inventoryRisk: "all",
		tenantName: "", branchName: "", userName: "", menuItems: [], canCreateScenario: false, canUseNativeDesk: false,
		scenarioName: "", scenarioLabel: "", scenarioLoading: false, scenarioError: "", failedScenario: "", failedScenarioScope: null, performanceRows: [], performanceSummary: [], performanceLoading: false, performanceError: "",
		filters: { company: "", branch: "", as_of_date: "", history_months: 6, forecast_months: 3, sales_adjustment_percent: 0, expense_adjustment_percent: 0, cash_adjustment_percent: 0, inventory_safety_percent: 10 },
	}; },
	computed: {
		hasAppliedPlan() { return !!this.appliedFilters?.company && !this.loading && !this.metadataLoading && !this.scenarioLoading && !this.dataError && !this.metadataError; },
		hasUnappliedChanges() { return !!this.appliedInput && !sameFilters(this.filters, this.appliedInput); },
		canSaveScenario() { return this.hasAppliedPlan && !this.hasUnappliedChanges && this.canUseNativeDesk && this.canCreateScenario; },
		scopeLabel() { return this.scope.company ? [this.scope.company, this.scope.branch || "Company-wide", this.formatDate(this.scope.as_of_date)].join(" · ") : ""; },
		assumptionLabel() { const f = this.appliedFilters || {}; return `${f.history_months} months history · ${f.forecast_months} months forecast · Sales ${f.sales_adjustment_percent}% · Expenses ${f.expense_adjustment_percent}% · Cash ${f.cash_adjustment_percent}% · Safety ${f.inventory_safety_percent}%`; },
		assumptionSchema() {
			return { sections: [{ columns: 3, fields: [
				{ fieldname: "as_of_date", label: "As of Date", fieldtype: "Date", reqd: true },
				{ fieldname: "history_months", label: "History Months", fieldtype: "Int", reqd: true, description: "3–24 months" },
				{ fieldname: "forecast_months", label: "Forecast Months", fieldtype: "Int", reqd: true, description: "1–12 months" },
				...["sales", "expense", "cash"].map(key => ({ fieldname: `${key}_adjustment_percent`, label: `${key[0].toUpperCase()}${key.slice(1)} Plan Adjustment (%)`, fieldtype: "Float", description: "−100% to 1,000%" })),
				{ fieldname: "inventory_safety_percent", label: "Inventory Safety Allowance (%)", fieldtype: "Float", description: "0–500%" },
			] }] };
		},
		planningAreaOptions() {
			return [{value: "all", label: "All areas"}, ...Array.from(new Set(this.rows.map(row => row.domain).filter(Boolean))).map(domain => ({value: domain, label: domain}))];
		},
		monthlySections() {
			const rows = this.rows.filter(row => this.planningArea === "all" || row.domain === this.planningArea);
			const isActual = row => row.actual !== null && row.actual !== undefined;
			return [
				{label: "Historical actuals", rows: rows.filter(isActual)},
				{label: "Forecast and plan", rows: rows.filter(row => !isActual(row))},
			].filter(section => section.rows.length);
		},
		domainWarnings() {
			return Object.entries(this.domains || {})
				.filter(([key, d]) => !["budget", "inventory"].includes(key) && d && d.available === false)
				.map(([key, d]) => {
					const item = { key, title: d.title || key.replace(/_/g, " "), reason: customerFacingCopy(d.reason, "Not available for this selection."), guidance: "" };
					if (this.scope.branch && ["expenses", "profitability"].includes(key)) {
						item.reason = "Branch-level accounting forecasts are not available in the current planning model because posted accounting entries do not yet have a verified Branch accounting basis.";
						item.guidance = "Branch sales, cash and inventory planning can still be used. If your role permits Company-wide access, clear Branch above and Apply Plan to include accounting expense and profitability forecasts.";
					}
					return item;
				});
		},
		inventoryRows() { return this.domains?.inventory?.available ? (this.domains.inventory.rows || []) : []; },
		inventoryItemOptions() {
			const items = new Map();
			for (const row of this.inventoryRows) if (!items.has(row.item_code)) items.set(row.item_code, {value: row.item_code, label: row.item_name || row.item_code, description: row.item_code});
			return Array.from(items.values());
		},
		inventoryRiskOptions() { return [{value: "all", label: "All"}, {value: "risk", label: "Coverage risk"}, {value: "covered", label: "Covered"}]; },
		filteredInventoryRows() { return this.inventoryRows.filter(row => (!this.inventoryItem || row.item_code === this.inventoryItem) && (this.inventoryRisk === "all" || Boolean(row.coverage_risk) === (this.inventoryRisk === "risk"))); },
		inventoryStart() { return (this.inventoryPage - 1) * this.inventoryPageSize; },
		inventoryColumns() { return [
			["period", "Month"], ["item_name", "Item"], ["item_code", "Item Code"], ["stock_uom", "Stock Unit"],
			["forecast", "Forecast Demand"], ["plan", "Plan + Safety"], ["cumulative", "Cumulative Plan"],
			["projected", "Projected Stock"], ["shortfall", "Shortfall"], ["status", "Status"],
		].map(([fieldname, label]) => ({ fieldname, label, ...(fieldname === "status" ? {status: true} : {}) })); },
		inventoryPageRows() { return this.filteredInventoryRows.slice(this.inventoryStart, this.inventoryStart + this.inventoryPageSize).map(row => ({
			row_key: `${row.period_start}-${row.item_code}`, period: this.formatMonth(row.period_start),
			item_name: row.item_name || row.item_code, item_code: row.item_code, stock_uom: row.stock_uom,
			forecast: this.qty(row.forecast_demand_qty), plan: this.qty(row.planned_demand_qty),
			cumulative: this.qty(row.cumulative_planned_demand_qty), projected: this.qty(row.current_projected_qty),
			shortfall: this.qty(row.coverage_shortfall_qty), status: row.coverage_risk ? "Coverage risk" : "Covered",
		})); },
		inventoryReason() { const d = this.domains?.inventory; return d && d.available === false ? customerFacingCopy(d.reason) : ""; },
		cashCommitments() { return this.domains?.cash?.available ? (this.domains.cash.commitment_rows || []) : []; },
		cashCommitmentReason() { const d = this.domains?.cash; if (!d) return ""; if (d.available === false) return customerFacingCopy(d.reason, "Cash planning is unavailable."); const meta = d.metadata?.known_due_schedule || {}; return meta.available === false ? customerFacingCopy(meta.reason, "Known due commitments are unavailable.") : ""; },
		budgetSummary() { return this.domains?.budget?.available ? (this.domains.budget.summary || []) : []; },
		budgetReason() { const d = this.domains?.budget; return d && d.available === false ? customerFacingCopy(d.reason) : ""; },
		budgetGuidance() {
			if (!this.budgetReason) return "";
			const reason = String(this.domains?.budget?.reason || "").toLowerCase();
			if (reason.includes("permission")) return "Budget comparison is optional. The rest of the forecast remains available; ask an administrator or authorised finance user if budget visibility is required.";
			if (reason.includes("expense categories")) return "The rest of the forecast remains available. Budget comparison needs active Expense Categories mapped to valid Expense Accounts and Cost Centers.";
			if (reason.includes("submitted budget") || reason.includes("budget matches")) return "The rest of the forecast remains available. Budget comparison needs a submitted Budget matching the mapped Expense Accounts, Cost Centers and selected period.";
			if (reason.includes("unavailable on this site")) return "Budget comparison is optional and is not enabled on this site. Sales, cash, expense and inventory planning can continue without it.";
			return "Budget comparison is optional and does not block the rest of Forecasting & Planning. Review the availability reason before changing any accounting setup.";
		},
		canOpenBusinessSetup() { return this.menuItems.flatMap((group) => group.items || []).some((item) => item.target_type === "Page" && item.target === "retailedge-setup"); },
		budgetAction() {
			if (!this.budgetReason) return null;
			const reason = String(this.domains?.budget?.reason || "").toLowerCase();
			if (reason.includes("expense categories") && this.canOpenBusinessSetup) return { type: "page", target: "retailedge-setup", label: "Open Business Setup" };
			if ((reason.includes("submitted budget") || reason.includes("budget matches")) && this.canUseNativeDesk) return { type: "doctype", target: "Budget", label: "Review Budgets" };
			return null;
		},
		exportDataset() { return { title: "Forecasting & Planning", filename: `ProcessEdge Retail Forecasting Planning ${this.appliedFilters?.company || ""}`.trim(), columns: this.columns, rows: this.rows, filters: this.exportFilters, summary: this.summary, metadata: this.exportMetadata }; },
		exportFilters() { return Object.entries(FILTER_LABELS).map(([key, label]) => ({ label, value: key === "branch" ? (this.appliedFilters?.branch || "Company-wide") : this.appliedFilters?.[key] })).filter((x) => x.value !== "" && x.value !== null && x.value !== undefined); },
		exportMetadata() { return [{ label: "Accounting Source", value: "Posted accounting records" }, { label: "Budget Source", value: "Submitted budgets" }, { label: "Scenario Model", value: "Planning assumptions only" }]; },
	},
	created() { const c = components(); this.missingComponents = REQUIRED_COMPONENTS.filter((name) => !c[name]); this.edgeUIValid = this.missingComponents.length === 0; },
	beforeUnmount() { this.planSequence++; this.scenarioSequence++; this.performanceSequence++; },
	mounted() { this.canCreateScenario = Boolean(frappe.model?.can_create?.("RetailEdge Planning Scenario")); this.bootstrap(); },
	methods: {
		formatDate(value) { if (!value) return "—"; try { return frappe.datetime.str_to_user(`${value} 00:00:00`).split(" ")[0]; } catch (_error) { return String(value); } },
		formatMonth(value) {
			if (!value) return "—";
			try {
				return new Intl.DateTimeFormat(frappe.boot?.lang || "en", {month: "short", year: "numeric", timeZone: "UTC"}).format(new Date(`${value}T00:00:00Z`));
			} catch (_error) { return this.formatDate(value); }
		},
		async bootstrap() {
			this.metadataLoading = true;
			this.metadataError = "";
			this.clearPlan(); this.clearScenario();
			try {
				const [context, navigation] = await Promise.all([call("retailedge.sales_reporting.get_sales_reporting_context"), call("retailedge.edgesuite_ui.get_retailedge_business_hub_context")]);
				this.filters.company = context.default_filters?.company || ""; this.filters.branch = context.default_filters?.branch || ""; this.filters.as_of_date = frappe.datetime.get_today();
				this.tenantName = context.tenant_name || this.filters.company; this.branchName = context.branch_name || this.filters.branch; this.userName = context.user_name || ""; this.companyCurrency = context.company_currency || "";
				this.menuItems = this.mapNavigation(navigation.navigation_groups || []);
				this.canUseNativeDesk = Boolean(navigation.access?.can_use_native_desk);
				const opts = frappe.route_options || {}; if (opts.company) this.filters.company = opts.company; if (opts.branch !== undefined) this.filters.branch = opts.branch || "";
				if (opts.scenario) { await this.loadScenario(opts.scenario); } else if (this.filters.company) await this.fetchData();
			} catch (e) { this.metadataError = message(e, "Failed to load Forecasting & Planning controls."); }
			finally { this.metadataLoading = false; }
		},
		mapNavigation(groups) { return groups.map((group) => ({ ...group, items: (group.items || []).map((item) => ({ ...item, route: this.routeFor(item) })) })); },
		routeFor(item) { if (item.target_type === "Page") return `/app/${item.target}`; if (item.target_type === "Report") return `/app/query-report/${encodeURIComponent(item.target)}`; if (item.target_type === "DocType") return `/app/${String(item.target || "").toLowerCase().replace(/\s+/g, "-")}`; return item.target || ""; },
		handleNavigation(route) { const item = this.menuItems.flatMap((g) => g.items || []).find((x) => x.route === route); if (!item) return; if (["DocType", "Report"].includes(item.target_type) && !this.canUseNativeDesk) return; if (item.target_type === "Page") frappe.set_route(item.target); else window.open(route, "_blank", "noopener,noreferrer"); },
		async searchOptions(kind, txt) { const result = await call("retailedge.sales_reporting.search_sales_reporting_options", { kind, txt, company: this.filters.company, branch: this.filters.branch }); return Array.isArray(result) ? result : []; },
		companySearch(txt) { return this.searchOptions("company", txt); }, branchSearch(txt) { return this.searchOptions("branch", txt); },
		async scenarioSearch(txt) {
			const { company, branch } = this.filters;
			if (!company) return [];
			const rows = await call("retailedge.planning_scenario_api.search_planning_scenarios", { txt: txt || "", company, branch: branch || "" });
			return company === this.filters.company && branch === this.filters.branch && Array.isArray(rows) ? rows : [];
		},
		changeCompany(company) {
			if (company === this.filters.company) return;
			this.filters = { ...this.filters, company: company || "", branch: "" };
			this.clearScenario(); this.clearPlan();
		},
		changeBranch(branch) {
			if (branch === this.filters.branch) return;
			this.filters = { ...this.filters, branch: branch || "" };
			this.clearScenario(); this.clearPlan();
		},
		updateAssumptions(next) {
			if (sameFilters(this.filters, next)) return;
			this.filters = { ...next };
			if (this.scenarioLoading) this.clearPlan();
			this.clearScenario();
		},
		clearPlan() {
			this.planSequence++;
			this.appliedInput = null; this.appliedFilters = null;
			this.rows = []; this.columns = []; this.summary = []; this.domains = {}; this.scope = {}; this.metadata = {};
			this.loading = false; this.dataError = ""; this.exportError = ""; this.planningArea = "all"; this.inventoryPage = 1; this.inventoryItem = ""; this.inventoryRisk = "all";
		},
		filterInventoryItem(value) { this.inventoryItem = value || ""; this.inventoryPage = 1; },
		filterInventoryRisk(value) { this.inventoryRisk = value || "all"; this.inventoryPage = 1; },
		clearScenario() {
			this.scenarioSequence++; this.performanceSequence++;
			this.scenarioName = ""; this.scenarioLabel = ""; this.scenarioLoading = false; this.scenarioError = ""; this.failedScenario = ""; this.failedScenarioScope = null;
			this.performanceRows = []; this.performanceSummary = []; this.performanceError = ""; this.performanceLoading = false;
		},
		async onScenarioSelected(option) {
			if (option?.value) await this.loadScenario(option.value, { company: this.filters.company, branch: this.filters.branch });
		},
		retryScenario() { if (this.failedScenario) return this.loadScenario(this.failedScenario, this.failedScenarioScope); },
		async loadScenario(name, expected = null) {
			this.clearScenario(); this.clearPlan();
			const sequence = this.scenarioSequence;
			this.scenarioName = name; this.scenarioLoading = true;
			try {
				const doc = await call("retailedge.planning_scenario_api.get_planning_scenario", { name });
				if (sequence !== this.scenarioSequence) return;
				if (doc.name !== name || (expected && (doc.company !== expected.company || (expected.branch && (doc.branch || "") !== expected.branch)))) {
					throw new Error("This scenario does not match the selected company or branch.");
				}
				this.scenarioLabel = doc.scenario_name || doc.name;
				this.filters = { company: doc.company, branch: doc.branch || "", as_of_date: doc.as_of_date, history_months: Number(doc.history_months ?? 6), forecast_months: Number(doc.horizon_months ?? 3), sales_adjustment_percent: Number(doc.sales_adjustment_percent ?? 0), expense_adjustment_percent: Number(doc.expense_adjustment_percent ?? 0), cash_adjustment_percent: Number(doc.cash_adjustment_percent ?? 0), inventory_safety_percent: Number(doc.inventory_safety_percent ?? 0) };
				this.scenarioLoading = false;
				await Promise.all([this.fetchData(), this.fetchPerformance()]);
			} catch (e) {
				if (sequence !== this.scenarioSequence) return;
				this.clearScenario();
				this.failedScenario = name; this.failedScenarioScope = expected;
				this.scenarioError = message(e, "Failed to load Planning Scenario.");
			} finally { if (sequence === this.scenarioSequence) this.scenarioLoading = false; }
		},
		async fetchData() {
			if (!this.filters.company || this.scenarioLoading) return;
			const input = { ...this.filters };
			this.clearPlan();
			const sequence = this.planSequence;
			this.loading = true; this.scenarioError = ""; this.failedScenario = "";
			try {
				const result = await call(this.pageMethod, { filters: input });
				if (sequence !== this.planSequence) return;
				const applied = { ...result.scope, ...result.assumptions };
				if (!applied.company || applied.company !== input.company || (input.branch && applied.branch !== input.branch)) {
					throw new Error("The plan does not match the selected company or branch.");
				}
				this.rows = result.rows || []; this.columns = result.columns || []; this.summary = result.summary || [];
				this.domains = result.domains || {}; this.scope = result.scope || {}; this.metadata = result.metadata || {};
				this.companyCurrency = result.company_currency || "";
				this.appliedFilters = applied; this.appliedInput = input;
			} catch (e) {
				if (sequence !== this.planSequence) return;
				this.clearPlan(); this.dataError = message(e, "Failed to build Forecasting & Planning data.");
			} finally { if (sequence === this.planSequence) this.loading = false; }
		},
		async fetchPerformance() {
			const name = this.scenarioName;
			if (!name || this.scenarioLoading) return;
			const sequence = ++this.performanceSequence;
			this.performanceRows = []; this.performanceSummary = []; this.performanceLoading = true; this.performanceError = "";
			try {
				const result = await call("retailedge.scenario_performance.get_scenario_performance", { scenario: name });
				if (sequence !== this.performanceSequence || name !== this.scenarioName) return;
				if (result.scenario?.name !== name) throw new Error("Scenario comparison does not match the selected scenario.");
				this.performanceRows = result.rows || []; this.performanceSummary = result.summary || [];
			} catch (e) {
				if (sequence === this.performanceSequence) this.performanceError = message(e, "Failed to load forecast-vs-actual performance.");
			} finally { if (sequence === this.performanceSequence) this.performanceLoading = false; }
		},
		newScenario() {
			if (!this.canSaveScenario) return;
			const f = this.appliedFilters;
			return openCreateSurface("RetailEdge Planning Scenario", {
				company: f.company,
				branch: f.branch,
				as_of_date: f.as_of_date,
				history_months: f.history_months,
				horizon_months: f.forecast_months,
				sales_adjustment_percent: f.sales_adjustment_percent,
				expense_adjustment_percent: f.expense_adjustment_percent,
				cash_adjustment_percent: f.cash_adjustment_percent,
				inventory_safety_percent: f.inventory_safety_percent,
			});
		},
		openScenario() { if (this.canUseNativeDesk && this.scenarioName && !this.scenarioLoading && !this.scenarioError) frappe.set_route("Form", "RetailEdge Planning Scenario", this.scenarioName); },
		handleBudgetAction() {
			if (!this.budgetAction) return;
			if (this.budgetAction.type === "page") { frappe.set_route(this.budgetAction.target); return; }
			if (this.budgetAction.type === "doctype" && this.canUseNativeDesk) window.open("/app/budget", "_blank", "noopener,noreferrer");
		},
		async loadExportDataset() {
			if (!this.hasAppliedPlan) throw new Error("Apply a plan before downloading.");
			const sequence = this.planSequence;
			const filters = { ...this.appliedFilters };
			this.exportError = "";
			const result = await call(this.exportMethod, { filters });
			if (sequence !== this.planSequence) throw new Error("The selected plan changed. Download again.");
			if (!sameFilters(filters, { ...result.scope, ...result.assumptions })) throw new Error("The download does not match the applied plan. Apply Plan again.");
			return { ...result, metadata: this.exportMetadata };
		},
		onExportError({ error }) { this.exportError = message(error, "Failed to download the applied plan."); },
		money(value) { return value === null || value === undefined || value === "" ? "—" : format_currency(Number(value || 0), this.companyCurrency || undefined); },
		percent(value) { return value === null || value === undefined || value === "" ? "—" : `${Number(value).toFixed(1)}%`; },
		qty(value, uom) { return value === null || value === undefined ? "—" : `${Number(value || 0).toFixed(2)}${uom ? ` ${uom}` : ""}`; },
		formatCard(card) { if (card.available === false) return "Unavailable"; if (card.value === null || card.value === undefined) return "—"; if (card.datatype === "Currency") return this.money(card.value); if (card.datatype === "Percent") return this.percent(card.value); return String(card.value); },
	},
};
</script>

<style scoped>
.planning-page { display:grid; grid-template-columns:minmax(0,1fr); min-width:0; max-width:100%; gap:1rem; padding:1rem; }
.planning-header,.panel-heading,.header-actions { display:flex; align-items:flex-start; justify-content:space-between; gap:1rem; }
.planning-header > div,.panel-heading > div,.panel-heading > span { min-width:0; overflow-wrap:anywhere; }
.planning-header h2,.panel-heading h3 { margin:.15rem 0; }
.eyebrow { margin:0; font-size:.72rem; font-weight:700; text-transform:uppercase; letter-spacing:.08em; opacity:.7; }
.muted { opacity:.72; }
.panel { min-width:0; border:1px solid var(--border-color,#dfe3e8); border-radius:12px; padding:1rem; background:var(--card-bg,var(--fg-color,#fff)); }
.filter-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr)); gap:.8rem; align-items:end; }
.filter-action { display:flex; align-items:end; margin-top:.75rem; }
.inventory-navigation { display:flex; flex-wrap:wrap; align-items:center; gap:.5rem; margin-block:.75rem; }
.inventory-navigation span { flex:1 1 13rem; min-width:0; }
.inventory-panel :deep(.edge-data-table-card) { max-width:100%; }
.inventory-panel :deep(.edge-data-table-scroll) { max-height:min(60vh,36rem); }
.edge-button { min-height:38px; border:1px solid var(--border-color,#dfe3e8); border-radius:8px; padding:.45rem .8rem; background:var(--control-bg,transparent); color:inherit; font-weight:600; }
.edge-button.primary { width:100%; background:var(--primary,#171717); color:var(--primary-foreground,#fff); border-color:transparent; }
.edge-button:disabled { opacity:.55; cursor:not-allowed; }
.metric-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr)); gap:.75rem; }
.metric-grid.compact { margin-top:.75rem; }
.metric-card { border:1px solid var(--border-color,#dfe3e8); border-radius:10px; padding:.8rem; display:grid; gap:.3rem; }
.metric-card span { font-size:.76rem; opacity:.7; } .metric-card strong { font-size:1.05rem; }
.table-wrap { min-width:0; max-width:100%; overflow:auto; margin-top:.75rem; } table { width:100%; border-collapse:collapse; min-width:760px; } th,td { padding:.65rem; border-bottom:1px solid var(--border-color,#e8ebee); text-align:left; vertical-align:top; } th { font-size:.74rem; text-transform:uppercase; letter-spacing:.04em; } .num { text-align:right; font-variant-numeric:tabular-nums; } td.num,.period { white-space:nowrap; overflow-wrap:normal; word-break:normal; } td small { display:block; opacity:.65; margin-top:.1rem; }
.monthly-panel h3 { margin:.15rem 0; }
.monthly-filter { display:flex; flex-wrap:wrap; align-items:end; gap:.75rem; margin-top:.75rem; }
.monthly-filter > :first-child { flex:0 1 18rem; min-width:0; }
.monthly-table-wrap { max-height:min(60vh,36rem); }
.monthly-table-wrap thead th { position:sticky; top:0; z-index:1; background:var(--card-bg,var(--fg-color,#fff)); }
.period-band th { background:var(--control-bg,var(--fg-color,#fff)); text-transform:none; letter-spacing:normal; }
.warning-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr)); gap:.75rem; margin-top:.75rem; }
.warning-card,.setup-message { border:1px solid var(--border-color,#dfe3e8); border-radius:10px; padding:.8rem; display:grid; gap:.4rem; }
.warning-card small,.setup-message small { opacity:.72; line-height:1.45; }
.setup-message { margin-top:.75rem; }
.setup-actions { display:flex; flex-wrap:wrap; gap:.5rem; margin-top:.25rem; }
.pill { display:inline-block; border-radius:999px; padding:.2rem .55rem; font-size:.74rem; font-weight:700; } .pill.risk { background:rgba(220,38,38,.12); } .pill.ok { background:rgba(22,163,74,.12); }
.empty { padding:.8rem 0; opacity:.72; } .alert.error,.planning-fallback { border:1px solid rgba(220,38,38,.35); border-radius:10px; padding:1rem; } .planning-fallback { display:grid; gap:.35rem; }
@media (max-width:720px) { .planning-header,.panel-heading { flex-direction:column; } .header-actions { width:100%; flex-wrap:wrap; } }
</style>
