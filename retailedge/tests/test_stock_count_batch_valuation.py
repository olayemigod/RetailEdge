from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe

from retailedge import stock_count_batch_valuation as cost
from retailedge import stock_count_batch_reconciliation as handoff
from retailedge import stock_count_reconciliation as service


class TestBatchCostAndHandoff(unittest.TestCase):
	def setUp(self):
		self.doc = frappe._dict(name="SC-1", count_basis="Batch", currency="NGN", docstatus=1,
			count_status="Awaiting Reconciliation", company="Company A", branch="Branch A",
			warehouse="Warehouse A", later_movements=0, items=[
				frappe._dict(item_code="A", batch_no="A-1", system_qty=4, physical_qty=3, variance_qty=-1, counted=1),
				frappe._dict(item_code="A", batch_no="A-2", system_qty=2, physical_qty=3, variance_qty=1, counted=1),
			])
		self.valuation = {"cost_available": True, "net_variance_value": 60, "items": [
			{"item_code": "A", "batch_no": "A-1", "valuation_rate": 100},
			{"item_code": "A", "batch_no": "A-2", "valuation_rate": 160},
		]}

	def test_native_rate_requires_identity_quantity_parity_and_positive_cost(self):
		engine = frappe._dict(batchwise_valuation_batches=["A-1"],
			available_qty={"A-1": 4}, batch_avg_rate={"A-1": 100})
		with (
			patch.object(cost.frappe.db, "get_value", return_value=1),
			patch.object(cost.frappe, "get_single_value", return_value=0),
			patch.object(cost.frappe, "get_precision", return_value=2),
			patch.object(cost, "BatchNoValuation", return_value=engine) as native,
		):
			cutoff = datetime(2026, 12, 25, 23, 59, 59)
			row = self.doc["items"][0]
			self.assertEqual(cost._native_batch_rate(self.doc, row, cutoff, 4), 100)
			self.assertEqual(native.call_args.kwargs["sle"].batch_nos["A-1"].qty, -4)
			self.assertEqual(native.call_args.kwargs["sle"].posting_datetime, cutoff)
			self.assertIsNone(cost._native_batch_rate(self.doc, row, cutoff, 0))
			engine.batch_avg_rate["A-1"] = -5
			self.assertIsNone(cost._native_batch_rate(self.doc, row, cutoff, 4))
			engine.available_qty["A-1"] = 3
			with self.assertRaises(frappe.ValidationError):
				cost._native_batch_rate(self.doc, row, cutoff, 4)
			with patch.object(cost.frappe, "get_single_value", return_value=1):
				self.assertIsNone(cost._native_batch_rate(self.doc, row, cutoff, 4))

	def test_batch_targets_keep_equal_net_differences_and_reject_mismatched_valuation(self):
		rows = handoff.approved_batch_rows(self.doc, self.valuation)
		self.assertEqual([(r["batch_no"], r["qty"], r["valuation_rate"]) for r in rows],
			[("A-1", 3, 100), ("A-2", 3, 160)])
		self.valuation["items"][1]["batch_no"] = "A-1"
		with self.assertRaises(frappe.ValidationError):
			handoff.approved_batch_rows(self.doc, self.valuation)

	def test_batch_posting_never_inherits_ordinary_gate(self):
		with (
			patch.object(service, "_linked_count", return_value=frappe._dict(stock_count="SC-1")),
			patch.object(service.frappe.db, "get_value", return_value="Batch"),
			patch.object(service, "posting_enabled", return_value=True),
			patch.object(service, "batch_posting_enabled", return_value=False),
			patch.object(service, "validate_linked_reconciliation") as ordinary,
		):
			for action in (service.before_submit_linked_reconciliation, service.before_cancel_linked_reconciliation):
				with self.assertRaises(frappe.ValidationError):
					action(frappe._dict(name="SR-1"))
			ordinary.assert_not_called()

	def test_untrusted_batch_handoff_link_cannot_be_inserted(self):
		with (
			patch.object(handoff.frappe.db, "get_value", return_value="Batch"),
			patch.object(handoff, "can_prepare_batch_handoff", return_value=True),
			self.assertRaises(frappe.PermissionError),
		):
			handoff.validate_new_batch_handoff(frappe._dict(stock_count="SC-1",
				stock_reconciliation="SR-1", created_by=frappe.session.user))
