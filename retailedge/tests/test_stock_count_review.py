from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge import stock_count_access as access
from retailedge.stock_count_review import approve_saved_count


class TestStockCountAccess(unittest.TestCase):
	def test_roles_and_cost_policy(self):
		with (
			patch.object(access.frappe, "get_roles", return_value=["Stock User"]),
			patch.object(access, "should_hide_cost_price", return_value=False),
			patch.object(access.frappe, "has_permission", return_value=True),
			patch.object(access, "get_permitted_fields", return_value=["qty_after_transaction", "valuation_rate"]),
			patch.object(access, "get_user_permissions", return_value={}),
		):
			self.assertTrue(access.can_access("counter@example.com"))
			with patch.object(access, "should_hide_cost_price", return_value=True):
				self.assertTrue(access.can_access("counter@example.com"))
				self.assertFalse(access.can_view_valuation("counter@example.com"))
			with patch.object(access, "get_permitted_fields", return_value=["qty_after_transaction"]):
				self.assertTrue(access.can_access("counter@example.com"))
				self.assertFalse(access.can_view_valuation("counter@example.com"))
			with patch.object(access, "get_user_permissions", return_value={"Item": [{"doc": "A"}]}):
				self.assertFalse(access.can_access("counter@example.com"))
			with patch.object(access.frappe, "get_roles", return_value=["Sales User"]):
				self.assertFalse(access.can_access("counter@example.com"))

	def test_scope_requires_exact_unambiguous_branch_warehouse_mapping(self):
		with (
			patch.object(access.frappe, "has_permission", return_value=True),
			patch.object(access, "get_operational_branch_scope", return_value={"restricted": True, "allowed_branches": ["Branch A"]}),
			patch.object(access, "_readable_names", return_value=["Warehouse A", "Warehouse B", "Ambiguous", "Explicit B"]),
			patch.object(access, "get_enabled_branch_profiles", return_value=[{"branch": "Branch A"}, {"branch": "Branch B"}]),
			patch.object(access, "get_branch_warehouses", side_effect=lambda company, branch: {
				"Branch A": {"Warehouse A", "Ambiguous", "Explicit B"},
				"Branch B": {"Warehouse B", "Ambiguous", "Explicit B"},
			}[branch]),
			patch.object(access, "resolve_branch_from_warehouse", side_effect=lambda warehouse, company: {
				"branch": "Branch B" if warehouse == "Explicit B" else None,
			}),
		):
			self.assertEqual(access._scope_locations("Company A", "counter@example.com"), {"Branch A": {"Warehouse A"}})

	def test_direct_scope_and_no_mutation_of_approved_count(self):
		doc = frappe._dict(doctype=access.COUNT, company="Company A", branch="Branch A",
			warehouse="Warehouse A", docstatus=0, quantity_only=1)
		with (
			patch.object(access, "can_access", return_value=True),
			patch.object(access, "can_view_valuation", return_value=True),
			patch.object(access, "_scope_locations", return_value={"Branch A": {"Warehouse A"}}),
		):
			self.assertTrue(access.has_permission(doc, ptype="read", user="counter@example.com"))
			self.assertFalse(access.has_permission(doc, ptype="share", user="counter@example.com"))
			doc.warehouse = "Warehouse B"
			self.assertFalse(access.has_permission(doc, ptype="read", user="counter@example.com"))
			doc.warehouse = "Warehouse A"
			doc.branch = "Branch B"
			self.assertFalse(access.has_permission(doc, ptype="read", user="counter@example.com"))
			doc.branch = "Branch A"
			doc.docstatus = 1
			self.assertTrue(access.has_permission(doc, ptype="read", user="counter@example.com"))
			self.assertFalse(access.has_permission(doc, ptype="write", user="counter@example.com"))

	def test_list_and_standalone_child_queries_fail_closed(self):
		with patch.object(access, "can_access", return_value=False):
			self.assertEqual(access.get_permission_query_conditions("hidden@example.com"), "1=0")
		with (
			patch.object(access, "can_access", return_value=True),
			patch.object(access, "can_view_valuation", return_value=True),
			patch.object(access, "_readable_names", return_value=["Company A"]),
			patch.object(access, "_scope_locations", return_value={"Branch A": {"Warehouse A"}}),
		):
			query = access.get_permission_query_conditions("counter@example.com")
			self.assertIn("Company A", query)
			self.assertIn("Branch A", query)
			self.assertIn("Warehouse A", query)
		self.assertEqual(access.get_child_permission_query_conditions("counter@example.com"), "1=0")

	def test_document_shares_are_not_supported(self):
		with self.assertRaises(frappe.ValidationError):
			access.reject_count_share(frappe._dict(share_doctype=access.COUNT))


class TestStockCountReview(unittest.TestCase):
	def _count(self, qty=5, later=0, cost=1):
		row = frappe._dict(item_code="A", stock_uom="Nos", counted=1, physical_qty=qty,
			system_qty=5, variance_qty=qty - 5, reason="Stock damaged" if qty != 5 else "",
			counted_by="counter@example.com", counted_on="2026-12-25 15:00:00")
		return frappe._dict(doctype=access.COUNT, name="SC-1", company="Company A",
			branch="Branch A", warehouse="Warehouse A", as_at_date="2026-12-25",
			baseline_cutoff="2026-12-25 23:59:59.999999", ledger_fingerprint="fingerprint",
			count_status="Ready for Review", items=[row], items_counted=1, variance_items=int(qty != 5),
			later_movements=later, cost_available=cost, docstatus=0, notes="", evidence="")

	def _approve(self, doc, previous, allowed=True, user="reviewer@example.com"):
		with (
			patch("retailedge.stock_count_review.can_view_valuation", return_value=allowed),
			patch("retailedge.stock_count_review.frappe.has_permission", return_value=allowed),
			patch("retailedge.stock_count_review.frappe.session", frappe._dict(user=user)),
		):
			approve_saved_count(doc, previous, valuation_available=bool(doc.cost_available))

	def test_balanced_closes_and_discrepancy_retains_review_status(self):
		for qty, later, cost, expected in (
			(5, 0, 1, "Balanced"),
			(3, 0, 1, "Awaiting Reconciliation"),
			(3, 1, 1, "Movement Review Required"),
			(3, 0, 0, "Valuation Review Required"),
		):
			with self.subTest(expected=expected):
				doc, previous = self._count(qty, later, cost), self._count(qty, later, cost)
				self._approve(doc, previous)
				self.assertEqual(doc.count_status, expected)
				self.assertEqual(doc.approved_by, "reviewer@example.com")
				self.assertTrue(doc.approved_on)

	def test_review_requires_native_submit_and_separate_reviewer(self):
		with self.assertRaises(frappe.PermissionError):
			self._approve(self._count(), self._count(), allowed=False)
		with self.assertRaises(frappe.PermissionError):
			self._approve(self._count(), self._count(), user="counter@example.com")

	def test_unsaved_incomplete_or_changed_evidence_cannot_approve(self):
		with self.assertRaises(frappe.ValidationError):
			self._approve(self._count(), None)
		for field, value in (("ledger_fingerprint", "changed"), ("notes", "changed")):
			doc, previous = self._count(), self._count()
			doc[field] = value
			with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
				self._approve(doc, previous)
		doc, previous = self._count(3), self._count(3)
		doc.get("items")[0].reason = ""
		with self.assertRaises(frappe.ValidationError):
			self._approve(doc, previous)
		doc, previous = self._count(), self._count()
		doc.get("items")[0].counted = 0
		with self.assertRaises(frappe.ValidationError):
			self._approve(doc, previous)


class TestStockCountNativePermissionMetadata(unittest.TestCase):
	def test_synced_native_role_matrix(self):
		# Exercise the actual installed DocType permission rows and the native
		# role evaluator, without creating users or modifying site permissions.
		from frappe import permissions

		meta = frappe.get_meta(access.COUNT)
		self.assertTrue(meta.is_submittable)
		self.assertTrue(meta.track_changes)
		for role, create, write, submit in (
			("Stock User", 1, 1, 0),
			("Stock Manager", 1, 1, 1),
			("System Manager", 1, 1, 1),
			("RetailEdgeAuditor", 0, 0, 0),
			("Sales User", 0, 0, 0),
		):
			with (
				self.subTest(role=role),
				patch.object(permissions, "get_roles", return_value=[role]),
			):
				rights = permissions.get_role_permissions(
					meta, user=f"stock-count-role-matrix-{role}@example.invalid", debug=True,
				)
				self.assertEqual(int(bool(rights.get("read"))), int(role != "Sales User"))
				for action, expected in (("create", create), ("write", write), ("submit", submit)):
					self.assertEqual(int(bool(rights.get(action))), expected)
				for action in ("cancel", "amend", "delete", "share", "export", "print"):
					self.assertFalse(rights.get(action), action)

	def test_child_and_parent_hooks_registered(self):
		query_hooks = frappe.get_hooks("permission_query_conditions")
		document_hooks = frappe.get_hooks("has_permission")
		self.assertIn("retailedge.stock_count_access.get_permission_query_conditions", query_hooks[access.COUNT])
		self.assertIn("retailedge.stock_count_access.get_child_permission_query_conditions", query_hooks[access.COUNT_ITEM])
		self.assertIn("retailedge.stock_count_access.has_permission", document_hooks[access.COUNT])


class TestStockCountQuantityOnlyAccess(unittest.TestCase):
	def test_cost_hidden_user_can_read_new_but_not_legacy_count(self):
		doc = frappe._dict(company="Company A", branch="Branch A", warehouse="Warehouse A", quantity_only=1)
		with (
			patch.object(access, "can_access", return_value=True),
			patch.object(access, "can_view_valuation", return_value=False),
			patch.object(access, "_scope_locations", return_value={"Branch A": {"Warehouse A"}}),
			patch.object(access, "_readable_names", return_value=["Company A"]),
		):
			self.assertTrue(access.has_permission(doc, ptype="read", user="counter@example.com"))
			self.assertTrue(access.has_permission(doc, ptype="write", user="counter@example.com"))
			self.assertFalse(access.has_permission(doc, ptype="submit", user="counter@example.com"))
			self.assertIn("quantity_only", access.get_permission_query_conditions("counter@example.com"))
			doc.quantity_only = 0
			self.assertFalse(access.has_permission(doc, ptype="read", user="counter@example.com"))
			self.assertFalse(access.has_permission(doc, ptype="write", user="counter@example.com"))

	def test_monetary_schema_is_separate(self):
		for doctype, fields in (
			(access.COUNT, ("shortage_value", "excess_value", "net_variance_value", "cost_available")),
			(access.COUNT_ITEM, ("valuation_rate", "variance_value")),
		):
			for field in fields:
				self.assertFalse(frappe.get_meta(doctype).has_field(field))
		valuation = frappe.get_meta(access.COUNT_VALUATION)
		self.assertTrue(valuation.has_field("net_variance_value"))
		self.assertTrue(valuation.get_field("stock_count").unique)
		self.assertFalse(valuation.permissions)
