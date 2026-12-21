# Payment reporting: original tender and current invoice settlement

## Decision and scope

ERPNext's native POS can create either Sales Invoice or POS Invoice documents; POS Invoice consolidation creates an accounting Sales Invoice from source receipts. See [ERPNext POS Invoice Consolidation](https://docs.frappe.io/erpnext/pos-invoice-consolidation). The deployed ERPNext pin d770a3a62e21113b61c0c9fb932ad5ee236b74ef has the Sales Invoice Payment child table on both document types, with base amount, account, method, and parent change fields. The pinned Frappe get_permitted_fields and native get_list are used for permission-aware projections. Existing EdgeSuite report shell and Link fields are retained.

Payment & Settlement Analysis previously counted only submitted Payment Entry. Add original direct invoice tender at the original invoice posting date. Exclude consolidated Sales Invoice tender rather than counting the receipt again at closing. Group by original document or payment source and filter by the native exact Mode of Payment. Later Payment Entries remain separate events; never add a Payment Ledger Entry allocation to event totals. Company currency and signed refunds are retained. Cash change is deducted from its unambiguous recorded method/account before any mode filter; ambiguous change fails closed, not guessed. Non-Cash/Bank tender is visible but separate from monetary totals. POS Invoice tender may represent collections before accounting consolidation, so this is not a substitute for a general ledger or bank statement.

The invoice register uses PR #267's shared current-settlement summary. Mode filtering matches the exact recorded method, shows the matching signed amount and keeps the full invoice total separate. Current settlement can incorporate later allocations and is not a cash-flow period measure.

Branch scope uses the stored invoice branch only. Neither current POS Profile mapping nor owner is historical branch evidence. A source without native read permission, required fields or stored branch capability in a focused branch is omitted and disclosed. Native POS without stored branch cannot be included in a branch-specific total; a company-wide authorized view is an alternative. Record-level permission filtering remains active. No role grants, migration, accounting writes or changes to shared components.

## Qualification

Initial local checks used a stand-alone mock harness for eight pure/mocked cases from the regression suite (not a real Frappe bench); Python compilation passed. Native POS consolidation, permission personas, an actual native POS receipt, browser paging, export and full CI need verification before release. The scope does not change customer/supplier advances, historical transaction records, or POS source application code.

Follow-up after qualification: verify cross-report reconciliation of Invoice Payment Audit, Branch Performance and Cash Movement against actual source fixtures. Extend optional method filters in Professional Selling and My Work only if needed without changing existing role scope. Native POS receipts outside the accounting Sales Invoice Register are represented in Payment & Settlement Analysis by Payment Document.
