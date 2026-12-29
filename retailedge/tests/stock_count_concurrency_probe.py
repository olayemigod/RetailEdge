"""Disposable-site qualification only. Never called by the product runtime.

Probes a native ledger index range lock against real stock transactions using
two independent Frappe sessions. This is evidence for a future posting design,
not permission to enable the linked reconciliation submit hook.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.utils import get_stock_balance
from frappe.utils import now_datetime

from retailedge.stock_count_movement_guard import lock_ledger_ranges, read_ledger_guard
from retailedge.stock_count_batch_guard import lock_batch_posting_scope, read_batch_ledger_guard
from retailedge.stock_count_serial_guard import lock_serial_posting_scope, read_serial_ledger_guard

from retailedge.tests.test_qa_runtime_supplier_stock_acceptance import TestQARuntimeSupplierStockAcceptance
from retailedge.tests.upgrade_validation_fixture import (
	COMPANY,
	ITEM_GROUP,
	_ensure_company,
	_ensure_fiscal_year,
	_ensure_transaction_masters,
)

INDEX = "item_code_warehouse_posting_datetime_creation_index"


def _worker(site, sites_path, item_code, warehouse, *, receipt=None, backdate=None, batch_no=None, serial_no=None, commit_fixture=False):
	frappe.init(site=site, sites_path=sites_path)
	try:
		frappe.connect()
		frappe.set_user("Administrator")
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 2")
		try:
			if receipt:
				frappe.get_doc("Stock Entry", receipt).cancel()
			else:
				make_stock_entry(item_code=item_code, to_warehouse=warehouse, qty=1, rate=100, company=COMPANY,
					**({"posting_date": backdate, "posting_time": "00:00:00"} if backdate else {}),
					**({"batch_no": batch_no} if batch_no else {}),
					**({"serial_no": serial_no} if serial_no else {}))
			# Normal lock probes never commit stock. The current-read control
			# deliberately commits one receipt on the disposable CI site only.
			if commit_fixture:
				if os.environ.get("CI") != "Yes" or site != "retail-ci.localhost" or not frappe.conf.get("allow_tests"):
					raise RuntimeError("Disposable CI fixture required")
				frappe.db.commit()
			return "completed"
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			return "blocked"
		finally:
			frappe.db.rollback()
	finally:
		frappe.destroy()


def _probe(pool, sites_path, item_code, warehouse, *, receipt=None, backdate=None):
	# Existing native composite index covers all timestamps for this pair,
	# including the empty range. No core patch, table lock or stock write.
	rows = frappe.db.sql(
		"""SELECT name FROM `tabStock Ledger Entry`
		FORCE INDEX (item_code_warehouse_posting_datetime_creation_index)
		WHERE item_code = %s AND warehouse = %s FOR UPDATE""",
		(item_code, warehouse),
	)
	try:
		result = pool.submit(
			_worker, frappe.local.site, sites_path, item_code, warehouse, receipt=receipt, backdate=backdate,
		).result(timeout=30)
		if result != "blocked":
			raise AssertionError("Native stock operation bypassed the ledger range lock")
	finally:
		frappe.db.rollback()
	# Positive control: the same operation must work after release, otherwise
	# a lock timeout elsewhere or a bad fixture could produce false confidence.
	result = pool.submit(
		_worker, frappe.local.site, sites_path, item_code, warehouse, receipt=receipt, backdate=backdate,
	).result(timeout=30)
	if result != "completed":
		raise AssertionError("Native stock operation did not recover after lock release")
	return len(rows)


def run():
	if (
		os.environ.get("CI") != "Yes"
		or frappe.local.site != "retail-ci.localhost"
		or not frappe.conf.get("allow_tests")
		or frappe.db.db_type != "mariadb"
	):
		raise RuntimeError("Stock Count concurrency probe requires the disposable standalone MariaDB CI site")
	frappe.set_user("Administrator")
	isolation = str(frappe.db.sql("SELECT @@tx_isolation")[0][0]).upper().replace(" ", "-")
	if isolation != "REPEATABLE-READ":
		raise AssertionError(f"Unexpected stock transaction isolation: {isolation}")
	index = frappe.db.sql(
		"SHOW INDEX FROM `tabStock Ledger Entry` WHERE Key_name = %s",
		(INDEX,), as_dict=True,
	)
	fields = [row.Column_name for row in sorted(index, key=lambda row: row.Seq_in_index)]
	if fields != ["item_code", "warehouse", "posting_datetime", "creation"]:
		raise AssertionError("Required native Stock Ledger Entry index is unavailable")
	_ensure_company()
	_ensure_fiscal_year(COMPANY)
	_ensure_transaction_masters()
	TestQARuntimeSupplierStockAcceptance._ensure_stock_entry_type()
	warehouse = TestQARuntimeSupplierStockAcceptance._first_stock_warehouse()
	items = []
	for _ in range(2):
		code = f"COUNT-LOCK-CI-{uuid4().hex[:10]}"
		items.append(frappe.get_doc({
			"doctype": "Item", "item_code": code, "item_name": code,
			"item_group": ITEM_GROUP, "stock_uom": "Nos", "is_stock_item": 1,
		}).insert().name)
	receipt = make_stock_entry(item_code=items[0], to_warehouse=warehouse, qty=5, rate=100, company=COMPANY)
	# Fixture commit is allowed only on this exact disposable CI site.
	# Workers roll back all attempted transactions.
	frappe.db.commit()
	sites_path = str(Path(frappe.local.sites_path).resolve())
	with ThreadPoolExecutor(max_workers=1) as pool:
		if _probe(pool, sites_path, items[0], warehouse) < 1:
			raise AssertionError("Expected existing native stock ledger entries")
		if _probe(pool, sites_path, items[1], warehouse) != 0:
			raise AssertionError("Expected an empty item/warehouse ledger range")
		_probe(pool, sites_path, items[0], warehouse, receipt=receipt.name)
		_probe(pool, sites_path, items[0], warehouse, backdate=str(receipt.posting_date))
	if get_stock_balance(items[0], warehouse) != 5 or get_stock_balance(items[1], warehouse) != 0:
		raise AssertionError("Probe worker changed committed stock")
	frappe.db.rollback()
	snapshot = {
		"company": COMPANY, "warehouse": warehouse, "cutoff": now_datetime().isoformat(),
		"items": [{"item_code": items[0]}],
	}
	with ThreadPoolExecutor(max_workers=1) as pool:
		original = read_ledger_guard(snapshot)
		result = pool.submit(
			_worker, frappe.local.site, sites_path, items[0], warehouse, commit_fixture=True,
		).result(timeout=30)
		if result != "completed":
			raise AssertionError("Unable to commit current-read control receipt")
		# Old snapshot deliberately hides the committed receipt.
		if read_ledger_guard(snapshot) != original:
			raise AssertionError("Expected repeatable-read snapshot to remain unchanged")
		try:
			lock_ledger_ranges(snapshot)
			current = read_ledger_guard(snapshot, locked=True)
			if current["fingerprint"] == original["fingerprint"]:
				raise AssertionError("Locking read missed a committed receipt")
		finally:
			frappe.db.rollback()
	if get_stock_balance(items[0], warehouse) != 6:
		raise AssertionError("Expected one committed current-read control receipt")
	print("STOCK_COUNT_CONCURRENCY_PROBE=PASS existing-range empty-range cancellation backdated-receipt current-read positive-controls")
	_probe_batch_ranges(warehouse, sites_path)
	_probe_serial_ranges(warehouse, sites_path)
	_probe_serial_ranges(warehouse, sites_path, mixed=True)


def _batch_mutation_worker(site, sites_path, doctype, name, field, value, *, commit_fixture=False):
	"""Raw metadata mutation in the disposable probe ONLY, never product code."""
	frappe.init(site=site, sites_path=sites_path)
	try:
		frappe.connect()
		frappe.set_user("Administrator")
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 2")
		try:
			frappe.db.set_value(doctype, name, field, value, update_modified=False)
			if commit_fixture:
				if os.environ.get("CI") != "Yes" or site != "retail-ci.localhost" or not frappe.conf.get("allow_tests"):
					raise RuntimeError("Disposable CI fixture required")
				frappe.db.commit()
			return "completed"
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			return "blocked"
		finally:
			frappe.db.rollback()
	finally:
		frappe.destroy()


def _probe_batch_ranges(warehouse, sites_path):
	# Native tracked stock fixture on the same disposable CI site.
	settings = ("enable_serial_and_batch_no_for_item", "do_not_use_batchwise_valuation")
	old = {field: frappe.db.get_single_value("Stock Settings", field, cache=False) for field in settings}
	try:
		for field, value in zip(settings, (1, 0)):
			frappe.db.set_single_value("Stock Settings", field, value, update_modified=False)
		item = frappe.get_doc({"doctype": "Item", "item_code": f"COUNT-LOT-LOCK-{uuid4().hex[:10]}",
			"item_name": "Batch lock QA", "item_group": ITEM_GROUP, "stock_uom": "Nos",
			"is_stock_item": 1, "has_batch_no": 1}).insert().name
		batch = frappe.get_doc({"doctype": "Batch", "batch_id": f"LOCK-{uuid4().hex[:10]}", "item": item}).insert().name
		receipt = make_stock_entry(item_code=item, to_warehouse=warehouse, qty=5, rate=100,
			company=COMPANY, batch_no=batch)
		bundle = frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Stock Entry",
			"voucher_no": receipt.name, "item_code": item, "is_cancelled": 0}, "serial_and_batch_bundle")
		entry = frappe.db.get_value("Serial and Batch Entry", {"parent": bundle}, "name")
		if not bundle or not entry:
			raise AssertionError("Expected native batch receipt bundle")
		frappe.db.commit()
		snapshot = {"company": COMPANY, "branch": "CI probe only", "warehouse": warehouse,
			"cutoff": now_datetime().isoformat(), "items": [{"item_code": item, "stock_uom": "Nos",
				"system_qty": 5, "batches": [{"batch_no": batch, "system_qty": 5}]}]}
		mutations = (
			("Serial and Batch Entry", entry, "stock_value_difference", 501),
			("Serial and Batch Bundle", bundle, "avg_rate", 101),
			("Batch", batch, "disabled", 1),
		)
		with ThreadPoolExecutor(max_workers=1) as pool:
			# Actual native tracked receipt/cancel attempts must contend
			# with the complete batch transaction guard, not just raw rows.
			for arguments in ({"batch_no": batch}, {"receipt": receipt.name}):
				try:
					lock_batch_posting_scope(snapshot)
					if pool.submit(_worker, frappe.local.site, sites_path, item, warehouse,
						**arguments).result(timeout=30) != "blocked":
						raise AssertionError("Native tracked stock operation bypassed the batch range lock")
				finally:
					frappe.db.rollback()
				if pool.submit(_worker, frappe.local.site, sites_path, item, warehouse,
					**arguments).result(timeout=30) != "completed":
					raise AssertionError("Native tracked stock operation failed after lock release")
			# The empty reservation index range also needs a positive
			# insertion control. This is a raw disposable fixture probe,
			# not qualification of the native Sales Order reservation UX.
			try:
				lock_batch_posting_scope(snapshot)
				if pool.submit(_reservation_gap_worker, frappe.local.site, sites_path, item,
					warehouse).result(timeout=30) != "blocked":
					raise AssertionError("Concurrent reservation insert bypassed the range lock")
			finally:
				frappe.db.rollback()
			if pool.submit(_reservation_gap_worker, frappe.local.site, sites_path, item,
				warehouse).result(timeout=30) != "completed":
				raise AssertionError("Reservation insertion did not recover after lock release")
			for doctype, name, field, value in mutations:
				original = read_batch_ledger_guard(snapshot)
				try:
					lock_batch_posting_scope(snapshot)
					if read_batch_ledger_guard(snapshot, locked=True) != original:
						raise AssertionError("Locked batch digest did not match ordinary evidence")
					result = pool.submit(_batch_mutation_worker, frappe.local.site, sites_path,
						doctype, name, field, value).result(timeout=30)
					if result != "blocked":
						raise AssertionError(f"Native batch range did not protect {doctype}")
				finally:
					frappe.db.rollback()
				if pool.submit(_batch_mutation_worker, frappe.local.site, sites_path,
					doctype, name, field, value).result(timeout=30) != "completed":
					raise AssertionError(f"Batch mutation did not recover after releasing {doctype} lock")
			# Prove a committed bundle-only mutation cannot hide in an old
			# repeatable-read snapshot. Restore the disposable fixture after.
			original = read_batch_ledger_guard(snapshot)
			original_value = frappe.db.get_value("Serial and Batch Entry", entry, "stock_value_difference")
			if pool.submit(_batch_mutation_worker, frappe.local.site, sites_path, "Serial and Batch Entry",
				entry, "stock_value_difference", original_value + 1, commit_fixture=True).result(timeout=30) != "completed":
				raise AssertionError("Unable to commit batch-only current-read control")
			try:
				if read_batch_ledger_guard(snapshot) != original:
					raise AssertionError("Expected old batch read snapshot")
				lock_batch_posting_scope(snapshot)
				if read_batch_ledger_guard(snapshot, locked=True) == original:
					raise AssertionError("Current batch digest missed committed entry-only change")
			finally:
				frappe.db.rollback()
				frappe.db.set_value("Serial and Batch Entry", entry, "stock_value_difference",
					original_value, update_modified=False)
				frappe.db.commit()
		print("STOCK_COUNT_BATCH_RANGE_PROBE=PASS tracked-receipt cancellation reservation-gap parent child master current-read positive-controls")
	finally:
		frappe.db.rollback()
		for field, value in old.items():
			frappe.db.set_single_value("Stock Settings", field, value, update_modified=False)
		frappe.db.commit()


def _reservation_gap_worker(site, sites_path, item_code, warehouse):
	"""Disposable raw index-gap test; roll back the row in every case."""
	frappe.init(site=site, sites_path=sites_path)
	try:
		frappe.connect()
		frappe.set_user("Administrator")
		if os.environ.get("CI") != "Yes" or site != "retail-ci.localhost" or not frappe.conf.get("allow_tests"):
			raise RuntimeError("Disposable CI fixture required")
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 2")
		try:
			frappe.db.sql(
				"""INSERT INTO `tabStock Reservation Entry`
				(name, item_code, warehouse, docstatus, status, reserved_qty, delivered_qty)
				VALUES (%s, %s, %s, 0, 'Draft', 1, 0)""",
				(f"COUNT-RESERVE-{uuid4().hex[:10]}", item_code, warehouse),
			)
			return "completed"
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			return "blocked"
		finally:
			frappe.db.rollback()
	finally:
		frappe.destroy()


def _serial_entry_range_worker(site, sites_path, serial, warehouse):
	"""Disposable raw child-index insertion probe; always rolled back."""
	frappe.init(site=site, sites_path=sites_path)
	try:
		frappe.connect()
		frappe.set_user("Administrator")
		if os.environ.get("CI") != "Yes" or site != "retail-ci.localhost" or not frappe.conf.get("allow_tests"):
			raise RuntimeError("Disposable CI fixture required")
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 2")
		try:
			frappe.db.sql(
				"""INSERT INTO `tabSerial and Batch Entry`
				(name, warehouse, serial_no, parent, parenttype, parentfield, docstatus)
				VALUES (%s, %s, %s, %s, 'Serial and Batch Bundle', 'entries', 0)""",
				(f"COUNT-SERIAL-GAP-{uuid4().hex[:10]}", warehouse, serial, "CI range probe only"),
			)
			return "completed"
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			return "blocked"
		finally:
			frappe.db.rollback()
	finally:
		frappe.destroy()


def _batch_entry_range_worker(site, sites_path, batch, warehouse):
	"""Disposable batch-index insertion independent of the known serial range."""
	frappe.init(site=site, sites_path=sites_path)
	try:
		frappe.connect()
		frappe.set_user("Administrator")
		if os.environ.get("CI") != "Yes" or site != "retail-ci.localhost" or not frappe.conf.get("allow_tests"):
			raise RuntimeError("Disposable CI fixture required")
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 2")
		try:
			frappe.db.sql(
				"""INSERT INTO `tabSerial and Batch Entry`
				(name, warehouse, batch_no, serial_no, parent, parenttype, parentfield, docstatus)
				VALUES (%s, %s, %s, %s, %s, 'Serial and Batch Bundle', 'entries', 0)""",
				(f"COUNT-BATCH-GAP-{uuid4().hex[:10]}", warehouse, batch,
					f"UNRELATED-{uuid4().hex[:10]}", "CI range probe only"),
			)
			return "completed"
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			return "blocked"
		finally:
			frappe.db.rollback()
	finally:
		frappe.destroy()


def _probe_serial_ranges(warehouse, sites_path, *, mixed=False):
	field = "enable_serial_and_batch_no_for_item"
	old = frappe.db.get_single_value("Stock Settings", field, cache=False)
	try:
		frappe.db.set_single_value("Stock Settings", field, 1, update_modified=False)
		suffix = uuid4().hex[:10]
		item = frappe.get_doc({"doctype": "Item", "item_code": f"COUNT-SERIAL-LOCK-{suffix}",
			"item_name": "Serial lock QA", "item_group": ITEM_GROUP, "stock_uom": "Nos",
			"is_stock_item": 1, "has_serial_no": 1, "has_batch_no": int(mixed),
			"use_serial_no_wise_valuation": 1,
			"serial_no_series": f"LOCK-{suffix}-.#####"}).insert().name
		batch = frappe.get_doc({"doctype": "Batch", "batch_id": f"LOCK-{suffix}-B",
			"item": item}).insert().name if mixed else ""
		serials = [frappe.get_doc({"doctype": "Serial No", "serial_no": f"LOCK-{suffix}-S{i}",
			"item_code": item, "company": COMPANY, "batch_no": batch}).insert().name for i in (1, 2, 3)]
		receipt = make_stock_entry(item_code=item, to_warehouse=warehouse, qty=2, rate=100,
			company=COMPANY, serial_no=serials[:2], batch_no=batch or None)
		bundle = frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Stock Entry",
			"voucher_no": receipt.name, "item_code": item, "is_cancelled": 0}, "serial_and_batch_bundle")
		entry = frappe.db.get_value("Serial and Batch Entry", {"parent": bundle, "serial_no": serials[0]}, "name")
		if not bundle or not entry:
			raise AssertionError("Expected native serial receipt bundle")
		frappe.db.commit()
		snapshot = {"company": COMPANY, "branch": "CI probe only", "warehouse": warehouse,
			"cutoff": now_datetime().isoformat(), "items": [{"item_code": item, "stock_uom": "Nos",
				"system_qty": 2, "has_batch_no": int(mixed),
				"batches": [{"batch_no": batch, "system_qty": 2}] if mixed else [],
				"serials": [{"serial_no": sn, "batch_no": batch, "system_qty": 1} for sn in sorted(serials[:2])],
				"historical_identities": [{"serial_no": sn, "batch_no": batch} for sn in sorted(serials[:2])]}]}
		with ThreadPoolExecutor(max_workers=1) as pool:
			def contend(worker, *args, **kwargs):
				original = read_serial_ledger_guard(snapshot)
				try:
					lock_serial_posting_scope(snapshot)
					if read_serial_ledger_guard(snapshot, locked=True) != original:
						raise AssertionError("Locked serial digest differs from frozen evidence")
					if pool.submit(worker, frappe.local.site, sites_path, *args, **kwargs).result(timeout=30) != "blocked":
						raise AssertionError("Native serial range lock was bypassed")
				finally:
					frappe.db.rollback()
				if pool.submit(worker, frappe.local.site, sites_path, *args, **kwargs).result(timeout=30) != "completed":
					raise AssertionError("Serial range contention did not recover after lock release")

			contend(_worker, item, warehouse, serial_no=serials[2:], batch_no=batch or None)
			contend(_worker, item, warehouse, receipt=receipt.name)
			if mixed:
				contend(_batch_entry_range_worker, batch, warehouse)
				contend(_batch_mutation_worker, "Batch", batch, "disabled", 1)
			contend(_serial_entry_range_worker, serials[0], warehouse)
			contend(_reservation_gap_worker, item, warehouse)
			for mutation in (
				("Serial and Batch Entry", entry, "incoming_rate", 101),
				("Serial and Batch Bundle", bundle, "avg_rate", 101),
				("Serial No", serials[0], "status", "Inactive"),
			):
				contend(_batch_mutation_worker, *mutation)

			# The native valuation query reads child incoming_rate directly.
			# Change just that field after establishing an old snapshot.
			original = read_serial_ledger_guard(snapshot)
			value = frappe.db.get_value("Serial and Batch Entry", entry, "incoming_rate")
			if pool.submit(_batch_mutation_worker, frappe.local.site, sites_path, "Serial and Batch Entry",
				entry, "incoming_rate", value + 1, commit_fixture=True).result(timeout=30) != "completed":
				raise AssertionError("Unable to commit serial current-read control")
			try:
				if read_serial_ledger_guard(snapshot) != original:
					raise AssertionError("Expected repeatable-read serial snapshot")
				lock_serial_posting_scope(snapshot)
				if read_serial_ledger_guard(snapshot, locked=True) == original:
					raise AssertionError("Locked serial digest missed native rate change")
			finally:
				frappe.db.rollback()
				frappe.db.set_value("Serial and Batch Entry", entry, "incoming_rate", value, update_modified=False)
				frappe.db.commit()

		if get_stock_balance(item, warehouse) != 2:
			raise AssertionError("Serial probe worker changed committed stock")
		if mixed:
			from erpnext.stock.doctype.batch.batch import get_batch_qty
			if get_batch_qty(batch, warehouse, item) != 2:
				raise AssertionError("Mixed probe worker changed committed batch stock")
			print("STOCK_COUNT_MIXED_RANGE_PROBE=PASS native-receipt cancellation serial-gap batch-gap reservation-gap parent child both-masters current-read positive-controls")
		else:
			print("STOCK_COUNT_SERIAL_RANGE_PROBE=PASS native-receipt cancellation child-gap reservation-gap parent child master current-read positive-controls")
	finally:
		frappe.db.rollback()
		frappe.db.set_single_value("Stock Settings", field, old, update_modified=False)
		frappe.db.commit()
