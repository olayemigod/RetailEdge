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

	def test_draft_requires_complete_homogeneous_partial_serial_only_target(self):
		with patch.object(handoff.frappe, "new_doc") as precision:
			precision.return_value.precision.return_value = 2
			rows = handoff.approved_serial_rows(self.doc, self.costs)
			self.assertEqual(rows, [{"item_code": "A", "warehouse": "W", "qty": 1,
				"system_qty": 2, "valuation_rate": 100, "serial_no": "S1",
				"current_serials": ["S1", "S2"], "use_serial_batch_fields": 1}])
			self.costs["items"][0]["valuation_rate"] = 150
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))
			self.costs["items"][0]["valuation_rate"] = 100
			self.doc["items"][0].batch_no = "B1"
			self.costs["items"][0]["batch_no"] = "B1"
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))
			self.doc["items"][0].batch_no = self.costs["items"][0]["batch_no"] = ""
			self.doc["items"][0].physical_qty = 0
			self.doc["items"][0].variance_qty = -1
			self.costs["items"][0]["variance_value"] = -100
			self.costs["net_variance_value"] = -200
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))
			self.costs["items"].pop()
			self.assertIsNone(handoff.serial_draft_targets(self.doc, self.costs))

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

		with patch.object(handoff.frappe, "new_doc") as precision:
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
