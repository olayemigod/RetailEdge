# Planning Intelligence MVP — applied plan and scenario consistency

Tracking: RetailEdge #297. Baseline: Frappe 16.52.0 (4515014c), ERPNext 16.51.1 (5af6561f), EdgeSuite UI 1.1.0 (d50920b0). The research and decision record is on #297.

## Decisions

- Preserve submitted ERPNext documents, cash due commitments, Budget, current projected stock and existing planning models. No forecast creates or changes a transaction.
- Distinguish editable assumptions from the last successfully applied server-normalized inputs. Scope changes and request generations invalidate old results, scenario responses and downloads. Download recalculates the existing permission-aware dataset with the applied inputs; it is not a transaction-time snapshot. Export includes all inventory records from that plan, independent of inventory display filters.
- Use pinned EdgeSuite Link, Dropdown, DocumentForm and DataTable. Item name is primary, code and stock unit remain explicit. Filter by item or coverage and page the resulting item-month records; do not truncate the source dataset. The source still has explicit inventory availability limits (including underlying demand and stock readers); do not substitute sampled values.
- Save as Scenario retains native create authorization and only uses the applied scope/assumptions. Saved comparison uses its persisted baseline, not a recalculated forecast. The ordinary document save restores the previous server-owned baseline when assumptions are unchanged, with a missing baseline refreshed in Draft. Company read is explicitly checked for scenario load and comparison, followed by existing Branch governance and permission-aware actual readers.
- General Ledger actuals use the existing named-row batch helper and native permission-aware list readers, complete account and GL pages, excluding cancelled rows and Period Closing Vouchers. No arbitrary 30,000-row truncation or new accounting formula. Branch accounting stays unavailable until posted attribution is verified.
- Inventory demand today uses at most 365 observed days; show the actual lookback. Historical projected stock remains unavailable. Do not promise historical stock reconstruction, live refresh of saved snapshots, automatic ordering, or exact identical values if stock/accounting changes before export.

## Acceptance (local site after exact-head CI)

1. Choose a company and permitted branch. Apply a plan. Edit the horizon without Apply: old scope/assumptions stay visible, saving is disabled, download uses the applied inputs. Apply again; new assumption labels match. Switch company/branch while a request is pending; stale data and export are unavailable. Retry a failed plan.
2. With a 500-item × 12-month representative data set, show 50 item-month rows per page. Search item name and item code, filter Coverage risk, clear the selection and verify all pages. Correct stock units and shortages; download retains all 6,000 item-month records (five long-form metrics each). Verify actual data volume and response time; explicit underlying source-limit errors are not a successful coverage result.
3. Authorized native creator saves the applied inputs. Reopen scenario, confirm separately labelled saved comparison. Edit assumptions (scenario selection detaches); rapidly switch scenarios/clear selection. Read-only can use permitted results but cannot create or alter scenarios. User without native access does not see native actions. Denied Company/Branch fails both direct scenario load and performance; try legitimate Draft refresh and unchanged Active record save.
4. Confirm actual / forecast / plan separation, optional budget and unavailable domains, known due commitments, current-only stock projection. No stock, budget or GL mutation. Validate shared date control, keyboard, dark/light theme, mobile width and CSV/Excel/PDF.
5. Run targeted tests and exact-head CI, review tests and permissions; no merge until Mathew accepts; no production deployment.

Post-MVP: larger inventory source paging or background forecast calculations beyond verified MVP scale, automatic rolling forecasts, advanced model selection, protected collaborative scenarios, multi-version optimization, and independent custom table sorting (#295). If the representative site reveals a launch-blocking source-limit failure, fix it in this workstream rather than defer a failed MVP gate.

## Local business QA — 2027-01-01

Evidence from the owner on activated candidate `a8fc298b4d1de0ac982c160e3bf890e64878ce26`:

- Company-wide RetailEdge Consulting; 6 history months, 3 forecast months, date 2027-01-01. Baseline sales forecast ₦1,427,000; +20% sales plan ₦1,712,400; -10% expense plan ₦1,062,000; +10% cash plan ₦1,762,200; accounting profit forecast unchanged at ₦247,000. All three adjustment checks passed.
- FP-QA-01: historical inventory (31 Dec versus 1 Jan) and missing budget correctly unavailable, but caught Frappe exceptions emitted modal messages. Keep expected availability inline; preserve unrelated and unhandled messages.
- FP-QA-02/03: monthly date/currency wrapping, repetitive Type column and long mixed-domain table. Group historical actuals and forecast/plan, concise month labels, shared Area filter (display only), contained sticky-header scroll and unbroken numeric cells. Verify light/dark and narrow viewport again.
- FP-QA-05: unavailable summary values must be null/not available, not numeric zero; preserve genuine zero and negative movement.
- FP-QA-04 remains an accounting **verification**, not a confirmed calculation defect: August 2026 expense -₦6,665,000, accounting profit ₦8,398,000. Reconcile to native Profit and Loss and posted GL (company-wide, August only, same currency, no closing vouchers) before any calculation change.
- Manual known due commitments, real inventory coverage, scenario save/reopen and comparison, budget match, permissions and export remain to be accepted. No merge or production deployment. Rerun all affected gates on the revised candidate.
