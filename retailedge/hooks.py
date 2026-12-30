from retailedge.asset_urls import version_desk_assets as _version_desk_assets

app_name = "retailedge"
app_title = "PEdge Retail"
app_publisher = "ProcessEdge Solutions"
app_description = "Retail operations, POS control, sales audit, payment verification, branch workflows, and retail intelligence for ERPNext/POSNext."
app_email = "support@processedge.com.ng"
app_license = "MIT"
app_home = "/desk/retailedge-business-hub"

# The standalone ProcessEdge EdgeSuite UI app is the only supported shared
# frontend runtime for new RetailEdge product pages. RetailEdge must not depend
# on CoreEdge for Vue components, bundles, or browser UI runtime objects.
required_apps = ["edgesuite_ui"]

# Frappe v16 supports bench migrate --skip-failing. This permission migration
# must not be skipped: subsequent model/Page patches could widen access.
never_skip_patches = ["retailedge.patches.consolidate_duplicate_retailedge_roles"]

# Reject hosted builds whose compiled Vue templates bypass the shared EdgeSuite runtime.
after_build = "retailedge.vue_runtime_build_guard.verify_retailedge_after_build"

# EdgeSuite product availability is product-owned. RetailEdge explicitly
# publishes its descriptor rather than relying on installation alone.
edgesuite_product_availability_providers = [
	"retailedge.product_context.get_product_availability",
]
edgesuite_print_context_validators = [
	"retailedge.product_context.validate_print_context",
]

# Apps
# ------------------

# Each item in the list will be shown as an app in the apps page
add_to_apps_screen = [
	{
		"name": "retailedge",
		"logo": "/assets/retailedge/images/processedge_retail/pedge-retail-app-icon-blue-v1.svg",
		"title": "PEdge Retail",
		"route": "/desk/retailedge-business-hub",
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
app_include_css = [
	"/assets/retailedge/css/retailedge_cards.css",
	"/assets/retailedge/css/retailedge_workspace_home.css",
	"/assets/retailedge/css/retailedge_guided_create_menu.css",
	"/assets/retailedge/css/retailedge_product_identity.css",
	"/assets/retailedge/css/retailedge_navigation_shell_compat.css",
]
app_include_js = [
	"/assets/retailedge/js/retailedge.js",
	"/assets/retailedge/js/retailedge_shell_context.js",
	"/assets/retailedge/js/working_branch_document_scope.js",
	"/assets/retailedge/js/retailedge_business_hub_bootstrap.js",
	"/assets/retailedge/js/retailedge_reporting_actions.js",
	"/assets/retailedge/js/retailedge_query_report_smart_date.js",
	"/assets/retailedge/js/new_document_operating_defaults.js",
]

# Plain public URLs are cached as immutable by Frappe Cloud. Their byte-derived
# query version changes on deployment; existing hashed bundle keys stay intact.
app_include_css = _version_desk_assets(app_include_css)
app_include_js = _version_desk_assets(app_include_js)

# include js, css files in web template
# web_include_css = "/assets/retailedge/css/retailedge.css"
# web_include_js = "/assets/retailedge/js/retailedge.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "retailedge/public/scss/website"

# include js in web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include custom js in page
# Report summary cards are styled via native Frappe DOM selectors in CSS.

# include js in doctype views
doctype_js = {
	"Bank Account": "public/js/bank_account.js",
	"Item": "public/js/inventory_documents.js",
	"Material Request": "public/js/material_request.js",
	"Purchase Invoice": "public/js/purchase_documents.js",
	"Purchase Order": "public/js/purchase_order.js",
	"Purchase Receipt": "public/js/purchase_documents.js",
	"Quotation": "public/js/sales_documents.js",
	"Sales Invoice": "public/js/sales_documents.js",
	"Sales Order": "public/js/sales_documents.js",
	"Delivery Note": "public/js/sales_documents.js",
	"Stock Reconciliation": "public/js/inventory_documents.js",
	"Stock Ledger Entry": "public/js/inventory_documents.js",
	"Bin": "public/js/inventory_documents.js",
	"Serial No": "public/js/inventory_documents.js",
	"Item Price": "public/js/cost_visibility_doctype.js",
	"Supplier Quotation": "public/js/cost_visibility_doctype.js",
	"Stock Entry": "public/js/stock_entry.js",
	"Material Request Item": "public/js/material_request.js",
	"Purchase Invoice Item": "public/js/purchase_documents.js",
	"Purchase Order Item": "public/js/purchase_order.js",
	"Purchase Receipt Item": "public/js/purchase_documents.js",
	"Quotation Item": "public/js/sales_documents.js",
	"Sales Invoice Item": "public/js/sales_documents.js",
	"Sales Order Item": "public/js/sales_documents.js",
	"Delivery Note Item": "public/js/sales_documents.js",
	"Stock Reconciliation Item": "public/js/inventory_documents.js",
	"Packed Item": "public/js/cost_visibility_child_table.js",
	"Item Default": "public/js/inventory_documents.js",
	"RetailEdge Cashier Expense": "public/js/customer_facing_labels.js",
	"RetailEdge Expense Category": "public/js/customer_facing_labels.js",
	"RetailEdge Daily Sales Audit": "public/js/customer_facing_labels.js",
	"RetailEdge Payment Statement Import": "public/js/customer_facing_labels.js",
	"RetailEdge Statement Mapping Template": "public/js/customer_facing_labels.js",
	"RetailEdge Bank Transaction Match": "public/js/customer_facing_labels.js",
}
doctype_list_js = {
	"Purchase Receipt": "public/js/purchase_documents_list.js",
	"Purchase Invoice": "public/js/purchase_documents_list.js",
	"Purchase Order": "public/js/purchase_documents_list.js",
	"RetailEdge Cashier Expense": "public/js/retailedge_cashier_expense_list.js",
	"RetailEdge Payment Statement Import": "public/js/payment_statement_import_list.js",
}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically load and sync documents from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
jinja = {
	"methods": [
		"retailedge.print_output_context.get_business_print_context",
	],
}

# Installation
# ------------

# before_install = "retailedge.install.before_install"
# after_install = "retailedge.install.after_install"

# Uninstallation
# ------------
# before_uninstall = "retailedge.uninstall.before_uninstall"
# after_uninstall = "retailedge.uninstall.after_uninstall"

# Integration Setup
# -------------------
# To set up dependencies/integrations with other apps
# Name of app being installed is passed as an argument

# before_app_install = "retailedge.utils.before_install"
# after_app_install = "retailedge.utils.after_install"

# Integration Cleanup
# -------------------
# before_app_uninstall = "retailedge.uninstall.before_uninstall"
# after_app_uninstall = "retailedge.uninstall.after_uninstall"

# Desk Notifications
# ------------------
# notification_config = "retailedge.notifications.get_notification_config"

# Document Events
# ---------------
doc_events = {
	"Version": {"before_insert": "retailedge.stock_count_versions.sanitize_count_version"},
	"DocShare": {"validate": "retailedge.stock_count_access.reject_count_share"},
	"Bank Account": {
		"validate": "retailedge.bank_account_policy.validate_bank_account_branch",
	},
	"Item Price": {
		"validate": "retailedge.pricing_promotions_workspace.validate_item_price_assignment",
	},
	"Sales Invoice": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"POS Invoice": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Sales Order": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Delivery Note": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Payment Entry": {
		"validate": "retailedge.transaction_branch_attribution.apply_transaction_branch_attribution",
		"before_submit": "retailedge.cash_custody.validate_cash_deposit_before_submit",
	},
	"Payment Request": {
		"validate": "retailedge.transaction_branch_attribution.apply_transaction_branch_attribution",
	},
	"Project Update": {
		"validate": "retailedge.customer_project_updates.validate_customer_project_update_publication",
	},
	"Material Request": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Stock Entry": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Stock Reconciliation": {
		"validate": [
			"retailedge.transaction_branch_attribution.apply_transaction_branch_attribution",
			"retailedge.stock_count_reconciliation.validate_linked_reconciliation",
		],
		"before_submit": "retailedge.stock_count_reconciliation.before_submit_linked_reconciliation",
		"on_submit": "retailedge.stock_count_reconciliation.after_submit_linked_reconciliation",
		"before_cancel": "retailedge.stock_count_reconciliation.before_cancel_linked_reconciliation",
		"on_cancel": "retailedge.stock_count_reconciliation.after_cancel_linked_reconciliation",
		"on_trash": "retailedge.stock_count_reconciliation.prevent_linked_removal",
		"before_rename": "retailedge.stock_count_reconciliation.prevent_linked_removal",
	},
	"Purchase Order": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Purchase Receipt": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"Purchase Invoice": {
		"validate": "retailedge.branch_defaults_application.apply_branch_attribution_and_defaults",
	},
	"POS Opening Shift": {
		"validate": "retailedge.transaction_branch_attribution.apply_transaction_branch_attribution",
	},
	"POS Closing Shift": {
		"validate": [
			"retailedge.transaction_branch_attribution.apply_transaction_branch_attribution",
			"retailedge.pos_cashier_expense.apply_retailedge_cashier_expenses_to_closing_shift",
		],
		"on_submit": "retailedge.events.pos_closing_shift.on_pos_closing_shift_submit",
		"after_insert": "retailedge.events.pos_closing_shift.on_pos_closing_shift_save",
	},
	"RetailEdge Cashier Expense": {
		"validate": "retailedge.branch_defaults_application.apply_branch_profile_defaults_to_doc",
	},
	"RetailEdge Daily Sales Audit": {
		"validate": "retailedge.branch_defaults_application.apply_branch_profile_defaults_to_doc",
	},
}

# Scheduled Tasks
# ---------------
# scheduler_events = {}

# Testing
# -------
# before_tests = "retailedge.install.before_tests"
after_migrate = [
	"retailedge.setup_roles.ensure_retailedge_roles",
	"retailedge.patches.ensure_retailedge_cashier_company_read.execute",
	"retailedge.patches.ensure_retailedge_manager_payment_entry_read.execute",
	"retailedge.patches.ensure_stock_manager_company_read.execute",
	"retailedge.transaction_branch_attribution.ensure_transaction_branch_custom_fields",
	"retailedge.coexistence.ensure_neutral_branch_field_labels",
	"retailedge.cash_custody.ensure_cash_custody_custom_fields",
	"retailedge.pos_cashier_expense.ensure_pos_closing_cashier_expense_custom_fields",
	"retailedge.sales_invoice_verification_sync.ensure_sales_invoice_verification_custom_fields",
	"retailedge.customer_project_updates.ensure_customer_project_update_custom_fields",
	"retailedge.print_output_settings.ensure_print_output_custom_fields",
	"retailedge.workspace_sync.sync_retailedge_workspace_layout",
	"retailedge.desktop_identity.sync_retailedge_desktop_identity",
]
boot_session = "retailedge.boot.boot_session"

# Permission scope
# ------------------------------
permission_query_conditions = {
	"Version": "retailedge.stock_count_versions.get_version_permission_query_conditions",
	"File": "retailedge.stock_count_attachments.get_file_permission_query_conditions",
	"RetailEdge Stock Count": "retailedge.stock_count_access.get_permission_query_conditions",
	"RetailEdge Stock Count Item": "retailedge.stock_count_access.get_child_permission_query_conditions",
	"Price List": "retailedge.pricing_promotions_workspace.get_price_list_permission_query_conditions",
	"Item Price": "retailedge.pricing_promotions_workspace.get_item_price_permission_query_conditions",
	"RetailEdge Action Follow Up": "retailedge.action_follow_up.get_permission_query_conditions",
	"RetailEdge Business Expense": "retailedge.business_expense.get_permission_query_conditions",
	"Quotation": "retailedge.transaction_read_scope.get_quotation_permission_query_conditions",
	"Sales Order": "retailedge.transaction_read_scope.get_sales_order_permission_query_conditions",
	"Delivery Note": "retailedge.transaction_read_scope.get_delivery_note_permission_query_conditions",
	"Sales Invoice": "retailedge.transaction_read_scope.get_sales_invoice_permission_query_conditions",
	"POS Invoice": "retailedge.transaction_read_scope.get_pos_invoice_permission_query_conditions",
	"Purchase Order": "retailedge.transaction_read_scope.get_purchase_order_permission_query_conditions",
	"Purchase Receipt": "retailedge.transaction_read_scope.get_purchase_receipt_permission_query_conditions",
	"Purchase Invoice": "retailedge.transaction_read_scope.get_purchase_invoice_permission_query_conditions",
	"Supplier Quotation": "retailedge.transaction_read_scope.get_supplier_quotation_permission_query_conditions",
	"Request for Quotation": "retailedge.transaction_read_scope.get_request_for_quotation_permission_query_conditions",
	"Payment Entry": "retailedge.transaction_read_scope.get_payment_entry_permission_query_conditions",
	"Payment Request": "retailedge.transaction_read_scope.get_payment_request_permission_query_conditions",
	"Material Request": "retailedge.transaction_read_scope.get_material_request_permission_query_conditions",
	"Stock Entry": "retailedge.transaction_read_scope.get_stock_entry_permission_query_conditions",
	"Stock Reconciliation": "retailedge.transaction_read_scope.get_stock_reconciliation_permission_query_conditions",
}
has_permission = {
	"Version": "retailedge.stock_count_versions.has_version_permission",
	"File": "retailedge.stock_count_attachments.has_file_permission",
	"RetailEdge Stock Count": "retailedge.stock_count_access.has_permission",
	"Price List": "retailedge.pricing_promotions_workspace.has_price_list_permission",
	"Item Price": "retailedge.pricing_promotions_workspace.has_item_price_permission",
	"RetailEdge Action Follow Up": "retailedge.action_follow_up.has_permission",
	"RetailEdge Business Expense": "retailedge.business_expense.has_permission",
	"Quotation": "retailedge.transaction_read_scope.has_permission",
	"Sales Order": "retailedge.transaction_read_scope.has_permission",
	"Delivery Note": "retailedge.transaction_read_scope.has_permission",
	"Sales Invoice": "retailedge.transaction_read_scope.has_permission",
	"POS Invoice": "retailedge.transaction_read_scope.has_permission",
	"Purchase Order": "retailedge.transaction_read_scope.has_permission",
	"Purchase Receipt": "retailedge.transaction_read_scope.has_permission",
	"Purchase Invoice": "retailedge.transaction_read_scope.has_permission",
	"Supplier Quotation": "retailedge.transaction_read_scope.has_permission",
	"Request for Quotation": "retailedge.transaction_read_scope.has_permission",
	"Payment Entry": "retailedge.transaction_read_scope.has_permission",
	"Payment Request": "retailedge.transaction_read_scope.has_permission",
	"Material Request": "retailedge.transaction_read_scope.has_permission",
	"Stock Entry": "retailedge.transaction_read_scope.has_permission",
	"Stock Reconciliation": "retailedge.transaction_read_scope.has_permission",
}

# Extend DocType Class
# ------------------------------
extend_doctype_class = {
	"File": ["retailedge.stock_count_attachments.StockCountFileEvidenceMixin"],
}

# Overriding Methods
# ------------------------------
override_whitelisted_methods = {
	"pos_next.api.shifts.get_closing_shift_data": "retailedge.pos_cashier_expense.get_posnext_closing_shift_data_with_cashier_expenses",
	"retailedge.edgesuite_ui.get_retailedge_business_hub_context": "retailedge.navigation_consolidation.get_retailedge_business_hub_context",
	"retailedge.master_experience.get_retailedge_business_hub_context": "retailedge.navigation_consolidation.get_retailedge_business_hub_context",
	"retailedge.guided_sales_invoice.search_simple_sales_invoice_options": "retailedge.guided_link_search.search_simple_sales_invoice_options",
	"retailedge.guided_purchase_invoice.search_simple_purchase_invoice_options": "retailedge.guided_link_search.search_simple_purchase_invoice_options",
	"retailedge.guided_payment.search_simple_payment_options": "retailedge.guided_link_search.search_simple_payment_options",
	"retailedge.guided_stock_transfer.search_simple_stock_transfer_options": "retailedge.guided_link_search_extended.search_simple_stock_transfer_options",
	"retailedge.guided_stock_adjustment.search_simple_stock_adjustment_options": "retailedge.guided_link_search_extended.search_simple_stock_adjustment_options",
	"retailedge.guided_cash_transfer.search_simple_cash_transfer_options": "retailedge.guided_link_search_extended.search_simple_cash_transfer_options",
	"retailedge.cash_custody.search_cash_deposit_options": "retailedge.guided_link_search_extended.search_cash_deposit_options",
	"retailedge.sales_reporting.get_sales_reporting_context": "retailedge.operating_report_defaults.get_sales_reporting_context",
	"retailedge.sales_reporting.search_sales_reporting_options": "retailedge.operating_report_defaults.search_sales_reporting_options",
	"retailedge.sales_reporting.get_sales_by_item": "retailedge.operating_report_defaults.get_sales_by_item",
	"retailedge.sales_reporting.get_sales_by_item_export": "retailedge.operating_report_defaults.get_sales_by_item_export",
	"retailedge.sales_reporting.get_sales_invoice_register": "retailedge.operating_report_defaults.get_sales_invoice_register",
	"retailedge.sales_reporting.get_sales_invoice_register_export": "retailedge.operating_report_defaults.get_sales_invoice_register_export",
	"retailedge.sales_analysis.get_sales_analysis": "retailedge.operating_report_defaults.get_sales_analysis",
	"retailedge.sales_analysis.get_sales_analysis_export": "retailedge.operating_report_defaults.get_sales_analysis_export",
	"retailedge.purchase_reporting.get_purchase_reporting_context": "retailedge.operating_report_defaults.get_purchase_reporting_context",
	"retailedge.purchase_reporting.search_purchase_reporting_options": "retailedge.operating_report_defaults.search_purchase_reporting_options",
	"retailedge.purchase_analysis.get_purchase_analysis": "retailedge.operating_report_defaults.get_purchase_analysis",
	"retailedge.purchase_analysis.get_purchase_analysis_export": "retailedge.operating_report_defaults.get_purchase_analysis_export",
	"retailedge.supplier_performance.get_supplier_performance": "retailedge.operating_report_defaults.get_supplier_performance",
	"retailedge.supplier_performance.get_supplier_performance_export": "retailedge.operating_report_defaults.get_supplier_performance_export",
	"retailedge.purchase_reporting.get_purchase_register": "retailedge.operating_report_defaults.get_purchase_register",
	"retailedge.purchase_reporting.get_purchase_register_export": "retailedge.operating_report_defaults.get_purchase_register_export",
	"retailedge.purchase_reporting.get_supplier_payables": "retailedge.operating_report_defaults.get_supplier_payables",
	"retailedge.purchase_reporting.get_supplier_payables_export": "retailedge.operating_report_defaults.get_supplier_payables_export",
	"retailedge.stock_position.get_stock_position_context": "retailedge.operating_report_defaults.get_stock_position_context",
	"retailedge.stock_position.search_stock_position_options": "retailedge.operating_report_defaults.search_stock_position_options",
	"retailedge.stock_position.get_stock_position": "retailedge.operating_report_defaults.get_stock_position",
	"retailedge.stock_position.get_stock_position_export": "retailedge.operating_report_defaults.get_stock_position_export",
	"retailedge.supplier_document_review.get_supplier_document_review_context": "retailedge.supplier_document_review_access.get_supplier_document_review_context",
	"retailedge.supplier_document_review.search_supplier_document_review_options": "retailedge.supplier_document_review_access.search_supplier_document_review_options",
}

# Request Events
# ------------------
# before_request = []
# after_request = []

# Job Events
# ----------
# before_job = []
# after_job = []

# Authentication and authorization
# --------------------------------
# auth_hooks = []
