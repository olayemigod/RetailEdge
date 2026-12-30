from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe

from retailedge import stock_count_serial_valuation as valuation
from retailedge import stock_count_serial_reconciliation as handoff
from retailedge import stock_count_reconciliation as service


class TestSerialReviewAndHandoff(unittest.TestCase):
	def setUp(self):
		self.doc = frappe._dict(name="SC-1", count_basis="Serial", currency="NGN",
			docstatus=1, count_status="Awaiting Reconciliation", company="C", warehouse="W", later_movements=0,
			items=[
				frappe._dict(item_code="A", serial_no="S1", batch_no="", counted=1,
					system_qty=1, physical_qty=1, variance_qty=0),
				frappe._dict(item_code="A", serial_no="S2", batch_no="", counted=1,
					system_qty=1, physical_qty=0, variance_qty=-1),
			])
		self.costs = {"cost_available": 1, "net_variance_value": -100, "items": [
			{"item_code": "A", "serial_no": "S1", "batch_no": "", "valuation_rate": 100, "variance_value": 0},
			{"item_code": "A", "serial_no": "S2", "batch_no": "", "valuation_rate": 100, "variance_value": -100},
		]}

	def test_native_serial_rates_reject_pooled_legacy_and_nonpositive_costs(self):
		cutoff = datetime(2026, 12, 25, 23, 59, 59)
		engine = frappe._dict(old_serial_nos=["S2"], serial_no_incoming_rate={
			"S1": 100, "S2": 200, "S3": 0, "S4": -20, "S5": float("nan"),
		})
		with (
			patch.object(valuation.frappe.db, "get_value", return_value=1) as configured,
			patch.object(valuation.frappe, "get_precision", return_value=2),
			patch.object(valuation, "SerialNoValuation", return_value=engine) as native,
		):
			self.assertEqual(valuation._native_serial_rates(self.doc, "A", cutoff,
				["S1", "S2", "S3", "S4", "S5"]), {"S1": 100})
			self.assertEqual(native.call_args.kwargs["sle"].posting_datetime, cutoff)
			self.assertEqual(native.call_args.kwargs["sle"].actual_qty, -5)
			configured.return_value = 0
			native.reset_mock()
			self.assertEqual(valuation._native_serial_rates(self.doc, "A", cutoff, ["S1"]), {})
			native.assert_not_called()

	def test_draft_requires_complete_serial_only_target_and_uniform_retained_rates(self):
		with (
			patch.object(handoff.frappe, "new_doc") as precision,
			patch.object(handoff.frappe, "get_precision", return_value=2),
		):
			precision.return_value.precision.return_value = 2
			rows = handoff.approved_serial_rows(self.doc, self.costs)
			self.assertEqual(rows, [{"item_code": "A", "warehouse": "W", "qty": 1,
				"system_qty": 2, "valuation_rate": 100, "serial_no": "S1",
				"current_valuation_rate": 100, "serial_rates": {"S1": 100, "S2": 100},
				"current_serials": ["S1", "S2"], "use_serial_batch_fields": 1,
				"reconcile_all_serial_batch": 0}])
			self.costs["items"][0]["valuation_rate"] = 150
			hetero = handoff.approved_serial_rows(self.doc, self.costs)[0]
			self.assertEqual((hetero["current_valuation_rate"], hetero["valuation_rate"]), (125, 150))
			self.assertEqual(hetero["serial_rates"], {"S1": 150, "S2": 100})
			# A second retained serial at a different rate cannot share the native row.
			self.doc["items"].append(frappe._dict(item_code="A", serial_no="S3", batch_no="",
				counted=1, system_qty=1, physical_qty=1, variance_qty=0))
			self.costs["items"].append({"item_code": "A", "serial_no": "S3", "batch_no": "",
				"valuation_rate": 100, "variance_value": 0})
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))
			self.doc["items"].pop()
			self.costs["items"].pop()
			self.costs["items"][0]["valuation_rate"] = 100
			self.doc["items"][0].batch_no = "B1"
			self.costs["items"][0]["batch_no"] = "B1"
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))
			self.doc["items"][0].batch_no = self.costs["items"][0]["batch_no"] = ""
			self.doc["items"][0].physical_qty = 0
			self.doc["items"][0].variance_qty = -1
			self.costs["items"][0]["variance_value"] = -100
			self.costs["net_variance_value"] = -200
			self.assertEqual(handoff.approved_serial_rows(self.doc, self.costs), [{
				"item_code": "A", "warehouse": "W", "qty": 0, "system_qty": 2,
				"valuation_rate": 100, "serial_no": "", "current_serials": ["S1", "S2"],
				"current_valuation_rate": 100, "serial_rates": {"S1": 100, "S2": 100},
				"use_serial_batch_fields": 0, "reconcile_all_serial_batch": 1,
			}])
			self.costs["items"][0]["valuation_rate"] = 150
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))  # stale approved variance
			self.costs["items"][0]["variance_value"] = -150
			self.costs["net_variance_value"] = -250
			hetero = handoff.approved_serial_rows(self.doc, self.costs)[0]
			self.assertEqual((hetero["qty"], hetero["current_valuation_rate"]), (0, 125))
			self.costs["items"][0]["valuation_rate"] = 100
			self.costs["items"][0]["variance_value"] = -100
			self.costs["net_variance_value"] = -200
			self.doc["items"][0].counted = 0
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))
			self.doc["items"][0].counted = 1
			self.costs["items"].pop()
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))

	def test_mixed_partial_and_full_depletion_require_complete_serial_batch_map(self):
		with (
			patch.object(handoff.frappe, "new_doc") as precision,
			patch.object(handoff.frappe, "get_precision", return_value=2),
		):
			precision.return_value.precision.return_value = 2
			for row, cost, batch in zip(self.doc["items"], self.costs["items"], ("B1", "B2")):
				row.batch_no = cost["batch_no"] = batch
			partial = handoff.approved_serial_rows(self.doc, self.costs)[0]
			self.assertEqual(partial["serial_batches"], {"S1": "B1", "S2": "B2"})
			self.assertEqual((partial["qty"], partial["serial_no"], partial["use_serial_batch_fields"],
				partial["reconcile_all_serial_batch"]), (1, "S1", 0, 1))
			self.doc["items"][0].physical_qty = 0
			self.doc["items"][0].variance_qty = -1
			self.costs["items"][0]["variance_value"] = -100
			self.costs["net_variance_value"] = -200
			target = handoff.approved_serial_rows(self.doc, self.costs)[0]
			self.assertEqual(target["serial_batches"], {"S1": "B1", "S2": "B2"})
			self.assertEqual((target["qty"], target["reconcile_all_serial_batch"]), (0, 1))
			self.doc["items"][1].batch_no = self.costs["items"][1]["batch_no"] = ""
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))

	def test_retained_bundle_permission_is_required_only_for_mixed_partial_targets(self):
		with patch.object(handoff.frappe, "has_permission", side_effect=lambda dt, action, **kwargs: action == "create") as native:
			self.assertTrue(handoff.can_create_retained_serial_bundles([{"qty": 1}], user="reviewer"))
			self.assertTrue(handoff.can_create_retained_serial_bundles(
				[{"qty": 0, "serial_batches": {"S1": "B1"}}], user="reviewer"))
			native.assert_not_called()
			self.assertFalse(handoff.can_create_retained_serial_bundles(
				[{"qty": 1, "serial_batches": {"S1": "B1"}}], user="reviewer"))
			self.assertEqual([call.args[1] for call in native.call_args_list], ["create", "write"])

	def test_create_retained_bundle_requires_native_permission_and_exact_identity(self):
		stamp = datetime(2026, 12, 29, 8)
		doc = frappe._dict(doctype="Stock Reconciliation", company="C", posting_date=stamp.date(),
			posting_time=stamp.time())
		source = {"item_code": "A", "warehouse": "W", "qty": 1, "serial_no": "S1",
			"serial_batches": {"S1": "B1", "S2": "B2"}}
		with (
			patch.object(handoff.frappe, "has_permission", return_value=False) as permission,
			patch.object(handoff.frappe, "get_doc") as native,
		):
			with self.assertRaises(frappe.PermissionError):
				handoff.create_retained_serial_bundle(doc, source)
			native.assert_not_called()
			permission.return_value = True
			native.return_value.name = "IN"
			self.assertEqual(handoff.create_retained_serial_bundle(doc, source), "IN")
			payload = native.call_args.args[0]
			self.assertEqual(payload["entries"], [{"serial_no": "S1", "batch_no": "B1", "qty": 1, "warehouse": "W"}])
			self.assertEqual(payload["type_of_transaction"], "Inward")
			native.return_value.insert.assert_called_once_with()

	def test_mixed_partial_bundle_rejects_retained_batch_substitution(self):
		stamp = datetime(2026, 12, 29, 8)
		self.doc.branch = "B"
		for row, cost, batch in zip(self.doc["items"], self.costs["items"], ("B1", "B2")):
			row.batch_no = cost["batch_no"] = batch
		with (
			patch.object(handoff.frappe, "new_doc") as precision,
			patch.object(handoff.frappe, "get_precision", return_value=2),
		):
			precision.return_value.precision.return_value = 2
			targets = handoff.approved_serial_rows(self.doc, self.costs)
		row = frappe._dict(name="ROW", item_code="A", warehouse="W", qty=1, current_qty=2,
			valuation_rate=100, current_valuation_rate=100, use_serial_batch_fields=0,
			reconcile_all_serial_batch=1, current_serial_and_batch_bundle="OUT",
			serial_and_batch_bundle="IN", precision=lambda field: 2)
		doc = frappe._dict(name="SR", doctype="Stock Reconciliation", purpose="Stock Reconciliation",
			company="C", retailedge_branch="B", set_warehouse="W", posting_date=stamp.date(),
			posting_time=stamp.time(), difference_amount=-100, precision=lambda field: 2, items=[row])
		bundles = {}
		for name, direction, serials, sign in (("OUT", "Outward", ("S1", "S2"), -1),
			("IN", "Inward", ("S1",), 1)):
			bundle = frappe._dict(name=name, company="C", item_code="A", warehouse="W",
				voucher_type="Stock Reconciliation", voucher_no="SR", voucher_detail_no="ROW",
				posting_datetime=stamp, docstatus=0, has_serial_no=1, has_batch_no=1,
				type_of_transaction=direction, total_qty=sign * len(serials), avg_rate=100)
			bundle.entries = [frappe._dict(parent=name, parenttype="Serial and Batch Bundle", parentfield="entries",
				item_code="A", warehouse="W", voucher_type="Stock Reconciliation", voucher_no="SR",
				voucher_detail_no="ROW", serial_no=serial, batch_no={"S1": "B1", "S2": "B2"}[serial],
				qty=sign, type_of_transaction=direction, posting_datetime=stamp, docstatus=0,
				incoming_rate=100) for serial in serials]
			bundles[name] = bundle
		with patch.object(handoff.frappe, "get_doc", side_effect=lambda dt, name: bundles[name]):
			handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			bundles["IN"].entries[0].batch_no = "B2"
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			bundles["IN"].entries[0].batch_no = "B1"
			bundles["IN"].entries[0].incoming_rate = 101
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)

	def test_zero_target_requires_exact_native_outward_draft_and_no_inward_bundle(self):
		stamp = datetime(2026, 12, 29, 8)
		self.doc.branch = "B"
		self.doc["items"][0].physical_qty = 0
		self.doc["items"][0].variance_qty = -1
		self.costs["items"][0]["variance_value"] = -100
		self.costs["net_variance_value"] = -200
		with (
			patch.object(handoff.frappe, "new_doc") as precision,
			patch.object(handoff.frappe, "get_precision", return_value=2),
		):
			precision.return_value.precision.return_value = 2
			targets = handoff.approved_serial_rows(self.doc, self.costs)
		row = frappe._dict(name="ROW", item_code="A", warehouse="W", qty=0, current_qty=2,
			valuation_rate=100, current_valuation_rate=100, use_serial_batch_fields=0,
			reconcile_all_serial_batch=1, current_serial_and_batch_bundle="OUT",
			precision=lambda field: 2)
		doc = frappe._dict(name="SR", doctype="Stock Reconciliation", purpose="Stock Reconciliation",
			company="C", retailedge_branch="B", set_warehouse="W", posting_date=stamp.date(),
			posting_time=stamp.time(), difference_amount=-200, precision=lambda field: 2, items=[row])
		bundle = frappe._dict(name="OUT", company="C", item_code="A", warehouse="W",
			voucher_type="Stock Reconciliation", voucher_no="SR", voucher_detail_no="ROW",
			posting_datetime=stamp, docstatus=0, has_serial_no=1, has_batch_no=0,
			type_of_transaction="Outward", total_qty=-2, avg_rate=100)
		entries = [
			frappe._dict(parent="OUT", parenttype="Serial and Batch Bundle", parentfield="entries",
				item_code="A", warehouse="W", voucher_type="Stock Reconciliation", serial_no=serial,
				qty=-1, type_of_transaction="Outward", posting_datetime=stamp, docstatus=0, incoming_rate=100)
			for serial in ("S1", "S2")
		]
		bundle.entries = entries
		with patch.object(handoff.frappe, "get_doc", return_value=bundle):
			handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			row.serial_and_batch_bundle = "IN"
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			row.serial_and_batch_bundle = None
			row.reconcile_all_serial_batch = 0
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			row.reconcile_all_serial_batch = 1
			entries[1].serial_no = "S3"
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			entries[1].serial_no = "S2"
			entries[1].voucher_no = "OTHER"
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			entries[1].voucher_no = None
			entries[1].incoming_rate = 90
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs)
			entries[1].incoming_rate = 100
		# Native revalidation binds each child before submission.
		with patch.object(handoff, "_lock_range", side_effect=[[bundle], entries]):
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs, locked=True)
		for entry in entries:
			entry.voucher_no = "SR"
			entry.voucher_detail_no = "ROW"
		with patch.object(handoff, "_lock_range", side_effect=[[bundle], entries]) as lock:
			handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs, locked=True)
			self.assertEqual(lock.call_count, 2)
		with patch.object(handoff, "_lock_range", side_effect=[[bundle], entries[:1]]):
			with self.assertRaises(frappe.ValidationError):
				handoff.assert_native_serial_payload(doc, self.doc, targets, self.costs, locked=True)

	def test_zero_posting_rejects_offsetting_per_serial_cost_changes(self):
		from retailedge import stock_count_serial_posting as posting

		row = frappe._dict(name="ROW", item_code="A", warehouse="W",
			current_serial_and_batch_bundle="OUT", precision=lambda field: 2)
		# Document-like object with a child-table attribute, not dict.items.
		from types import SimpleNamespace

		doc = SimpleNamespace(company="C", items=[row], precision=lambda field: 2)
		target = {"item_code": "A", "qty": 0, "valuation_rate": 100,
			"serial_no": "", "current_serials": ["S1", "S2"], "serial_rates": {"S1": 100, "S2": 100}}
		sle = frappe._dict(serial_and_batch_bundle="OUT", voucher_detail_no="ROW",
			company="C", warehouse="W", item_code="A", actual_qty=-2, stock_value_difference=-200)
		entries = [frappe._dict(serial_no=serial, incoming_rate=100, stock_value_difference=-100)
			for serial in ("S1", "S2")]
		with (
			patch.object(posting, "_voucher_rows", return_value=[sle]) as ledger,
			patch.object(posting, "_lock_range", side_effect=lambda dt, *args: [frappe._dict()] if dt == "Serial and Batch Bundle" else entries),
			patch.object(posting, "assert_serial_bundle_movement", return_value={"S1", "S2"}),
		):
			posting._assert_posted_movements(doc, [target])
			entries[0].incoming_rate, entries[0].stock_value_difference = 90, -90
			entries[1].incoming_rate, entries[1].stock_value_difference = 110, -110
			with self.assertRaises(frappe.ValidationError):
				posting._assert_posted_movements(doc, [target])
			entries[0].incoming_rate = entries[1].incoming_rate = 100
			entries[0].stock_value_difference = entries[1].stock_value_difference = -100
			ledger.return_value = [sle, frappe._dict(serial_and_batch_bundle="IN")]
			with self.assertRaises(frappe.ValidationError):
				posting._assert_posted_movements(doc, [target])

	def test_zero_target_does_not_request_retained_serial_rates(self):
		from retailedge import stock_count_serial_posting as posting

		target = {"item_code": "A", "qty": 0, "serial_no": "",
			"current_serials": ["S1", "S2"], "valuation_rate": 100, "serial_rates": {"S1": 100, "S2": 100}}
		snapshot = {"cutoff": "2026-12-29 08:00:00"}
		with patch.object(posting, "_native_serial_rates", return_value={"S1": 100, "S2": 100}) as native:
			posting._assert_costs(self.doc, [target], snapshot, posted=True)
			native.assert_not_called()
			posting._assert_costs(self.doc, [target], snapshot, posted=False)
			self.assertEqual(native.call_args.args[-1], ["S1", "S2"])

	def test_serial_linked_post_and_cancel_never_inherit_existing_gates(self):
		with (
			patch.object(service, "_linked_count", return_value=frappe._dict(stock_count="SC-1")),
			patch.object(service.frappe.db, "get_value", return_value="Serial"),
			patch.object(service, "posting_enabled", return_value=True),
			patch.object(service, "batch_posting_enabled", return_value=True),
			patch.object(service, "serial_posting_enabled", return_value=False),
			patch.object(service, "validate_linked_reconciliation") as native,
		):
			for method in (service.before_submit_linked_reconciliation, service.before_cancel_linked_reconciliation):
				with self.assertRaises(frappe.ValidationError):
					method(frappe._dict(name="SR-1"))
			native.assert_not_called()


	def test_posted_identity_check_rejects_equal_quantity_substitution(self):
		from retailedge import stock_count_serial_posting as posting

		snapshot = {"items": [{"item_code": "A", "serials": [{"serial_no": "S1", "batch_no": ""}]}]}
		posting._assert_identities(self.doc, snapshot, posted=True)
		snapshot["items"][0]["serials"][0]["serial_no"] = "S2"
		with self.assertRaises(frappe.ValidationError):
			posting._assert_identities(self.doc, snapshot, posted=True)
		with self.assertRaises(frappe.ValidationError):
			posting._assert_identities(self.doc, snapshot, posted=False)
		snapshot["items"][0]["serials"].append({"serial_no": "S1", "batch_no": ""})
		posting._assert_identities(self.doc, snapshot, posted=False)
		with self.assertRaises(frappe.ValidationError):
			posting._assert_identities(self.doc, snapshot, posted=True)

	def test_current_snapshot_reads_native_child_table_by_field_name(self):
		from retailedge import stock_count_serial_posting as posting

		self.doc.branch = "B"
		cutoff = datetime(2026, 12, 29, 8)
		with patch.object(posting, "read_serial_count_baseline", return_value={"items": []}) as reader:
			self.assertEqual(posting._current_snapshot(self.doc, cutoff=cutoff), {"items": []})
		reader.assert_called_once_with(company="C", branch="B", warehouse="W",
			as_at_date="2026-12-29", frozen_cutoff=cutoff, item_codes=["A"])

	def test_posted_cost_check_rejects_changed_retained_serial_cost(self):
		from retailedge import stock_count_serial_posting as posting

		with (
			patch.object(handoff.frappe, "new_doc") as precision,
			patch.object(handoff.frappe, "get_precision", return_value=2),
		):
			precision.return_value.precision.return_value = 2
			targets = handoff.approved_serial_rows(self.doc, self.costs)
		snapshot = {"cutoff": "2026-12-29 08:00:00"}
		with patch.object(posting, "_native_serial_rates", return_value={"S1": 100}) as native:
			posting._assert_costs(self.doc, targets, snapshot, posted=True)
			self.assertEqual(native.call_args.args[-1], ["S1"])
			native.return_value = {"S1": 99}
			with self.assertRaises(frappe.ValidationError):
				posting._assert_costs(self.doc, targets, snapshot, posted=True)
			native.return_value = {"S1": 100, "S2": 100}
			posting._assert_costs(self.doc, targets, snapshot, posted=False)

	def test_failed_gl_postcondition_does_not_persist_fingerprint(self):
		from retailedge import stock_count_serial_posting as posting

		with (
			patch.object(posting, "assert_native_serial_payload"),
			patch.object(posting, "_assert_posted_movements"),
			patch.object(posting, "_assert_gl", side_effect=frappe.ValidationError("GL mismatch")),
			patch.object(posting, "_record") as record,
			patch.object(posting.frappe.db, "set_value") as persist,
		):
			with self.assertRaises(frappe.ValidationError):
				posting.after_post(frappe._dict(docstatus=1), self.doc, [], self.costs)
			record.assert_not_called()
			persist.assert_not_called()

	def test_reversal_requires_exact_posting_fingerprint(self):
		from retailedge import stock_count_serial_posting as posting

		with (
			patch.object(posting, "_record", return_value=frappe._dict(
				serial_posted_cutoff=None, serial_posted_fingerprint=None)),
			self.assertRaises(frappe.ValidationError),
		):
			posting.before_reverse(frappe._dict(), self.doc, [], self.costs)
		with (
			patch.object(posting, "_record", return_value=frappe._dict(
				serial_posted_cutoff="2026-12-29 08:00:00", serial_posted_fingerprint="original")),
			patch.object(posting, "_current_snapshot", return_value={}),
			patch.object(posting, "_lock_valuation_configuration"),
			patch.object(posting, "lock_serial_posting_scope"),
			patch.object(posting, "read_serial_ledger_guard", return_value={"fingerprint": "changed"}),
			patch.object(posting, "_assert_posted_movements") as native,
		):
			with self.assertRaises(frappe.ValidationError):
				posting.before_reverse(frappe._dict(), self.doc, [], self.costs)
			native.assert_not_called()
