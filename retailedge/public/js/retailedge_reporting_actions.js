(() => {
	"use strict";

	const SHELL_REPORT_ROUTES = Object.freeze({
		"/app/cash-movement": "cash-movement",
		"/app/expense-register": "expense-register",
		"/app/expense-analysis": "expense-analysis",
		"/app/expense-review": "expense-review",
		"/app/payment-settlement-analysis": "payment-settlement-analysis",
		"/app/cash-shift-verification": "cash-shift-verification",
		"/app/daily-sales-audit": "daily-sales-audit",
		"/app/sales-analysis": "sales-analysis",
		"/app/sales-by-item": "sales-by-item",
		"/app/sales-invoice-register": "sales-invoice-register",
		"/app/customer-receivables": "customer-receivables",
		"/app/purchase-register": "purchase-register",
		"/app/supplier-performance": "supplier-performance",
		"/app/purchase-analysis": "purchase-analysis",
		"/app/supplier-payables": "supplier-payables",
		"/app/stock-position": "stock-position",
	});
	const RETAILEDGE_SMART_DATE_PLACEHOLDER =
		"e.g. May to June 2026, last 2 months, previous 2 months, YTD";
	const RETAILEDGE_SMART_DATE_STYLE_ID = "retailedge-smart-date-policy";
	const RETAILEDGE_PERIOD_FILTER_KEYS = Object.freeze(["from_" + "date", "to_" + "date"]);
	let shellGovernanceInstalled = false;
	let smartDatePolicyInstalled = false;
	let baseReportShell = null;
	let baseExportMenu = null;
	let baseSmartDateRange = null;

	function callMethod(method, args = {}) {
		return new Promise((resolve, reject) => {
			frappe.call({ method, args, callback: (response) => resolve(response.message || {}), error: (error) => reject(error) });
		});
	}
	function csrfToken() { return frappe?.csrf_token || frappe?.boot?.csrf_token || ""; }
	function filenameFromDisposition(disposition, fallback) {
		const value = String(disposition || "");
		const utfMatch = value.match(/filename\*=UTF-8''([^;]+)/i);
		if (utfMatch?.[1]) return decodeURIComponent(utfMatch[1]);
		const plainMatch = value.match(/filename="?([^";]+)"?/i);
		return plainMatch?.[1] || fallback;
	}
	function activeReportKey() { const path = String(window.location?.pathname || "").replace(/\/$/, ""); return SHELL_REPORT_ROUTES[path] || ""; }
	function routeTarget(route) {
		return String(route || "").replace(/^\/app\//, "").split("/").filter(Boolean)[0] || "";
	}
	function setReportRouteHandoff(route, filters = {}) {
		const target = routeTarget(route);
		if (!target) return;
		const cleanFilters = Object.fromEntries(
			Object.entries(filters || {}).filter(([, value]) => value !== undefined && value !== null && value !== "")
		);
		window.__retailedgeBusinessHubRouteHandoff = {
			target,
			filters: cleanFilters,
			createdAt: Date.now(),
		};
		frappe.route_options = {
			...cleanFilters,
			retailedge_business_hub_handoff: 1,
			retailedge_business_hub_target: target,
		};
	}
	function consumeReportRouteHandoff(target) {
		const handoff = window.__retailedgeBusinessHubRouteHandoff;
		if (!handoff || Date.now() - Number(handoff.createdAt || 0) > 60_000) {
			delete window.__retailedgeBusinessHubRouteHandoff;
			return {};
		}
		if (String(handoff.target || "") !== String(target || "")) return {};
		const filters = { ...(handoff.filters || {}) };
		delete window.__retailedgeBusinessHubRouteHandoff;
		if (frappe.route_options?.retailedge_business_hub_handoff) frappe.route_options = null;
		return filters;
	}

	function reportParentFilters(component) {
		const parent = component?.$parent;
		if (parent?.appliedFilters?.company) return { ...parent.appliedFilters };
		if (typeof parent?.providerFilters === "function") return parent.providerFilters() || {};
		const filters = { ...(parent?.filters || {}) }; delete filters.page_size; return filters;
	}
	function reportParentPageState(component) {
		const parent = component?.$parent; const pagination = component?.$attrs?.pagination || parent?.pagination || {};
		const pageLength = Math.max(1, Number(pagination.page_size || parent?.filters?.page_size || component?.$attrs?.rows?.length || 50)); const page = Math.max(1, Number(pagination.page || parent?.currentPage || 1));
		return { pageLength, start: Math.max(0, (page - 1) * pageLength) };
	}
	function reportActionError(error, fallback) {
		const message = error?.message || error?.exc || error?.exception || fallback;
		if (frappe?.msgprint) frappe.msgprint({ title: __("Reporting Action Failed"), message, indicator: "red" });
		return message;
	}
	async function getCapabilities(reportKey, company = "", branch = "") {
		return callMethod("retailedge.reporting_capabilities.get_shell_capabilities", { report_key: reportKey, scope_type: "report", company, branch });
	}
	async function exportReport({ reportKey, filters = {}, options = {}, start = 0, pageLength = 50, sort = null } = {}) {
		const format = String(options.format || "xlsx").toLowerCase();
		const body = new URLSearchParams({ report_key: reportKey, filters: JSON.stringify(filters || {}), options: JSON.stringify(options || {}), sort: JSON.stringify(sort), start: String(Math.max(0, Number(start || 0))), page_length: String(Math.max(1, Number(pageLength || 50))) });
		const response = await fetch("/api/method/retailedge.reporting_files.download_report", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Frappe-CSRF-Token": csrfToken() }, credentials: "same-origin", body: body.toString() });
		if (!response.ok) {
			let message = `Report export failed (${response.status}).`;
			try { const payload = await response.json(); message = payload?.exception || payload?.message || payload?._server_messages || message; } catch (_error) { /* Keep HTTP error. */ }
			throw new Error(message);
		}
		const bytes = new Uint8Array(await response.arrayBuffer()); const mime = response.headers.get("content-type") || ""; const filename = filenameFromDisposition(response.headers.get("content-disposition"), `RetailEdge-${reportKey}.${format}`);
		const exportRuntime = window.EdgeSuiteReportExport || window.EdgeSuiteUI?.reportExport;
		if (!exportRuntime?.downloadVerified) throw new Error("The EdgeSuite verified-download runtime is unavailable.");
		exportRuntime.downloadVerified({ bytes, format, mime, filename }, window); return true;
	}
	async function printReport({ reportKey, filters = {}, sort = null } = {}) {
		const result = await callMethod("retailedge.reporting_files.get_report_print_html", { report_key: reportKey, filters, sort });
		if (!result?.html) throw new Error("The report print view is empty.");
		const popup = window.open("", "_blank"); if (!popup) throw new Error("The browser blocked the report print window.");
		try { popup.opener = null; } catch (_error) { /* Best-effort isolation. */ }
		popup.document.open(); popup.document.write(result.html); popup.document.close(); popup.document.title = result.title || "RetailEdge Report";
		window.setTimeout(() => { popup.focus(); popup.print(); }, 120); return true;
	}
	function installSmartDateStylePolicy() {
		if (typeof document === "undefined" || !document.head) return false;
		if (document.getElementById(RETAILEDGE_SMART_DATE_STYLE_ID)) return true;
		const style = document.createElement("style");
		style.id = RETAILEDGE_SMART_DATE_STYLE_ID;
		style.textContent = [
			".edge-smart-date,.edge-smart-date__trigger{min-width:0;max-width:100%}",
		].join("");
		document.head.appendChild(style);
		return true;
	}
	function hasResolvedSmartDateRange(value) {
		return Boolean(value?.from_date && value?.to_date);
	}
	function clearParentPeriodFilters(component) {
		const parent = component?.$parent;
		const filters = parent?.filters;
		if (!filters || typeof filters !== "object") return false;
		const [fromKey, toKey] = RETAILEDGE_PERIOD_FILTER_KEYS;
		if (!(fromKey in filters) || !(toKey in filters)) return false;
		filters[fromKey] = "";
		filters[toKey] = "";
		if (typeof parent.page === "number") parent.page = 1;
		if (typeof parent.currentPage === "number") parent.currentPage = 1;
		if (!parent.appliedFilters?.company && parent.pagination && typeof parent.pagination === "object" && "page" in parent.pagination) parent.pagination.page = 1;
		return true;
	}
	function installSmartDatePolicy(runtime = window.EdgeSuiteUI) {
		installSmartDateStylePolicy();
		if (smartDatePolicyInstalled) return true;
		if (!runtime?.registerComponent || !runtime?.Vue?.defineComponent || !runtime?.Vue?.h) return false;
		baseSmartDateRange = runtime.getComponent?.("EdgeSmartDateRange") || runtime.components?.EdgeSmartDateRange;
		if (!baseSmartDateRange) return false;
		const { defineComponent, h } = runtime.Vue;
		const RetailEdgeSmartDateRange = defineComponent({
			name: "RetailEdgeSmartDateRange",
			inheritAttrs: false,
			data() { return { hadResolvedPeriod: false }; },
			mounted() {
				this.hadResolvedPeriod = hasResolvedSmartDateRange(this.$attrs?.modelValue);
			},
			updated() {
				const hasResolvedPeriod = hasResolvedSmartDateRange(this.$attrs?.modelValue);
				if (this.hadResolvedPeriod && !hasResolvedPeriod) clearParentPeriodFilters(this);
				this.hadResolvedPeriod = hasResolvedPeriod;
			},
			render() {
				const attrs = this.$attrs || {};
				return h(baseSmartDateRange, {
					...attrs,
					label: attrs.label || "Period",
					placeholder: attrs.placeholder || RETAILEDGE_SMART_DATE_PLACEHOLDER,
				}, this.$slots);
			},
		});
		runtime.registerComponent("EdgeSmartDateRange", RetailEdgeSmartDateRange, { replace: true });
		smartDatePolicyInstalled = true;
		return true;
	}
	function installShellGovernance(runtime = window.EdgeSuiteUI) {
		installSmartDatePolicy(runtime);
		if (shellGovernanceInstalled || !runtime?.registerComponent || !runtime?.Vue?.defineComponent) return false;
		baseReportShell = runtime.getComponent?.("EdgeReportShell") || runtime.components?.EdgeReportShell;
		baseExportMenu = runtime.getComponent?.("EdgeExportMenu") || runtime.components?.EdgeExportMenu;
		if (!baseReportShell || !baseExportMenu) return false;
		const { defineComponent, h } = runtime.Vue;
		const GovernedReportShell = defineComponent({
			name: "RetailEdgeGovernedReportShell", inheritAttrs: false,
			data() { return { capabilities: { can_view: true, can_print: false, can_export: false }, exportBusy: false, printBusy: false }; },
			mounted() { this.refreshCapabilities(); },
			methods: {
				async refreshCapabilities() { const reportKey = activeReportKey(); if (!reportKey) return; try { this.capabilities = await getCapabilities(reportKey); } catch (error) { this.capabilities = { can_view: true, can_print: false, can_export: false }; console.warn("RetailEdge report capabilities unavailable", error); } },
				async handleExport(options) { const reportKey = activeReportKey(); if (!reportKey || !this.capabilities.can_export || this.$attrs.loading) return; const { start, pageLength } = reportParentPageState(this); this.exportBusy = true; try { await exportReport({ reportKey, filters: reportParentFilters(this), sort: this.$attrs.sort || null, options, start, pageLength }); } catch (error) { reportActionError(error, "The report could not be exported."); } finally { this.exportBusy = false; } },
				async handlePrint() { const reportKey = activeReportKey(); if (!reportKey || !this.capabilities.can_print || this.$attrs.loading) return; this.printBusy = true; try { await printReport({ reportKey, filters: reportParentFilters(this), sort: this.$attrs.sort || null }); } catch (error) { reportActionError(error, "The report print view could not be prepared."); } finally { this.printBusy = false; } },
			},
			render() {
				const reportKey = activeReportKey(); if (!reportKey) return h(baseReportShell, this.$attrs, this.$slots); const rows = Array.isArray(this.$attrs.rows) ? this.$attrs.rows : [];
				return h(baseReportShell, { ...this.$attrs, exportEnabled: Boolean(rows.length && !this.$attrs.loading && this.capabilities.can_export), printEnabled: Boolean(rows.length && !this.$attrs.loading && this.capabilities.can_print), exportBusy: this.exportBusy, printBusy: this.printBusy, exportInitialOptions: { scope: "all_filtered", include_summary: true, include_filters: true, include_charts: false, include_letterhead: false, include_title: true, include_generated_metadata: true, include_totals: false }, onExport: this.handleExport, onPrint: this.handlePrint }, this.$slots);
			},
		});
		const GovernedLegacyExportMenu = defineComponent({ name: "RetailEdgeGovernedLegacyExportMenu", inheritAttrs: false, render() { if (activeReportKey()) return null; return h(baseExportMenu, this.$attrs, this.$slots); } });
		runtime.registerComponent("EdgeReportShell", GovernedReportShell, { replace: true }); runtime.registerComponent("EdgeExportMenu", GovernedLegacyExportMenu, { replace: true }); shellGovernanceInstalled = true; return true;
	}
	const api = Object.freeze({
		getCapabilities,
		exportReport,
		printReport,
		installSmartDateStylePolicy,
		installSmartDatePolicy,
		installShellGovernance,
		setReportRouteHandoff,
		consumeReportRouteHandoff,
	});
	window.RetailEdgeReportingActions = api;
	window.retailedgeSetReportRouteHandoff = setReportRouteHandoff;
	if (typeof window.retailedgeConsumeBusinessHubRouteOptions !== "function") {
		window.retailedgeConsumeBusinessHubRouteOptions = consumeReportRouteHandoff;
	}
	installSmartDateStylePolicy();
	installSmartDatePolicy(window.EdgeSuiteUI);
	installShellGovernance(window.EdgeSuiteUI);
	window.addEventListener("edgesuite:report-runtime-ready", () => {
		installSmartDatePolicy(window.EdgeSuiteUI);
		installShellGovernance(window.EdgeSuiteUI);
	});
})();
