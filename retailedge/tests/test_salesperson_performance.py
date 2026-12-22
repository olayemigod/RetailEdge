# Copyright (c) 2026, ProcessEdge Solutions and contributors
# For license information, please see license.txt

import json
import os
from collections import Counter
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase


class TestSalespersonPerformance(FrappeTestCase):
	def _read_page_js(self):
		path = os.path.join(
			frappe.get_app_path("retailedge"),
			"retailedge",
			"page",
			"salesperson_performance_dashboard",
			"salesperson_performance_dashboard.js",
		)
		self.assertTrue(os.path.exists(path), "Page JS file does not exist")
		with open(path, encoding="utf-8") as handle:
			return handle.read()

	def _read_vue(self):
		path = os.path.join(
			frappe.get_app_path("retailedge"),
			"public",
			"js",
			"salesperson_performance_dashboard",
			"SalespersonPerformanceDashboard.vue",
		)
		self.assertTrue(os.path.exists(path), "Dashboard Vue file does not exist")
		with open(path, encoding="utf-8") as handle:
			return handle.read()

	def test_expected_page_files_exist(self):
		page_dir = os.path.join(
			frappe.get_app_path("retailedge"),
			"retailedge",
			"page",
			"salesperson_performance_dashboard",
		)
		for filename in (
			"salesperson_performance_dashboard.json",
			"salesperson_performance_dashboard.js",
			"salesperson_performance_dashboard.py",
		):
			self.assertTrue(os.path.exists(os.path.join(page_dir, filename)))

	def test_page_json_config(self):
		path = os.path.join(
			frappe.get_app_path("retailedge"),
			"retailedge",
			"page",
			"salesperson_performance_dashboard",
			"salesperson_performance_dashboard.json",
		)
		with open(path, encoding="utf-8") as handle:
			data = json.load(handle)

		self.assertEqual(data.get("doctype"), "Page")
		self.assertEqual(data.get("name"), "salesperson-performance-dashboard")
		self.assertEqual(data.get("module"), "RetailEdge")
		self.assertEqual(data.get("standard"), "Yes")
		# Standard Page child rows are reloaded only when their metadata version
		# advances; retaining the predecessor timestamp leaves legacy role rows.
		self.assertGreater(data.get("modified"), "2026-07-06 00:00:00.000000")
		roles = [row.get("role") for row in data.get("roles", [])]
		for role in (
			"System Manager",
			"Accounts Manager",
			"RetailEdgeManager",
			"RetailEdgeBranchManager",
		):
			self.assertIn(role, roles)

	def test_loader_uses_current_edgesuite_runtime_before_product_bundle(self):
		content = self._read_page_js()
		self.assertIn('const EDGEUI_ASSET = "edgesuite_ui.bundle.js"', content)
		self.assertIn('const DASHBOARD_ASSET = "salesperson_performance.bundle.js"', content)
		edgeui_call = content.find("await requireAsync(EDGEUI_ASSET)")
		product_call = content.find("await requireAsync(DASHBOARD_ASSET)")
		self.assertNotEqual(edgeui_call, -1)
		self.assertNotEqual(product_call, -1)
		self.assertLess(edgeui_call, product_call)
		self.assertIn("frappe.require(assetName", content)
		self.assertIn("window.EdgeSuiteUI?.components", content)
		self.assertIn("window.mountSalespersonPerformanceDashboard", content)
		self.assertIn("retailedge-dashboard-load-error", content)
		self.assertNotIn("window.EdgeUI", content)
		self.assertNotIn("[BOOT] TRACE", content)

	def test_loader_hides_only_native_page_sidebar_and_expands_content(self):
		content = self._read_page_js()
		for contract in (
			"hideNativePageSidebar",
			'querySelector?.(".layout-side-section")',
			'querySelector?.(".layout-main-section-wrapper")',
			"sideSection.hidden = true",
			'mainWrapper.style.width = "100%"',
			"on_page_show",
		):
			self.assertIn(contract, content)
		self.assertNotIn(".navbar", content)
		self.assertNotIn(".desk-navbar", content)

	def test_loader_failure_is_visible_without_edgeui_dependency_cycle(self):
		content = self._read_page_js()
		self.assertIn("renderLoadError", content)
		self.assertIn("wrapper.appendChild(errorDiv)", content)
		self.assertIn("Salesperson Performance Dashboard failed to load", content)
		page_catch = content.find(
			"\n\t} catch (error) {", content.find("frappe.pages[PAGE_ROUTE].on_page_load")
		)
		self.assertNotEqual(page_catch, -1)
		catch_block = content[page_catch : page_catch + 300]
		self.assertNotIn("frappe.require", catch_block)
		self.assertIn("renderLoadError(wrapper, error)", catch_block)

	def test_loader_does_not_request_bare_css_assets(self):
		content = self._read_page_js()
		self.assertNotIn("edgeui.bundle.css", content)
		self.assertNotIn("salesperson_performance.bundle.css", content)
		self.assertIn("edgesuite_ui.bundle.js", content)
		self.assertIn("salesperson_performance.bundle.js", content)

	def test_edgeui_not_copied(self):
		for root, _dirs, files in os.walk(frappe.get_app_path("retailedge")):
			for filename in files:
				if filename.startswith("Edge") and filename.endswith(".vue"):
					self.fail(f"Found cloned EdgeUI component {filename} inside RetailEdge at {root}")

	def test_aggregation_api_returns_structured_data(self):
		from retailedge.salesperson_performance import get_salesperson_performance

		with (
			patch("retailedge.salesperson_performance.assert_can_access_branch_performance"),
			patch("retailedge.salesperson_performance._assert_company_access"),
			patch(
				"retailedge.salesperson_performance.get_operational_branch_scope",
				return_value={"restricted": False, "allowed_branches": [], "source": "global"},
			),
		):
			res = get_salesperson_performance(
				{
					"company": "RetailEdge Test Company",
					"from_date": "2026-07-01",
					"to_date": "2026-07-06",
					"limit": 5,
					"offset": 0,
				}
			)

		for key in ("summary", "rows", "limit", "offset"):
			self.assertIn(key, res)
		for key in (
			"gross_sales",
			"net_sales",
			"total_invoices",
			"total_discount",
			"total_outstanding",
		):
			self.assertIn(key, res["summary"])

	def test_options_api_is_whitelisted_and_valid(self):
		from retailedge.salesperson_performance import get_salesperson_dashboard_options

		is_whitelisted = getattr(get_salesperson_dashboard_options, "_is_whitelisted", False)
		if not is_whitelisted and hasattr(frappe, "whitelisted"):
			is_whitelisted = get_salesperson_dashboard_options in frappe.whitelisted
		self.assertTrue(is_whitelisted)

		try:
			res = get_salesperson_dashboard_options()
		except frappe.PermissionError:
			return
		for key in (
			"branches",
			"salespeople",
			"default_filters",
			"tenant_name",
			"branch_name",
			"user_name",
		):
			self.assertIn(key, res)

	def test_frontend_no_candidate_branches_direct_call(self):
		content = self._read_vue()
		self.assertNotIn("retailedge.branch_performance.get_candidate_branches", content)

	def test_frontend_uses_edgesuite_layout_and_product_identity(self):
		content = self._read_vue()
		for contract in (
			"EdgeAppShell",
			"EdgePageLayout",
			"EdgeFilterBar",
			'product="retailedge"',
			'data-edge-product="retailedge"',
		):
			self.assertIn(contract, content)

	def test_frontend_uses_build_safe_runtime_resolver(self):
		content = self._read_vue()
		self.assertIn("localEdgeUIComponents", content)
		self.assertIn("resolveEdgeUIComponents", content)
		self.assertRegex(content, r'import\s+\{\s*h\s*\}\s+from\s+["\']vue["\']')
		self.assertNotIn("coreedge/coreedge/public/js/edgeui", content)
		self.assertNotIn("../../../../../coreedge", content)

	def test_frontend_has_visible_fallback(self):
		content = self._read_vue()
		self.assertIn("!edgeUIValid", content)
		self.assertIn("The interface could not be loaded", content)

	def test_frontend_filter_bar_and_stat_cards_are_business_facing(self):
		content = self._read_vue()
		for label in (
			"Period",
			"Branch",
			"Salesperson",
			"Customer",
			"Item Code",
			"Apply / Refresh",
		):
			self.assertIn(label, content)
		for label in (
			'label="Gross Sales"',
			'label="Net Sales"',
			'label="Number of Sales Invoices"',
			'label="Average Invoice Value"',
			'label="Total Discount"',
			'label="Outstanding Amount"',
		):
			self.assertIn(label, content)
		self.assertIn("<EdgeFilterBar", content)
		self.assertIn("<EdgeStatCard", content)
		self.assertNotIn("<template #filters>", content)

	def test_frontend_keeps_lightweight_loading_and_fallback_behavior(self):
		content = self._read_vue()
		self.assertNotIn('v-if="!metadataLoading"', content)
		self.assertIn(':disabled="metadataLoading"', content)
		fallback_start = content.find('v-if="!edgeUIValid"')
		self.assertNotEqual(fallback_start, -1)
		fallback_end = content.find("<EdgeAppShell", fallback_start)
		fallback = content[fallback_start:fallback_end]
		self.assertNotIn("<table", fallback)
		self.assertNotIn("dashboard-table", fallback)

	def test_required_components_resolution_has_no_coreedge_private_import(self):
		content = self._read_vue()
		for contract in (
			"const EdgeAppShell",
			"const EdgePageLayout",
			"const EdgeFilterBar",
			"const EdgeStatCard",
			"const EdgeLoadingState",
			"const EdgeEmptyState",
			"const EdgeErrorState",
		):
			self.assertIn(contract, content)
		self.assertNotIn("import EdgeAppShell from", content)
		self.assertNotIn("import EdgePageLayout from", content)
		self.assertNotIn("import EdgeFilterBar from", content)
		self.assertNotIn("coreedge/coreedge/public/js/edgeui", content)

	def test_salesperson_dashboard_is_discoverable_from_standard_navigation(self):
		retailedge_path = frappe.get_app_path("retailedge")
		workspace_path = os.path.join(
			retailedge_path, "retailedge", "workspace", "retailedge", "retailedge.json"
		)
		sidebar_path = os.path.join(
			retailedge_path,
			"retailedge",
			"workspace_sidebar",
			"retailedge",
			"retailedge.json",
		)
		with open(workspace_path, encoding="utf-8") as handle:
			workspace = json.load(handle)
		with open(sidebar_path, encoding="utf-8") as handle:
			sidebar = json.load(handle)

		expected_groups = [
			"Home",
			"Point of Sale",
			"Sales",
			"Purchases",
			"Stock",
			"Money & Banking",
			"Expenses",
			"Customers",
			"Suppliers & Payables",
			"Operations Review",
			"Banking & Reconciliation",
			"Insights & Dashboards",
			"Reports",
			"Selling Setup",
			"Stock Setup",
			"Finance Setup",
			"Business Setup",
		]
		for rows, break_type in (
			(workspace["links"], "Card Break"),
			(sidebar["items"], "Section Break"),
		):
			groups = [row["label"] for row in rows if row.get("type") == break_type]
			self.assertEqual(groups, expected_groups)
			links = {row["label"]: row for row in rows if row.get("type") == "Link"}
			self.assertEqual(links["Salesperson Performance"]["link_type"], "Page")
			self.assertEqual(
				links["Salesperson Performance"]["link_to"],
				"salesperson-performance-dashboard",
			)
			counts = Counter(
				(row.get("link_type"), row.get("link_to") or row.get("url"))
				for row in rows
				if row.get("type") == "Link"
			)
			self.assertFalse([key for key, count in counts.items() if key[1] and count > 1])

	@patch("retailedge.salesperson_performance.frappe.get_list", return_value=[])
	def test_salesperson_performance_api_date_presets(self, mock_list):
		from retailedge.salesperson_performance import get_salesperson_performance

		with (
			patch("retailedge.salesperson_performance.assert_can_access_branch_performance"),
			patch("retailedge.salesperson_performance._assert_company_access"),
			patch(
				"retailedge.salesperson_performance.get_operational_branch_scope",
				return_value={"restricted": False, "allowed_branches": [], "source": "global"},
			),
		):
			get_salesperson_performance(
				{
					"company": "RetailEdge Test Company",
					"date_range_preset": "This Month",
					"limit": 5,
					"offset": 0,
				}
			)
		mock_list.assert_called()


	def test_complete_salesperson_population_and_governed_all_filtered_export(self):
		from retailedge import salesperson_performance as performance
		from retailedge import salesperson_performance_dashboard as dashboard

		names = [f"INV-{i:06d}" for i in range(2101)]
		invoices = [
			frappe._dict(
				name=name, posting_date="2026-08-10", creation="2026-08-10 10:00:00",
				customer="Customer", grand_total=120, net_total=100, discount_amount=10,
				outstanding_amount=30, status="Unpaid",
			)
			for name in names
		]
		items = [
			frappe._dict(
				name=f"LINE-{i:06d}", parent=name, idx=j + 1, item_code="Product", qty=2,
			)
			for i, (name, j) in enumerate((name, j) for name in names for j in range(5))
		]
		teams = [
			frappe._dict(
				name=f"TEAM-{i:06d}", parent=name, idx=j + 1,
				sales_person=seller, allocated_percentage=weight,
			)
			for i, (name, j, seller, weight) in enumerate(
				(name, j, seller, weight)
				for name in names
				for j, (seller, weight) in enumerate((("Ada", 60), ("Bola", 40)))
			)
		]

		def read_invoices(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Invoice")
			query = kwargs["filters"]
			self.assertEqual(query["company"], "Scope Co")
			self.assertEqual(query["docstatus"], 1)
			self.assertEqual(query["retailedge_branch"], "Abuja")
			self.assertEqual(query["posting_date"], ["between", ["2026-08-01", "2026-08-31"]])
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = query.get("name", ["", ""])[1]
			return [row for row in invoices if row.name > cursor][:kwargs["limit_page_length"]]

		def read_children(doctype, **kwargs):
			query = kwargs["filters"]
			self.assertEqual(query["parenttype"], "Sales Invoice")
			parents = set(query["parent"][1])
			self.assertTrue(parents.issubset(names))
			self.assertLessEqual(len(parents), 500)
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = query.get("name", ["", ""])[1]
			source = teams if doctype == "Sales Team" else items
			if doctype != "Sales Team":
				self.assertEqual(doctype, "Sales Invoice Item")
			return [
				row for row in source if row.parent in parents and row.name > cursor
			][:kwargs["limit_page_length"]]

		filters = {
			"company": "Scope Co", "branch": "Abuja", "from_date": "2026-08-01",
			"to_date": "2026-08-31", "limit": 25, "offset": 500,
		}
		with (
			patch.object(performance, "assert_can_access_branch_performance"),
			patch.object(performance, "_assert_company_access"),
			patch.object(performance, "get_operational_branch_scope", return_value={
				"restricted": True, "allowed_branches": ["Abuja"],
			}),
			patch.object(performance, "has_field", return_value=True),
			patch.object(performance.frappe, "has_permission", return_value=True),
			patch.object(performance.frappe, "get_list", side_effect=read_invoices),
			patch.object(performance.frappe, "get_all", side_effect=read_children),
			patch.object(dashboard, "require_dashboard_action"),
		):
			page = dashboard._build_salesperson_dashboard_dataset(filters)
			export = dashboard._build_salesperson_dashboard_dataset(filters, export_mode=True)
			direct = performance.get_salesperson_performance({**filters, "export_mode": 1, "limit": 10000})
		self.assertEqual(len(export["rows"]), 4202)
		self.assertEqual(page["pagination"]["total_rows"], 4202)
		self.assertEqual(page["rows"], export["rows"][500:525])
		self.assertEqual(page["summary"], export["summary"])
		self.assertEqual(len(direct["rows"]), 100)
		self.assertEqual(sum(row["gross_amount"] for row in export["rows"]), 2101 * 120)
		self.assertEqual(sum(row["net_amount"] for row in export["rows"]), 2101 * 100)
		self.assertEqual(sum(row["total_qty"] for row in export["rows"]), 2101 * 10)
		self.assertEqual(sum(row["discount"] for row in export["rows"]), 2101 * 10)
		self.assertEqual(sum(row["outstanding_amount"] for row in export["rows"]), 2101 * 30)
		self.assertEqual({row["sales_invoice"] for row in export["rows"]}, set(names))
		self.assertEqual(
			{row["allocation_percentage"] for row in export["rows"]}, {60.0, 40.0},
		)

	def test_salesperson_data_denies_native_invoice_read_before_query(self):
		from retailedge import salesperson_performance as performance

		with (
			patch.object(performance, "assert_can_access_branch_performance"),
			patch.object(performance.frappe, "has_permission", return_value=False),
			patch.object(performance.frappe, "get_list") as read,
		):
			with self.assertRaises(frappe.PermissionError):
				performance.get_salesperson_performance({"company": "Scope Co"})
		read.assert_not_called()
