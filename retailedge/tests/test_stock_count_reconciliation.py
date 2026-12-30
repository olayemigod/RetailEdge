from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import frappe

from retailedge import stock_count_reconciliation as service
from retailedge import stock_count_posting_settings as posting


class TestStockCountReconciliation(unittest.TestCase):
	def setUp(self):
		self.count = frappe._dict(
			name="SC-1", company="Company A", branch="Branch A", warehouse="Warehouse A",
			as_at_date="2026-12-25", baseline_cutoff="2026-12-25 23:59:59.999999",
			ledger_fingerprint="guard", docstatus=1, count_status="Awaiting Reconciliation",
			later_movements=0,
			items=[
				frappe._dict(item_code="A", counted=1, physical_qty=0, system_qty=5, variance_qty=-5),
				frappe._dict(item_code="B", counted=1, physical_qty=8, system_qty=5, variance_qty=3),
				frappe._dict(item_code="C", counted=1, physical_qty=5, system_qty=5, variance_qty=0),
			],
		)
		self.valuation = {"cost_available": True, "items": [
			{"item_code": code, "valuation_rate": 10} for code in ("A", "B", "C")
		]}

	def test_only_discrepancies_and_absolute_target_quantities(self):
		rows = service._approved_rows(self.count, self.valuation)
		self.assertEqual([(r["item_code"], r["qty"]) for r in rows], [("A", 0), ("B", 8)])
		self.assertTrue(all(r["valuation_rate"] == 10 for r in rows))

	def test_balanced_stale_unapproved_missing_rate_are_rejected(self):
		for changes in (
			{"count_status": "Balanced"}, {"docstatus": 0},
			{"later_movements": 1}, {"count_status": "Valuation Review Required"},
		):
			with self.subTest(changes=changes), self.assertRaises(frappe.ValidationError):
				service._approved_rows(frappe._dict(self.count, **changes), self.valuation)
		self.valuation["items"][0]["valuation_rate"] = 0
		with self.assertRaises(frappe.ValidationError):
			service._approved_rows(self.count, self.valuation)

	def _native_doc(self):
		doc = frappe._dict(
			name="SR-1", company=self.count.company, retailedge_branch=self.count.branch,
			purpose=service.NATIVE, posting_date="2026-12-26", posting_time="10:00:00",
			set_posting_time=1, items=[],
		)
		for source in service._approved_rows(self.count, self.valuation):
			row = frappe._dict(
				item_code=source["item_code"], warehouse=source["warehouse"],
				qty=source["qty"], valuation_rate=source["valuation_rate"],
				current_qty=source["system_qty"],
			)
			row.precision = lambda field: 2
			doc.get("items").append(row)
		return doc

	def test_native_payload_tampering_is_rejected(self):
		expected = service._approved_rows(self.count, self.valuation)
		service._assert_native_payload(self._native_doc(), self.count, expected)
		for field, value in (
			("qty", 1), ("valuation_rate", 12), ("warehouse", "Other"),
			("current_qty", 2), ("allow_zero_valuation_rate", 1), ("batch_no", "X"),
		):
			doc = self._native_doc()
			doc.get("items")[0][field] = value
			with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
				service._assert_native_payload(doc, self.count, expected)
		doc = self._native_doc()
		doc.get("items").pop()
		with self.assertRaises(frappe.ValidationError):
			service._assert_native_payload(doc, self.count, expected)

	def test_stale_guard_or_later_movement_blocks_draft(self):
		with (
			patch.object(service, "read_count_baseline", return_value={}),
			patch.object(service, "read_ledger_guard", return_value={"fingerprint": "other", "later_movements": False}),
			self.assertRaises(frappe.ValidationError),
		):
			service._verify_current_evidence(self.count)
		with (
			patch.object(service, "read_count_baseline", return_value={}),
			patch.object(service, "read_ledger_guard", return_value={"fingerprint": "guard", "later_movements": True}),
			self.assertRaises(frappe.ValidationError),
		):
			service._verify_current_evidence(self.count)

	def test_retry_returns_existing_draft_without_insert(self):
		with (
			patch.object(service, "_load_count", return_value=self.count) as load,
			patch.object(service, "_existing_handoff", return_value="SR-1"),
			patch.object(service, "_response", return_value={"name": "SR-1", "existing": True}) as response,
			patch.object(service.frappe, "new_doc") as new_doc,
		):
			result = service.create_reconciliation_draft("SC-1")
		load.assert_called_once_with("SC-1", lock=True)
		response.assert_called_once_with("SR-1", existing=True)
		self.assertTrue(result["existing"])
		new_doc.assert_not_called()

	def test_create_requires_native_permission_before_insert(self):
		with (
			patch.object(service, "_load_count", return_value=self.count),
			patch.object(service, "_existing_handoff", return_value=None),
			patch.object(service.frappe, "has_permission", return_value=False),
			patch.object(service.frappe, "new_doc") as new_doc,
			self.assertRaises(frappe.PermissionError),
		):
			service.create_reconciliation_draft("SC-1")
		new_doc.assert_not_called()

	def test_native_draft_and_private_link_are_created_once(self):
		doc = MagicMock()
		doc.name = "SR-1"
		doc.meta.has_field.return_value = True
		link = MagicMock()
		with (
			patch.object(service, "_load_count", return_value=self.count),
			patch.object(service, "_existing_handoff", return_value=None),
			patch.object(service, "_require_native"),
			patch.object(service, "get_approved_valuation", return_value=self.valuation),
			patch.object(service, "_verify_current_evidence") as verify,
			patch.object(service, "_assert_native_payload"),
			patch.object(service.frappe, "new_doc", return_value=doc),
			patch.object(service.frappe, "get_doc", return_value=link) as get_doc,
			patch.object(service, "_response", return_value={"name": "SR-1", "existing": False}),
		):
			service.create_reconciliation_draft("SC-1")
		doc.insert.assert_called_once_with()
		doc.submit.assert_not_called()
		self.assertEqual(doc.append.call_count, 2)
		self.assertEqual(verify.call_count, 2)
		self.assertEqual(get_doc.call_args.args[0]["stock_count"], "SC-1")
		self.assertEqual(get_doc.call_args.args[0]["stock_reconciliation"], "SR-1")
		link.insert.assert_called_once_with(ignore_permissions=True)

	def test_linked_submit_and_removal_block_but_other_native_docs_unaffected(self):
		doc = self._native_doc()
		with (
			patch.object(service, "_linked_count", return_value=None),
			patch.object(service, "validate_linked_reconciliation") as validate,
		):
			service.before_submit_linked_reconciliation(doc)
			service.prevent_linked_removal(doc)
		validate.assert_not_called()
		with (
			patch.object(service, "_linked_count", return_value=frappe._dict(stock_count="SC-1")),
			patch.object(service, "posting_enabled", return_value=False),
			patch.object(service, "validate_linked_reconciliation") as validate,
			self.assertRaises(frappe.ValidationError),
		):
			service.before_submit_linked_reconciliation(doc)
		validate.assert_called_once_with(doc)
		with (
			patch.object(service, "_linked_count", return_value=frappe._dict(stock_count="SC-1")),
			self.assertRaises(frappe.ValidationError),
		):
			service.prevent_linked_removal(doc)

	def test_handoff_uniqueness_and_native_hooks(self):
		meta = frappe.get_meta(service.HANDOFF)
		for field in ("stock_count", "stock_reconciliation"):
			self.assertTrue(meta.get_field(field).unique)
		self.assertFalse(meta.permissions)
		hooks = frappe.get_hooks("doc_events")[service.NATIVE]
		for event in ("validate", "before_submit", "before_cancel", "on_trash"):
			self.assertTrue(any("stock_count_reconciliation" in handler for handler in hooks[event]))


	def test_posting_preference_default_and_explicit_site_override(self):
		with (
			patch.dict(frappe.conf),
			patch.object(frappe, "get_meta") as meta,
			patch.object(frappe.db, "get_single_value") as read,
		):
			frappe.conf.pop(posting.POSTING_CONFIG, None)
			meta.return_value.has_field.return_value = False
			self.assertFalse(service.posting_enabled())
			read.assert_not_called()
			meta.return_value.has_field.return_value = True
			read.return_value = None
			self.assertFalse(service.posting_enabled())
			read.return_value = 1
			self.assertTrue(service.posting_enabled(lock=True))
			read.assert_called_with(posting.RETAILEDGE_SETTINGS_DOCTYPE, posting.POSTING_FIELD, cache=False, for_update=True)
			read.reset_mock()
			frappe.conf[posting.POSTING_CONFIG] = 0
			self.assertFalse(service.posting_enabled())
			frappe.conf[posting.POSTING_CONFIG] = 1
			self.assertTrue(service.posting_enabled())
			frappe.conf[posting.POSTING_CONFIG] = "invalid"
			self.assertFalse(service.posting_enabled())
			frappe.conf[posting.POSTING_CONFIG] = "1.5"
			self.assertFalse(service.posting_enabled())
			read.assert_not_called()

	def test_stock_permission_cannot_become_settings_authority(self):
		with (
			patch.dict(frappe.session, {"user": "stock-user@example.invalid"}),
			patch.object(frappe, "get_roles", return_value=["Stock Manager"]),
			patch.object(frappe, "has_permission", return_value=True),
			self.assertRaises(frappe.PermissionError),
		):
			posting.require_posting_preference_change()

	def test_release_gate_requires_current_lock_and_native_submit(self):
		doc = self._native_doc()
		with (
			patch.object(service, "_linked_count", return_value=frappe._dict(stock_count="SC-1")),
			patch.object(service, "posting_enabled", return_value=True),
			patch.object(service, "_require_native") as require,
			patch.object(service, "validate_linked_reconciliation") as validate,
		):
			service.before_submit_linked_reconciliation(doc)
		require.assert_called_once_with("submit", doc)
		validate.assert_called_once_with(doc, lock=True)

	def test_locked_verification_uses_current_read(self):
		snapshot = {"items": [{"item_code": "A"}]}
		with (
			patch.object(service, "read_count_baseline", return_value=snapshot),
			patch.object(service, "lock_ledger_ranges") as lock,
			patch.object(service, "read_ledger_guard", return_value={"fingerprint": "guard", "later_movements": False}) as read,
		):
			service._verify_current_evidence(self.count, lock=True)
		lock.assert_called_once_with(snapshot)
		read.assert_called_once_with(snapshot, locked=True)
