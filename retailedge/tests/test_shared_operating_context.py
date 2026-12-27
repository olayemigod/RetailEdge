from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

PATH = Path(__file__).resolve().parents[1] / "operating_context.py"


class TestSharedRetailOperatingContext(unittest.TestCase):
	"""Exercise the real context resolver with mocked session and permission boundaries."""

	def setUp(self):
		self.user = "qa@example.com"
		self.shared = {"company": "QA", "branch": "EAST"}
		self.cached = {"company": "QA", "branch": "HQ", "company_wide": False}
		self.blockers = []
		self.provider = Mock(side_effect=lambda product, user: self.shared)
		self.hooks = Mock(return_value=["foundation.current"])
		self.throw = Mock(side_effect=PermissionError)
		self.flags = SimpleNamespace()
		self.validate = Mock(
			side_effect=lambda company, branch, user, throw: {
				"allowed": True,
				"company": company,
				"branch": branch,
			}
		)
		self.env = {
			"Any": object,
			"_": lambda value: value,
			"frappe": SimpleNamespace(
				session=SimpleNamespace(user=self.user),
				flags=self.flags,
				get_hooks=self.hooks,
				get_attr=Mock(return_value=self.provider),
				throw=self.throw,
				PermissionError=PermissionError,
			),
			"_read_session_context": Mock(side_effect=lambda: self.cached),
			"_read_cached_context": Mock(return_value={}),
			"_clear_session_context": Mock(),
			"_clear_cached_context": Mock(),
			"_write_session_context": Mock(),
			"_write_cached_context": Mock(),
			"_validate_context": self.validate,
			"_validate_company_wide_context": Mock(
				side_effect=lambda company, user, throw: {
					"allowed": True,
					"company": company,
					"company_wide": True,
				}
			),
			"_build_context": Mock(side_effect=lambda **kwargs: kwargs),
			"_resolve_fallback_context": Mock(
				side_effect=lambda company, user: {"company": company, "branch": "FALLBACK"}
			),
			"_get_switch_blockers": Mock(side_effect=lambda **kwargs: self.blockers),
			"_clean": lambda value: str(value or "").strip(),
		}
		names = {
			"get_operating_context",
			"_resolve_shared_operating_context",
			"_context_switch_blocker",
			"_assert_switch_safe",
		}
		functions = [
			node
			for node in ast.parse(PATH.read_text()).body
			if isinstance(node, ast.FunctionDef) and node.name in names
		]
		for function in functions:
			function.decorator_list = []
		exec(compile(ast.Module(body=functions, type_ignores=[]), str(PATH), "exec"), self.env)
		self.read = self.env["get_operating_context"]

	def tearDown(self):
		self.env["_write_session_context"].assert_not_called()
		self.env["_write_cached_context"].assert_not_called()

	def test_shared_branch_supersedes_stale_native(self):
		self.assertEqual(self.read()["branch"], "EAST")
		self.provider.assert_called_once_with("retailedge", user=self.user)
		self.validate.assert_called_once_with(company="QA", branch="EAST", user=self.user, throw=False)
		self.assertEqual(self.cached["branch"], "HQ")

	def test_reverse(self):
		self.shared["branch"] = "HQ"
		self.cached["branch"] = "EAST"
		self.assertEqual(self.read()["branch"], "HQ")

	def test_shared_provider_unconfigured(self):
		self.hooks.return_value = []
		self.assertEqual(self.read()["branch"], "HQ")
		self.provider.assert_not_called()

	def test_disabled_or_no_shared_selection(self):
		self.shared = None
		self.assertEqual(self.read()["branch"], "HQ")

	def test_revoked_shared_branch(self):
		self.validate.side_effect = lambda company, branch, user, throw: {
			"allowed": branch == "HQ",
			"company": company,
			"branch": branch,
		}
		self.assertEqual(self.read()["branch"], "HQ")

	def test_explicit_other_company(self):
		self.assertEqual(self.read("OTHER")["company"], "OTHER")
		self.assertEqual(self.read("OTHER")["branch"], "FALLBACK")

	def test_explicit_same_company(self):
		self.assertEqual(self.read("QA")["branch"], "EAST")

	def test_open_shift_preserved(self):
		self.blockers = [{"company": "QA", "branch": "HQ", "message": "Close shift"}]
		result = self.read()
		self.assertEqual(result["branch"], "HQ")
		self.assertEqual(result["shared_branch_blocker"], "Close shift")
		with self.assertRaises(PermissionError):
			self.env["_assert_switch_safe"](company="QA", branch="EAST", user=self.user)

	def test_unknown_branch_opening_blocks(self):
		self.blockers = [{"company": "QA", "branch": "", "message": "Close opening"}]
		self.assertEqual(self.read()["branch"], "HQ")

	def test_open_shift_matches_shared(self):
		self.blockers = [{"company": "QA", "branch": "EAST", "message": "Close shift"}]
		self.assertEqual(self.read()["branch"], "EAST")

	def test_no_shared_preserves_company_wide(self):
		self.shared = None
		self.cached.update(branch="", company_wide=True)
		self.assertTrue(self.read()["company_wide"])

	def test_guest_does_not_consult_provider(self):
		self.env["frappe"].session.user = "Guest"
		self.assertEqual(self.read()["branch"], "HQ")
		self.provider.assert_not_called()

	def test_ambiguous_provider_denial(self):
		self.hooks.return_value = ["one", "two"]
		with self.assertRaises(PermissionError):
			self.read()

	def test_recursive_provider_uses_legacy_only_for_inner_read(self):
		def provider(product, user):
			self.assertEqual(self.read()["branch"], "HQ")
			return self.shared

		self.provider.side_effect = provider
		self.assertEqual(self.read()["branch"], "EAST")
		self.assertFalse(self.flags.retailedge_shared_context_read)

	def test_provider_error_never_silently_grants_shared(self):
		self.provider.side_effect = RuntimeError("provider error")
		with self.assertRaises(RuntimeError):
			self.read()
		self.assertFalse(self.flags.retailedge_shared_context_read)
