from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from retailedge import stock_count_serial_access as access


class TestSerialCountAccess(unittest.TestCase):
	def test_exact_context_does_not_grant_batch_or_other_count_write(self):
		user = "serial-counter@example.invalid"
		doc = frappe._dict(name="SC-1", count_basis="Serial")
		with (
			patch.dict(frappe.local.session, {"user": user}),
			patch.object(access, "can_capture_serial_counts", return_value=True),
		):
			self.assertFalse(access.capture_context_matches(doc, user, "write"))
			with self.assertRaises(RuntimeError):
				with access.serial_capture_context("SC-1"):
					self.assertTrue(access.capture_context_matches(doc, user, "write"))
					self.assertFalse(access.capture_context_matches(frappe._dict(doc, count_basis="Batch"), user, "write"))
					self.assertFalse(access.capture_context_matches(frappe._dict(doc, name="SC-2"), user, "write"))
					self.assertFalse(access.capture_context_matches(doc, user, "submit"))
					raise RuntimeError("fixture")
			self.assertFalse(access.capture_context_matches(doc, user, "write"))

	def test_one_denied_serial_or_batch_excludes_the_complete_sheet(self):
		rows = [frappe._dict(count_name=count, company="C", item_code="A", serial_no=serial,
			serial_item="A", serial_company=company, batch_no=batch, batch_item="A")
			for count, serial, batch, company in (
				("GOOD", "S1", "", "C"), ("MIXED", "S2", "B1", "C"),
				("DENIED", "S1", "", "C"), ("DENIED", "S3", "", "C"),
				("OTHER", "S4", "", "Other"),
			)]
		with (
			patch.object(access.frappe.db, "sql", return_value=rows),
			patch.object(access.frappe.db, "exists", return_value=True),
			patch.object(access.frappe, "has_permission", side_effect=lambda dt, ptype, **kw: kw["doc"] != "S3"),
			patch.object(access, "can_read_mixed_serials", return_value=True),
		):
			self.assertEqual(access.readable_serial_names("reader@example.invalid", "1=1"), ["GOOD", "MIXED"])
			with patch.object(access, "can_read_mixed_serials", return_value=False):
				self.assertEqual(access.readable_serial_names("reader@example.invalid", "1=1"), ["GOOD"])
