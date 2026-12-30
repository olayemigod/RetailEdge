"""Disposable standalone CI: exact 101-row count and native queued lifecycle.

No runtime caller, production fixture, configuration change or custom posting.
Use an isolated real Redis queue and a separate RQ worker process; only the
existing release gate is patched in that disposable worker.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.utils import get_stock_balance
from frappe.utils import nowdate

from retailedge import stock_count_reconciliation as service
from retailedge import stock_count_workspace as workspace
from retailedge.branch_context import BRANCH_FIELD_CANDIDATES, get_first_existing_field
from retailedge.stock_count_access import COUNT
from retailedge.tests.test_persona_effective_permissions import _ensure_permission_user
from retailedge.tests.test_qa_runtime_supplier_stock_acceptance import TestQARuntimeSupplierStockAcceptance
from retailedge.tests.upgrade_validation_fixture import (
	COMPANY, ITEM_GROUP, _ensure_company, _ensure_fiscal_year, _ensure_transaction_masters,
)

ROWS = 101
SITE = "retail-ci.localhost"
QUEUE_PREFIX = "retail-stock-count-probe-"


def _require_disposable():
	if (os.environ.get("CI") != "Yes" or frappe.local.site != SITE
		or not frappe.conf.get("allow_tests") or frappe.db.db_type != "mariadb"):
		raise RuntimeError("Disposable standalone Stock Count CI site required")


def _check(condition, message):
	if not condition:
		raise AssertionError(message)


def _worker(queue_name, enabled):
	# The process starts in the exact bench sites directory. Native
	# execute_job initializes its own site and restores the queued user.
	from frappe.utils.background_jobs import get_redis_conn
	from rq import Queue, SimpleWorker

	frappe.init(site=SITE, sites_path=".")
	try:
		frappe.connect()
		_require_disposable()
		if not queue_name.startswith(QUEUE_PREFIX):
			raise RuntimeError("Isolated qualification queue required")
		connection = get_redis_conn()
	finally:
		frappe.destroy()
	queue = Queue(queue_name, connection=connection)
	with patch.object(service, "posting_enabled", return_value=bool(enabled)):
		SimpleWorker([queue], connection=connection).work(burst=True, max_jobs=1)


def _new_count(codes, branch, warehouse, reviewer):
	frappe.set_user("Administrator")
	with patch("retailedge.guided_entry_context.get_operating_context", return_value={"company": COMPANY}):
		count = frappe.get_doc({
			"doctype": COUNT, "company": COMPANY, "branch": branch,
			"warehouse": warehouse, "as_at_date": nowdate(),
			"items": [{"item_code": code, "counted": 1, "physical_qty": 4,
				"reason": "Physical shortage"} for code in codes],
		}).insert()
	_check(len(count.get("items")) == ROWS and count.items_counted == ROWS
		and count.variance_items == ROWS, "Count truncated the complete physical evidence")
	frappe.set_user(reviewer)
	count.reload()
	count.submit()
	_check(count.approved_by == reviewer and count.count_status == "Awaiting Reconciliation",
		"Native independent review did not approve the complete count")
	value = workspace.get_count(count.name)["valuation"]
	_check(len(value["items"]) == ROWS and value["net_variance_value"] == -ROWS * 100,
		"Approved large-count cost evidence incomplete")
	result = service.create_reconciliation_draft(count.name)
	_check(service.create_reconciliation_draft(count.name)["name"] == result["name"],
		"Large-count native handoff was not idempotent")
	draft = frappe.get_doc(service.NATIVE, result["name"])
	_check(len(draft.items) == ROWS and {row.item_code for row in draft.items} == set(codes),
		"Native draft omitted or duplicated a selected item")
	_check(all(row.current_qty == 5 and row.qty == 4 for row in draft.items)
		and draft.difference_amount == -ROWS * 100, "Native draft quantity/value parity failed")
	frappe.db.commit()
	return count.name, draft.name


def _enqueue(queue, draft_name, action, reviewer):
	from frappe.utils import background_jobs

	frappe.set_user(reviewer)
	doc = frappe.get_doc(service.NATIVE, draft_name)
	before = int(doc.docstatus)
	_check(not queue.jobs, "Qualification queue was not empty")
	# Only route this native enqueue to a unique test queue. Do not mock
	# queue_action, execute_action, actor, lifecycle, native hooks or posting.
	with patch.object(background_jobs, "get_queue", return_value=queue):
		getattr(doc, action)()
		_check(not queue.jobs, "Native action was queued before commit")
		_check(int(frappe.db.get_value(service.NATIVE, draft_name, "docstatus")) == before,
			"Large native action did not defer the actual posting")
		frappe.db.commit()
	jobs = queue.jobs
	_check(len(jobs) == 1, "Expected exactly one native background action")
	job = jobs[0]
	_check(job.kwargs["site"] == SITE and job.kwargs["user"] == reviewer
		and job.kwargs["method"] == "frappe.model.document.execute_action"
		and job.kwargs["kwargs"] == {"__doctype": service.NATIVE, "__name": draft_name,
			"__action": "_" + action}, "Native queued actor/action/document mismatch")
	return job


def _execute(queue, job, sites_path, enabled):
	# Run a real RQ worker in a fresh process. A native failed action can
	# still finish as an RQ job; the caller checks docstatus, ledger and audit.
	subprocess.run([sys.executable, "-c",
		"from retailedge.tests.stock_count_large_queue_probe import _worker; "
		"import sys; _worker(sys.argv[1], int(sys.argv[2]))",
		queue.name, str(int(enabled))], cwd=sites_path, check=True, timeout=1200)
	_check(str(job.get_status(refresh=True)) in ("finished", "JobStatus.FINISHED"),
		"Native background action failed to execute in RQ")
	_check(not queue.jobs, "Native action left a duplicate queue entry")
	frappe.db.rollback()


def _ledger(draft_name):
	return frappe.get_all("Stock Ledger Entry", filters={
		"voucher_type": service.NATIVE, "voucher_no": draft_name, "is_cancelled": 0,
	}, fields=["item_code", "qty_after_transaction", "stock_value_difference"])


def _gl(draft_name, *, all_rows=False):
	filters = {"voucher_type": service.NATIVE, "voucher_no": draft_name}
	if not all_rows:
		filters["is_cancelled"] = 0
	return frappe.get_all("GL Entry", filters=filters, fields=["account", "debit", "credit"])


def _failed_comments(draft_name):
	return frappe.db.count("Comment", {"reference_doctype": service.NATIVE,
		"reference_name": draft_name, "comment_type": "Comment", "content": ["like", "%Action Failed%"]})


def _assert_balances(codes, warehouse, qty):
	_check(all(get_stock_balance(code, warehouse) == qty for code in codes),
		"Large count produced incomplete or unexpected native stock")


def run():
	from frappe.utils.background_jobs import get_redis_conn
	from rq import Queue

	_require_disposable()
	frappe.set_user("Administrator")
	started = monotonic()
	suffix = uuid4().hex[:8]
	sites_path = str(Path(frappe.local.sites_path).resolve())
	queue = Queue(QUEUE_PREFIX + suffix, connection=get_redis_conn())
	_ensure_company()
	_ensure_fiscal_year(COMPANY)
	_ensure_transaction_masters()
	TestQARuntimeSupplierStockAcceptance._ensure_stock_entry_type()
	original_perpetual = frappe.db.get_value("Company", COMPANY, "enable_perpetual_inventory")
	try:
		frappe.db.set_value("Company", COMPANY, "enable_perpetual_inventory", 1, update_modified=False)
		if isinstance(getattr(frappe.local, "enable_perpetual_inventory", None), dict):
			frappe.local.enable_perpetual_inventory[COMPANY] = 1
		branch = frappe.get_doc({"doctype": "Branch", "branch": f"Large Count QA {suffix}"}).insert().name
		warehouse = frappe.new_doc("Warehouse")
		warehouse.warehouse_name = f"Large Count QA {suffix}"
		warehouse.company = COMPANY
		warehouse.is_group = 0
		warehouse.parent_warehouse = frappe.db.get_value(
			"Warehouse", {"company": COMPANY, "is_group": 1, "parent_warehouse": ["in", ["", None]]}, "name",
		) or frappe.db.get_value("Warehouse", {"company": COMPANY, "is_group": 1}, "name")
		branch_field = get_first_existing_field("Warehouse", BRANCH_FIELD_CANDIDATES)
		if branch_field:
			warehouse.set(branch_field, branch)
		warehouse.insert()
		warehouse = warehouse.name
		frappe.get_doc({"doctype": "RetailEdge Branch Profile", "profile_name": f"Large Count QA {suffix}",
			"company": COMPANY, "branch": branch, "enabled": 1, "default_warehouse": warehouse}).insert()
		reviewer = f"large-count-{suffix}@example.invalid"
		_ensure_permission_user(reviewer, "Large Count Reviewer", ("System Manager", "Stock User", "Stock Manager"))
		frappe.defaults.set_user_default("Company", COMPANY, user=reviewer)
		codes = []
		for index in range(ROWS):
			code = f"COUNT-LARGE-{suffix}-{index:03d}"
			codes.append(frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code,
				"item_group": ITEM_GROUP, "stock_uom": "Nos", "is_stock_item": 1}).insert().name)
		# Native make_stock_entry unconditionally reloads the document, even
		# with do_not_save=True. Build the complete receipt using its native
		# document interface instead of reloading an unrelated/unsaved entry.
		company = frappe.get_doc("Company", COMPANY)
		receipt = frappe.get_doc({
			"doctype": "Stock Entry", "company": COMPANY,
			"purpose": "Material Receipt", "posting_date": nowdate(), "is_opening": "No",
		})
		receipt.set_stock_entry_type()
		for code in codes:
			receipt.append("items", {"item_code": code, "t_warehouse": warehouse, "qty": 5,
				"basic_rate": 100, "conversion_factor": 1, "transfer_qty": 5,
				"cost_center": company.cost_center, "expense_account": company.stock_adjustment_account})
		receipt.insert()
		_check(len(receipt.items) == ROWS and {row.item_code for row in receipt.items} == set(codes),
			"Native receipt did not preserve the exact 101-item fixture")
		receipt.submit()
		_check(receipt.docstatus == 1, "Native fixture receipt was not submitted")
		frappe.db.commit()
		_assert_balances(codes, warehouse, 5)
		count_name, draft_name = _new_count(codes, branch, warehouse, reviewer)
		failed = _failed_comments(draft_name)
		_execute(queue, _enqueue(queue, draft_name, "submit", reviewer), sites_path, False)
		_check(frappe.db.get_value(service.NATIVE, draft_name, "docstatus") == 0
			and not _ledger(draft_name) and not _gl(draft_name), "Gate-off queued posting changed stock")
		_check(_failed_comments(draft_name) == failed + 1, "Native failed-action evidence missing")
		_assert_balances(codes, warehouse, 5)
		_execute(queue, _enqueue(queue, draft_name, "submit", reviewer), sites_path, True)
		posted = frappe.get_doc(service.NATIVE, draft_name)
		_check(posted.docstatus == 1 and posted.modified_by == reviewer,
			"Native worker did not submit under queued reviewer")
		ledger = _ledger(draft_name)
		_check(len(ledger) == ROWS and {row.item_code for row in ledger} == set(codes)
			and all(row.qty_after_transaction == 4 and row.stock_value_difference == -100 for row in ledger),
			"Native queued posting omitted or misvalued an approved item")
		gl = _gl(draft_name)
		_check(sum(row.debit for row in gl) == sum(row.credit for row in gl) == ROWS * 100,
			"Native queued posting GL did not match complete approved loss")
		_assert_balances(codes, warehouse, 4)
		_check(workspace.get_count(count_name)["action_status"] == "Reconciled", "Posted register state incorrect")
		failed = _failed_comments(draft_name)
		_execute(queue, _enqueue(queue, draft_name, "cancel", reviewer), sites_path, False)
		_check(frappe.db.get_value(service.NATIVE, draft_name, "docstatus") == 1
			and _failed_comments(draft_name) == failed + 1, "Gate-off queued cancellation was not refused")
		_assert_balances(codes, warehouse, 4)
		_execute(queue, _enqueue(queue, draft_name, "cancel", reviewer), sites_path, True)
		cancelled = frappe.get_doc(service.NATIVE, draft_name)
		_check(cancelled.docstatus == 2 and cancelled.modified_by == reviewer and not _ledger(draft_name),
			"Native worker cancellation did not reverse the complete adjustment")
		accounts = {}
		for row in _gl(draft_name, all_rows=True):
			accounts[row.account] = accounts.get(row.account, 0) + row.debit - row.credit
		_check(bool(accounts) and all(value == 0 for value in accounts.values()), "Native GL reversal incomplete")
		_assert_balances(codes, warehouse, 5)
		_check(workspace.get_count(count_name)["action_status"] == "Reconciliation Cancelled"
			and frappe.db.count(service.HANDOFF, {"stock_count": count_name}) == 1,
			"Native cancellation lost original handoff evidence")
		# Queue a fresh complete approval, then commit a movement before the
		# worker begins. It must reject the whole adjustment, not 100 of 101.
		stale_count, stale_draft = _new_count(codes, branch, warehouse, reviewer)
		job = _enqueue(queue, stale_draft, "submit", reviewer)
		frappe.set_user("Administrator")
		make_stock_entry(item_code=codes[-1], to_warehouse=warehouse, qty=1, rate=100, company=COMPANY)
		frappe.db.commit()
		frappe.set_user(reviewer)
		_execute(queue, job, sites_path, True)
		_check(frappe.db.get_value(service.NATIVE, stale_draft, "docstatus") == 0
			and not _ledger(stale_draft) and not _gl(stale_draft)
			and _failed_comments(stale_draft) == 1, "Stale queued count posted or lost failure evidence")
		_assert_balances(codes[:-1], warehouse, 5)
		_check(get_stock_balance(codes[-1], warehouse) == 6
			and workspace.get_count(stale_count)["action_status"] == "Reconciliation Draft",
			"Stale queued count changed committed stock or evidence")
		print(f"STOCK_COUNT_LARGE_QUEUE_PROBE=PASS rows={ROWS} elapsed_seconds={monotonic() - started:.1f} "
			"native-RQ independent-review complete-stock GL gate-off-submit gate-off-cancel reversal stale-after-enqueue")
	finally:
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.db.set_value("Company", COMPANY, "enable_perpetual_inventory", original_perpetual, update_modified=False)
		frappe.db.commit()
		queue.empty()
