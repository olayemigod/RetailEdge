import PurchaseReportingReport from "./purchase_reporting/PurchaseReportingReport.vue";

const REPORT_PRODUCT = "RetailEdge";
const GOVERNED_EXPORT_METHOD = "retailedge.reporting_actions.get_report_export_data";
const PURCHASE_VERIFICATION_METHOD = "retailedge.purchase_cycle_verification.get_purchase_cycle_verification";
const PURCHASE_VERIFICATION_COLUMNS = Object.freeze([
	{ fieldname: "verification_status", label: "Verification", fieldtype: "Data", width: 120, sortable: false },
	{ fieldname: "po_links", label: "PO Links", fieldtype: "Data", width: 90, sortable: false },
	{ fieldname: "receipt_links", label: "Receipt Links", fieldtype: "Data", width: 100, sortable: false },
	{ fieldname: "review_flags", label: "Review Flags", fieldtype: "Int", width: 90, sortable: false },
	{ fieldname: "review_reason", label: "Review Reason", fieldtype: "Data", width: 260, sortable: false },
]);
const PURCHASE_REPORT_PROVIDERS = Object.freeze({
	purchase_analysis: {
		key: "purchase-analysis",
		pageMethod: "retailedge.purchase_analysis.get_purchase_analysis",
		maxDatasetRows: 10000,
	},
	supplier_performance: {
		key: "supplier-performance",
		pageMethod: "retailedge.supplier_performance.get_supplier_performance",
		maxDatasetRows: 2000,
	},
	purchase_register: {
		key: "purchase-register",
		pageMethod: "retailedge.purchase_reporting.get_purchase_register",
		maxDatasetRows: 2000,
	},
	supplier_payables: {
		key: "supplier-payables",
		pageMethod: "retailedge.supplier_payables.get_supplier_payables",
		maxDatasetRows: 2000,
	},
});
const INVOICE_LEVEL_REPORT_KEYS = new Set(["purchase-register", "supplier-payables"]);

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

function withInvoiceRowIdentity(result = {}, reportKey = "") {
	if (!INVOICE_LEVEL_REPORT_KEYS.has(reportKey)) return result;
	return {
		...result,
		rows: (Array.isArray(result.rows) ? result.rows : []).map((row) => ({
			...row,
			group_key: row.group_key || row.invoice || "",
		})),
	};
}

async function enrichPurchaseRegister(result = {}) {
	const rows = Array.isArray(result.rows) ? result.rows : [];
	const verification = await callMethod(PURCHASE_VERIFICATION_METHOD, {
		invoice_names: rows.map((row) => row.invoice).filter(Boolean),
	});
	const verificationByInvoice = new Map(
		(Array.isArray(verification.rows) ? verification.rows : []).map((row) => [row.invoice, row])
	);
	const existingFields = new Set((result.columns || []).map((column) => column.fieldname));
	const verificationColumns = PURCHASE_VERIFICATION_COLUMNS.filter((column) => !existingFields.has(column.fieldname));
	return {
		...result,
		rows: rows.map((row) => ({ ...row, ...(verificationByInvoice.get(row.invoice) || {}) })),
		columns: [...(result.columns || []), ...verificationColumns],
		metadata: {
			...(result.metadata || {}),
			verification_policy: verification.policy || {},
			verification_source_of_truth: verification.source_of_truth || "",
		},
	};
}

function registerPurchaseReportingProviders(target = window) {
	const reports = target?.EdgeSuiteReports || target?.EdgeSuiteUI?.reports;
	if (!reports?.createBoundedPaginatedReportProvider || !reports?.registerProvider) return [];

	return Object.values(PURCHASE_REPORT_PROVIDERS).map((config) => {
		if (reports.hasProvider?.(REPORT_PRODUCT, config.key)) {
			return reports.getProvider?.(REPORT_PRODUCT, config.key) || null;
		}
		const provider = reports.createBoundedPaginatedReportProvider({
			key: config.key,
			defaultPageLength: 50,
			maxPageLength: 100,
			maxDatasetRows: config.maxDatasetRows,
			loadPage: async ({ filters = {}, start = 0, page_length = 50, sort = null } = {}) => {
				const safeLength = Math.max(1, Number(page_length || 50));
				const page = Math.floor(Math.max(0, Number(start || 0)) / safeLength) + 1;
				const rawResult = await callMethod(config.pageMethod, {
					filters: { ...filters, page_size: safeLength },
					page,
					page_size: safeLength,
					sort,
				});
				const identifiedResult = withInvoiceRowIdentity(rawResult, config.key);
				const result = config.key === "purchase-register" ? await enrichPurchaseRegister(identifiedResult) : identifiedResult;
				const pagination = result.pagination || {};
				return {
					...result,
					start: Math.max(0, Number(start || 0)),
					page_length: safeLength,
					total: Number(pagination.total_rows ?? result.total ?? 0),
					metadata: {
						...(result.metadata || {}),
						scan: result.scan || {},
						company_currency: result.company_currency || "",
						balance_basis: result.balance_basis || "",
						ageing_date: result.ageing_date || "",
						historical_balance_supported: Boolean(result.historical_balance_supported),
					},
				};
			},
			exportReport: async ({ filters = {}, sort = null } = {}) =>
				callMethod(GOVERNED_EXPORT_METHOD, { report_key: config.key, filters: { ...filters }, sort }),
		});
		reports.registerProvider(REPORT_PRODUCT, config.key, provider);
		return provider;
	});
}

function mountPurchaseReportingPage(target, options = {}) {
	if (typeof window === "undefined") return null;
	const edgeUI = window.EdgeSuiteUI;
	if (!edgeUI || typeof edgeUI.createEdgeApp !== "function") {
		throw new Error("This page could not start. Refresh the page or contact your administrator.");
	}
	if (!target) throw new Error("Purchase reporting mount target is required.");
	registerPurchaseReportingProviders(window);
	const app = edgeUI.createEdgeApp(PurchaseReportingReport, {
		reportType: options.reportType || "purchase_register",
	});
	const rootComponent = app.mount(target);
	app.__retailedgeRootComponent = rootComponent;
	return app;
}

if (typeof window !== "undefined") {
	registerPurchaseReportingProviders(window);
	window.PurchaseReportingPage = PurchaseReportingReport;
	window.mountPurchaseReportingPage = mountPurchaseReportingPage;
	window.registerPurchaseReportingProviders = registerPurchaseReportingProviders;
}

export { mountPurchaseReportingPage, registerPurchaseReportingProviders };
export default PurchaseReportingReport;
