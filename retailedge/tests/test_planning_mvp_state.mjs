import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../public/js/forecasting_planning/ForecastingPlanning.vue", import.meta.url), "utf8");
function harness() {
	const pending = [], creates = [];
	const context = {
		window: { EdgeSuiteUI: { components: {}, openCreateSurface: (doctype, options) => { creates.push({doctype, ...options}); } } },
		frappe: { call: req => pending.push(req), datetime: {str_to_user: value => value}, set_route() {} },
		format_currency: String, __: String,
	};
	const script = source.match(/<script>([\s\S]*?)<\/script>/)[1].replace("export default {", "globalThis.definition = {");
	vm.runInNewContext(script, context);
	const def = context.definition;
	const page = def.data();
	page.metadataLoading = false;
	page.pageMethod = "plan";
	page.exportMethod = "export";
	page.canCreateScenario = page.canUseNativeDesk = true;
	for (const [key, method] of Object.entries(def.methods)) page[key] = method.bind(page);
	for (const [key, getter] of Object.entries(def.computed)) Object.defineProperty(page, key, {get: getter.bind(page)});
	page.filters = {...page.filters, company: "Company A", as_of_date: "2026-12-30"};
	return {page, pending, creates};
}
const complete = (req, message) => req.callback({message});
const planResult = (filters, branch = filters.branch) => ({
	scope: {company: filters.company, branch, as_of_date: filters.as_of_date, history_months: filters.history_months, forecast_months: filters.forecast_months},
	assumptions: Object.fromEntries(Object.entries(filters).filter(([key]) => key.endsWith("_percent"))),
	rows: [{domain: "Sales", actual: 1}], domains: {}, company_currency: "NGN",
});
const document = (name, company = "Company A") => ({name, company, branch: "", as_of_date: "2026-12-30", history_months: 6, horizon_months: 3, inventory_safety_percent: 0});
const tick = () => new Promise(resolve => setImmediate(resolve));

test("scope changes reject an obsolete plan response", async () => {
	const {page, pending} = harness();
	const old = page.fetchData();
	page.changeCompany("Company B");
	const next = page.fetchData();
	complete(pending[1], planResult(pending[1].args.filters));
	await next;
	complete(pending[0], planResult(pending[0].args.filters));
	await old;
	assert.equal(page.scope.company, "Company B");
	assert.equal(page.appliedFilters.company, "Company B");
});

test("applied filters and resolved branch drive export and scenario creation; dirty inputs cannot save", async () => {
	const {page, pending, creates} = harness();
	const loading = page.fetchData();
	complete(pending[0], planResult(pending[0].args.filters, "Restricted Branch"));
	await loading;
	page.newScenario();
	assert.equal(creates[0].defaults.branch, "Restricted Branch");
	page.updateAssumptions({...page.filters, sales_adjustment_percent: 20});
	assert.equal(page.hasUnappliedChanges, true);
	assert.equal(page.canSaveScenario, false);
	page.newScenario();
	assert.equal(creates.length, 1);
	const download = page.loadExportDataset();
	assert.equal(pending[1].args.filters.sales_adjustment_percent, 0);
	assert.equal(pending[1].args.filters.branch, "Restricted Branch");
	complete(pending[1], planResult(pending[1].args.filters));
	await download;
	assert.equal(page.exportFilters.find(x => x.label === "Branch").value, "Restricted Branch");
});

test("failure invalidates old data and download; scope change during download aborts it", async () => {
	const {page, pending} = harness();
	const first = page.fetchData();
	complete(pending[0], planResult(pending[0].args.filters));
	await first;
	const download = page.loadExportDataset();
	page.changeBranch("Branch B");
	complete(pending[1], planResult(pending[1].args.filters));
	await assert.rejects(download, /selected plan changed/);
	const next = page.fetchData();
	pending[2].error(new Error("Failed"));
	await next;
	assert.equal(page.rows.length, 0);
	assert.equal(page.hasAppliedPlan, false);
	await assert.rejects(page.loadExportDataset(), /Apply a plan/);
});

test("out-of-order scenario selection and cleared comparison cannot overwrite the selected plan", async () => {
	const {page, pending} = harness();
	const old = page.loadScenario("OLD");
	const next = page.loadScenario("NEW");
	complete(pending[1], document("NEW"));
	await tick();
	assert.equal(page.scenarioName, "NEW");
	assert.equal(page.filters.inventory_safety_percent, 0);
	complete(pending[0], document("OLD"));
	await old;
	assert.equal(page.scenarioName, "NEW");
	complete(pending[2], planResult(pending[2].args.filters));
	page.clearScenario();
	complete(pending[3], {scenario: {name: "NEW"}, rows: [{domain: "Cash"}]});
	await next;
	assert.equal(page.performanceRows.length, 0);
	assert.equal(page.scenarioName, "");
	assert.equal(page.performanceLoading, false);
});

test("inventory pagination retains all records and distinct item-month identities", () => {
	const {page} = harness();
	page.domains = {inventory: {available: true, rows: Array.from({length: 6000}, (_, i) => ({
		item_code: "SKU-" + Math.floor(i / 12), item_name: "Product " + Math.floor(i / 12), stock_uom: "Nos",
		period_start: "2027-" + String(i % 12 + 1).padStart(2, "0") + "-01", forecast_demand_qty: 2, coverage_risk: i % 12 > 4,
	}))}};
	assert.equal(page.inventoryRows.length, 6000);
	assert.equal(page.inventoryPageRows.length, 50);
	assert.equal(page.inventoryPageRows[0].item_name, "Product 0");
	page.inventoryPage = 120;
	assert.equal(page.inventoryPageRows.length, 50);
	assert.equal(page.inventoryPageRows.at(-1).item_code, "SKU-499");
	assert.equal(page.inventoryPageRows.at(-1).stock_uom, "Nos");
	assert.equal(page.inventoryItemOptions.length, 500);
	page.filterInventoryItem("SKU-499");
	assert.equal(page.inventoryPage, 1);
	assert.equal(page.filteredInventoryRows.length, 12);
	page.filterInventoryRisk("risk");
	assert.equal(page.filteredInventoryRows.length, 7);
	assert.equal(page.inventoryRows.length, 6000);
});

test("read-only and no-native users cannot save a scenario; mismatched export results are rejected", async () => {
	const {page, pending, creates} = harness();
	const loading = page.fetchData();
	complete(pending[0], planResult(pending[0].args.filters));
	await loading;
	page.canUseNativeDesk = false;
	page.newScenario();
	page.canUseNativeDesk = true;
	page.canCreateScenario = false;
	page.newScenario();
	assert.equal(creates.length, 0);
	const download = page.loadExportDataset();
	complete(pending[1], planResult({...pending[1].args.filters, company: "Wrong Company"}));
	await assert.rejects(download, /does not match the applied plan/);
});

test("monthly display groups actuals and forecasts, formats months, and filters without changing exports", async () => {
	const {page, pending} = harness();
	const loading = page.fetchData();
	const rows = [
		{domain: "Sales", actual: 0, period_start: "2026-12-01"},
		{domain: "Cash Movement", actual: -1370000, period_start: "2026-12-01"},
		{domain: "Sales", actual: null, forecast: 100, plan: 120, period_start: "2027-01-01"},
	];
	complete(pending[0], {...planResult(pending[0].args.filters), rows});
	await loading;
	assert.equal(page.formatMonth("2027-01-01"), "Jan 2027");
	assert.equal(page.formatCard({available: false, value: null, datatype: "Currency"}), "Unavailable");
	assert.equal(page.formatCard({available: true, value: 0, datatype: "Currency"}), "0");
	assert.equal(page.monthlySections[0].label, "Historical actuals");
	assert.equal(page.monthlySections[0].rows.length, 2);
	assert.equal(page.monthlySections[1].label, "Forecast and plan");
	assert.equal(page.planningAreaOptions[0].value, "all");
	page.planningArea = "Sales";
	assert.equal(page.monthlySections[0].rows.length, 1);
	assert.equal(page.monthlySections[0].rows[0].actual, 0);
	assert.equal(page.monthlySections[1].rows[0].forecast, 100);
	assert.equal(page.exportDataset.rows.length, 3);
	assert.equal(page.hasUnappliedChanges, false);
	page.planningArea = "Cash Movement";
	assert.equal(page.monthlySections.length, 1);
	assert.equal(page.monthlySections[0].rows[0].actual, -1370000);
	page.clearPlan();
	assert.equal(page.planningArea, "all");
});
