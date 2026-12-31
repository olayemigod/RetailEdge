"""Bulk service contracts: no accounting mutation until a scoped item request."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from retailedge import cashier_expense_bulk_posting as bulk

DATE = "2026-12-30"
IDENTITY = {"user": "accounts@example.invalid", "sid_hash": "session"}
SCOPE = {"company": "Demo", "branch": "HQ", "docstatus": 1, "expense_date": ["between", [DATE, DATE]]}
CONTEXT = {"company": "Demo", "branch": "HQ", "company_wide": False}


def expense(name, **changes):
	doc = SimpleNamespace(
		name=name,
		company="Demo",
		branch="HQ",
		docstatus=1,
		modified="2026-12-30 10:00:00",
		expense_date=DATE,
		expense_category="Transport",
		expense_status="Submitted",
		ledger_status="Pending Ledger",
		posting_reference="",
		amount=100,
		has_permission=lambda p: True,
	)
	for key, value in changes.items():
		setattr(doc, key, value)
	return doc


class TestBulkCashierPosting(unittest.TestCase):
	def setUp(self):
		self.docs = {"a": expense("a"), "b": expense("b"), "c": expense("c", expense_status="Rejected")}
		self.cache = {}
		self.context = dict(CONTEXT)
		self.scope = dict(SCOPE)
		self.identity = dict(IDENTITY)
		self.calls = []
		self.ready = True
		self.permitted = True
		self.settings = {
			"enabled": True,
			"posting_mode": "Direct Posting",
			"posting_roles": {"Accounts Manager"},
		}
		self.preview = {
			"posting_ready": True,
			"debit_account": "Expense",
			"credit_account": "Cash",
			"cost_center": "Main",
			"preview_lines": [],
			"remarks": "Expense",
		}
		self.access = patch.object(bulk, "_assert_access", return_value=None)
		self.access.start()
		self.addCleanup(self.access.stop)
		for key, fn in {
			"_identity": lambda: self.identity.copy(),
			"_scope": lambda *args: (dict(self.scope), dict(self.context)),
			"get_effective_cashier_expense_posting_settings": lambda doc: self.settings,
			"get_cashier_expense_posting_permissions": lambda *args, **kwargs: {"can_post": self.permitted},
			"_posting_permission_block_reason": lambda perms: "Permission denied",
			"_posting_reference_state": lambda doc: {
				"exists": bool(doc.posting_reference),
				"submitted": bool(doc.posting_reference),
			},
			"_lock_cashier_expense": lambda name: self.calls.append(("lock", name)),
			"build_cashier_expense_posting_preview": lambda doc: {
				**self.preview,
				"posting_ready": self.ready,
			},
			"post_cashier_expense_to_accounts": self.post,
		}.items():
			p = patch.object(bulk, key, side_effect=fn)
			p.start()
			self.addCleanup(p.stop)
		cache = SimpleNamespace(
			set_value=lambda k, v, **kwargs: self.cache.update({k: v}), get_value=self.cache.get
		)
		db = SimpleNamespace(get_value=lambda *args: "NGN")
		for key, value in {
			"cache": cache,
			"db": db,
			"get_list": self.get_list,
			"get_doc": self.get_doc,
		}.items():
			p = patch.object(bulk.frappe, key, value)
			p.start()
			self.addCleanup(p.stop)

	def get_list(self, doctype, filters, fields, **kwargs):
		return [
			frappe._dict(name=name)
			for name in self.docs
			if not filters.get("name") or filters["name"] == name
		]

	def get_doc(self, doctype, name, **kwargs):
		return self.docs[name]

	def post(self, name, *, expected_modified):
		self.calls.append(("post", name, expected_modified))
		self.docs[name].posting_reference = "JE-" + name
		self.docs[name].ledger_status = "Posted"
		return {"posted": True, "expense_name": name, "posting_reference": "JE-" + name}

	def plan(self):
		return bulk.preview_bulk_cashier_expense_posting("Demo", DATE, DATE, "HQ")

	def confirm(self, names=("a", "b")):
		return bulk.confirm_bulk_cashier_expense_posting(self.plan()["preview_token"], list(names))[
			"execution_token"
		]

	def test_preview_is_read_only_and_blocked_row_not_in_plan(self):
		plan = self.plan()
		self.assertEqual((plan["eligible_count"], plan["blocked_count"]), (2, 1))
		self.assertEqual(self.calls, [])
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item(plan["preview_token"], "c")
		self.assertEqual(self.calls, [])

	def test_confirmation_restricts_the_exact_selected_expenses(self):
		plan = self.plan()
		with self.assertRaises(frappe.PermissionError):
			bulk.confirm_bulk_cashier_expense_posting(plan["preview_token"], ["a", "c"])
		with self.assertRaises(frappe.ValidationError):
			bulk.confirm_bulk_cashier_expense_posting(plan["preview_token"], ["a", "a"])
		token = self.confirm(("a",))
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item(token, "b")
		self.assertFalse(self.calls)

	def test_selected_item_independent_then_replayed_without_second_post(self):
		token = self.confirm()
		result = bulk.post_bulk_cashier_expense_item(token, "a")
		self.assertTrue(result["posted"])
		self.assertEqual(self.docs["b"].posting_reference, "")
		self.assertTrue(bulk.post_bulk_cashier_expense_item(token, "a")["idempotent"])
		self.assertEqual(
			[call for call in self.calls if call[0] == "post"], [("post", "a", self.docs["a"].modified)]
		)

	def test_tampered_expired_other_user_and_other_session_denied(self):
		token = self.confirm()
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item("f" * 64, "a")
		self.identity["sid_hash"] = "different"
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item(token, "a")
		self.identity = dict(IDENTITY, user="another@example.invalid")
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item(token, "a")
		self.assertEqual(self.calls, [])

	def test_scope_change_denied_before_lock(self):
		token = self.confirm()
		self.context["branch"] = "East"
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item(token, "a")
		self.assertEqual(self.calls, [])

	def test_changed_revision_amount_account_or_permission_denied(self):
		for mutation, reset in (
			(
				lambda: setattr(self.docs["a"], "modified", "later"),
				lambda: setattr(self.docs["a"], "modified", "2026-12-30 10:00:00"),
			),
			(lambda: setattr(self.docs["a"], "amount", 200), lambda: setattr(self.docs["a"], "amount", 100)),
			(
				lambda: self.preview.update(credit_account="Other"),
				lambda: self.preview.update(credit_account="Cash"),
			),
			(lambda: setattr(self, "permitted", False), lambda: setattr(self, "permitted", True)),
		):
			token = self.confirm()
			mutation()
			with self.assertRaises(frappe.ValidationError):
				bulk.post_bulk_cashier_expense_item(token, "a")
			reset()
		self.assertFalse(any(call[0] == "post" for call in self.calls))

	def test_inconsistent_posted_reference_never_eligible_or_reposted(self):
		self.docs["a"].posting_reference = "JE-a"
		self.docs["a"].ledger_status = "Pending Ledger"
		plan = self.plan()
		row = next(r for r in plan["rows"] if r["name"] == "a")
		self.assertEqual(row["state"], "Blocked")
		with self.assertRaises(frappe.PermissionError):
			bulk.post_bulk_cashier_expense_item(plan["preview_token"], "a")
		self.assertEqual(self.calls, [])

	def test_more_than_cap_aborts_without_partial_preview(self):
		self.docs = {str(i): expense(str(i)) for i in range(bulk.MAX_ROWS + 1)}
		with self.assertRaises(frappe.ValidationError):
			self.plan()
		self.assertFalse(self.cache)
		self.assertFalse(self.calls)


class TestScope(unittest.TestCase):
	@patch.object(bulk, "get_operating_context", return_value={"company": "Demo", "company_wide": True})
	@patch.object(bulk, "apply_cashier_expense_read_scope")
	def test_explicit_branch_is_never_broadened(self, scope, context):
		scope.return_value = {"company": "Demo", "docstatus": 1, "expense_date": ["between", [DATE, DATE]]}
		result, _ = bulk._scope("Demo", "HQ", DATE, DATE)
		self.assertEqual(result["branch"], "HQ")
		scope.return_value = {**scope.return_value, "branch": ["in", ["East", "West"]]}
		with self.assertRaises(frappe.PermissionError):
			bulk._scope("Demo", "HQ", DATE, DATE)
		scope.return_value = {**scope.return_value, "company": "Other"}
		with self.assertRaises(frappe.PermissionError):
			bulk._scope("Demo", "HQ", DATE, DATE)


class TestBulkUIContract(unittest.TestCase):
	def test_both_entry_points_and_explicit_confirmation(self):
		from pathlib import Path

		root = Path(__file__).resolve().parents[1] / "public/js"
		for path in ("expense_review/ExpenseReviewReport.vue", "expense_register/ExpenseRegisterReport.vue"):
			source = (root / path).read_text()
			self.assertIn("BulkCashierPostingDialog", source)
			self.assertIn("canBulkPost", source)
			self.assertIn("appliedFilters", source)
		dialog = (root / "expense_review/BulkCashierPostingDialog.vue").read_text()
		for token in (
			"frappe.confirm(",
			"confirm_bulk_cashier_expense_posting",
			"execution_token",
			"for (const name of names)",
			"Outcome unknown",
			"Stop after current expense",
		):
			self.assertIn(token, dialog)
		self.assertNotIn("Promise.all(", dialog)
