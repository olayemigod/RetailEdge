# Invoice payment visibility — implementation and surface audit

## Scope and design decision

Base: exact verified version-16 / Neotex baseline `a658cf5363bcd4add73fa428e3e8abaeb5279f36`. The outstanding base PRs #86 and #100 are unrelated CoreEdge draft integrations. The R5.5 prerequisite was already resolved by PR #83.

ERPNext Sales Invoice Payment rows describe original tender. Submitted Payment Entries linked through active receivable Payment Ledger Entries describe current allocations, including an advance allocated later. The native ledger accounts for reconciled credits, journals, and write-offs through outstanding balances. The same amount may settle several invoices, so the read service uses each matching allocation, never the entire Payment Entry value. See [Payment Ledger](https://docs.frappe.io/erpnext/payment_ledger), [Payment Reconciliation](https://docs.frappe.io/erpnext/payment-reconciliation), and [POS Invoice Consolidation](https://docs.frappe.io/erpnext/pos-invoice-consolidation).

Shopify's [multiple and partial payments](https://help.shopify.com/en/manual/sell-in-person/shopify-pos/payment-management/multiple-partial-payments) and [returns and refunds](https://help.shopify.com/en/manual/sell-in-person/shopify-pos/order-management/complete-refund-orders) distinguish the order's balance from individual tender and permit refunds by payment method or store credit. RetailEdge adopts the same visibility principle while preserving ERPNext's posting, reconciliation and permissions. No second ledger, refund workflow or payment allocation implementation is introduced.

### Payment read contract

- The shared internal service is `retailedge.invoice_payment_summary`. The cashier's existing calculation moved into it, retains the three-element aggregate wrapper, and additionally keeps amounts by invoice and method. Tender, cash change, signed live Payment Entry allocations, party/receivable account/company checks, and cancellation filters retain the established rules. Full method names and amounts are based on signed net tender and allocated receipts.
- Payment status uses outstanding in the receivable currency and the invoice value. A credit clearing an invoice without tender produces Settled, while a credit note with outstanding customer credit produces Credit outstanding. A refund requires signed cash/bank evidence. Net recorded payment and verified cash/bank-account allocations are distinct from financial settlement. The latter is computed from invoice value less outstanding. Cash change is shown explicitly when present. Cash/bank allocations use the invoice conversion basis and do not represent current till receipts or bank reconciliation.
- Amounts in the breakdown are company currency; the balance in the detail dialog explicitly uses the receivable-account currency; invoice item values use the invoice currency. Reports convert recognized account balances to company currency. Where conversion cannot be established the detailed company amount is unavailable rather than fabricated.
- Batched queries cover all submitted identifiers already selected by the authorized calling surface. Hydration, child tenders, active ledger references, submitted vouchers and qualifying cash/bank accounts are batched, with cached company currency once per company. No per-invoice DB query loop. No payment voucher IDs, bank account IDs, buying prices or ledger rows are returned.
- Native POS Invoice uses the shared Sales Invoice Payment child table with its exact parenttype. My Work includes individual native receipts and excludes consolidated Sales Invoice aggregates. A confirmed one-receipt consolidation can show its accounting invoice's later payments, if the submitted source identity, company, customer, currency, return direction and invoice value agree. For a many-receipt consolidation, the original tender remains visible and any previously unpaid individual receipt is marked as consolidated with its later individual balance unavailable, with the daily outstanding KPI disclosing the unavailable count; ERPNext does not preserve a per-receipt allocation of later group payments. Accounting reports remain Sales Invoice-based. Native POS receipts appear individually in My Work and native history before and after consolidation, with no double counted consolidated sale.
- My Work's new whitelisted GET checks signed-in cashier role, current operational company, resolved branch, exact document type, submitted status, owner and stored branch before document projection, and checks the retrieved document again. It returns only permitted invoice items, selling amounts, customer, dates, return context and summarized payment evidence. Forged Payment Entry/other doctypes, other cashiers and foreign branches/companies are denied. No role or native document permission changes.
- Professional Selling continues its current native read/operating-context scope, completion, receipt, payment, print and return workflows. Only the Sales Invoice tab and submitted Sales Invoice View display the new payment fields. No changes to the other selling document tabs or their workflows.

## Completed surface audit

| Surface | Finding and delivery |
| --- | --- |
| My Work | Enhanced the existing daily provider, original payment KPIs, individual transaction payment columns and read-only Invoice Details modal. The label for a native merged receipt explicitly describes unavailable individual allocation where necessary. |
| Professional Selling | Added methods and payment status to Sales Invoice records and Payments & Settlement to the existing View. Existing actions remain in place. |
| Sales Invoice Register / exports | Shared service supplies flat method, status and company-currency breakdown fields through the existing dataset/column/export contract. Native consolidated Sales Invoice is the accounting reporting record. |
| Sales Overview | Recent invoices inherit the exact register summary and display method/status. |
| Customer 360 | Recent invoices hydrate the existing authorized history and display method/status; company balance uses the shared conversion. |
| Customer Receivables | Existing permission-scoped unpaid invoice rows already give ageing, outstanding and collection actions. Added methods/status and company currency correction for the existing open balances. |
| Customer Portal | Existing contact-derived customer ownership and payment request flow retained. Added summarized payment methods/status, and explicitly labeled outstanding receivable currency. No additional Payment Entry or account details exposed. |
| POSNext history | `pos_next.api.invoices.get_invoices` batches original tender rows and returns native outstanding/status; `InvoiceHistoryDialog.vue` displays original single/split method and status. It does not include later allocated Payment Entry methods, and its mode-label filter can retain configured zero-amount tender entries. A separate POSNext-owned UI/adaptor change would be needed to show the shared settlement breakdown inside the POSNext history itself. The authorized RetailEdge My Work view provides this information now, including POSNext Sales Invoices. |
| Native POS history | Native `get_past_order_list` uses both POS Invoice and direct POS-created Sales Invoice paths, excludes consolidated Sales Invoice duplicates, filters native statuses and retains native sales/return actions. Native list has no multi-method current allocation display; a native UI extension would be a separate bounded integration. My Work covers authorized original receipts and exact one-receipt consolidation without altering the native POS controller. |
| Receipt and invoice output | Existing governed receipt context already drops unused zero-value modes and retains transaction tender methods, printed payment rows, document status, receipt and invoice output workflows. A receipt represents the original tender event; later allocation history is available in the read-only current settlement views. A separately labeled current settlement output could be considered when updating print formats. No changes to print format definitions or historical receipts. |

Native ERPNext and POSNext implementation files were inspected and left untouched. No new DocType, migration, permission or posting hook.

## Local evidence

The targeted tests use synthetic tender/ledger fixtures for the payment cases, and existing local test-site reads for compatibility. No posting tests were run on a merchant or Production site.

| Test | Result |
| --- | --- |
| Cash with change, Card, Bank Transfer, split, credit, partial and later settlement, one Payment Entry across invoices, cancelled and offset-reversed allocations, cash refund, credit note without refund, noncash settlement | PASS — `test_invoice_payment_summary` |
| Company/invoice/receivable currency | PASS — foreign currency case and existing cashier outstanding tests |
| Native POS before consolidation and single/multiple source consolidation | PASS — synthetic native source and accounting link fixtures |
| Cashier own invoice, other owner, company and branch denial, disallowed document type, selling-only item allowlist | PASS — scope tests and direct endpoint checks |
| Existing cashier aggregates, outstanding, shift cash custody, affected reports, portal, collections, Professional Selling and receipt contracts | PASS — 90 targeted unittest cases |
| Local read-only accounting data | PASS — 47 submitted Sales Invoices summarized, no submitted native POS Invoice on this local site; legacy totals and payment method mix exact match; eight table counts and fingerprints unchanged |
| Legacy source-contract parity | 35 passed, 14 failed on both feature and exact unmodified base; failure identities matched (old source strings and removed rollback component). No additional failures introduced. |
| Desktop/mobile browser | PASS — actual built EdgeSuite components with synthetic API fixtures, real dialog/record rendering and responsive viewports. Browser screenshots below. |
| Ephemeral CI live posting browser test | Added assertions to the existing real partial-receipt workflow for paid method, current outstanding, own read-only details, prohibited Payment Entry type, and desktop/mobile screenshots. Pending remote CI execution. |

### Actual local read-only fingerprint result

```
Submitted Sales Invoices summarized: 47
Submitted POS Invoices summarized: 0
Legacy aggregate payment totals and method breakdown: MATCH
GL Entry 308 MATCH
Payment Ledger Entry 98 MATCH
Payment Entry 27 MATCH
Payment Entry Reference 13 MATCH
Sales Invoice 59 MATCH
Sales Invoice Payment 32 MATCH
POS Invoice 0 MATCH
Stock Ledger Entry 59 MATCH
READ_ONLY_ACCOUNTING_INTEGRITY=PASS
```

The local Ruff 0.14.10 changed-Python lint and format checks passed. The local pre-commit runner predates the repository configuration's stage spelling and could not run the full hook set; existing Vue formatting checks flag pre-existing formatting in the touched files. Full CI and lint status are tracked on the PR.

The local bench's installed Frappe MariaDB adapter lacked the newer convenience `db.read_only()` method; the actual data check used a database-enforced read-only MariaDB session/transaction and rollback. Screenshots use synthetic demo values only. No native POS transaction was created locally; native consolidation behavior is covered by the focused mocks rather than a real closing run.

### Browser screenshots

- [My Work desktop](evidence/invoice-payment-visibility/cashier-activity-desktop.png) and [mobile](evidence/invoice-payment-visibility/cashier-activity-mobile.png)
- [Cashier Details desktop](evidence/invoice-payment-visibility/cashier-invoice-desktop.png) and [mobile](evidence/invoice-payment-visibility/cashier-invoice-mobile.png)
- [Professional Selling records desktop](evidence/invoice-payment-visibility/professional-selling-records-desktop.png) and [mobile](evidence/invoice-payment-visibility/professional-selling-records-mobile.png)
- [Professional Selling View desktop](evidence/invoice-payment-visibility/professional-selling-view-desktop.png) and [mobile](evidence/invoice-payment-visibility/professional-selling-view-mobile.png)

Reproduce the component check from the feature worktree with `FRAPPE_BENCH=/path/to/bench CHROMIUM_EXECUTABLE=/path/to/chrome node browser-tests/invoice_payment_visibility.component.cjs`. The component test compiles the changed SFCs against the installed EdgeSuite shared Vue bridge and Frappe Vue compiler, applies the installed Desk and EdgeSuite CSS, then mounts the actual components and exercises the invoice detail and Sales Invoice View. The synthetic API data is not claimed to be live browser posting evidence.

No Production access, deployment, financial writes, or core edits occurred.
