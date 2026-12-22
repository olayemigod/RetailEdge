from unittest import TestCase
from unittest.mock import patch

import frappe

from retailedge.customer_receivables import _get_permitted_invoice_headers
from retailedge.reporting_batches import batched_names, iter_named_rows


class TestReportingBatches(TestCase):
	def test_complete_keyset_boundaries(self):
		for count in (0, 499, 500, 1999, 2000, 2001, 10001):
			with self.subTest(count=count):
				names = [f"INV-{i:06d}" for i in range(count)]
				def read(**kwargs):
					self.assertEqual(kwargs["filters"]["company"], "Merchant")
					self.assertEqual(kwargs["filters"]["branch"], "Abuja")
					self.assertEqual(kwargs["order_by"], "name asc")
					cursor = kwargs["filters"].get("name", ["", ""])[1]
					return [{"name": name} for name in names if name > cursor][:kwargs["limit_page_length"]]
				rows = list(iter_named_rows(read, filters={"company": "Merchant", "branch": "Abuja"}, fields=["name"]))
				self.assertEqual([row["name"] for row in rows], names)

	def test_name_intersection_is_preserved(self):
		names = ["A", "B", "C"]
		def read(**kwargs):
			self.assertEqual(kwargs["filters"]["name"], ["in", names])
			start = kwargs["limit_start"]
			return [{"name": name} for name in names[start:start + kwargs["limit_page_length"]]]
		self.assertEqual(len(list(iter_named_rows(read, filters={"name": ["in", names]}, fields=["name"], batch_size=2))), 3)

	def test_identifier_batches_are_complete_and_unique(self):
		names = [str(i) for i in range(10001)]
		batches = list(batched_names(names + names))
		self.assertTrue(all(len(batch) <= 500 for batch in batches))
		self.assertEqual([name for batch in batches for name in batch], names)

	def test_open_only_does_not_change_historical_membership(self):
		data = [frappe._dict(name=f"INV-{i:06d}", posting_date="2026-01-01", outstanding_amount=10 if i % 3 == 0 else 0, retailedge_branch="Abuja") for i in range(10001)]
		def read(**kwargs):
			filters = kwargs["filters"]
			self.assertEqual(filters["company"], "Merchant")
			self.assertEqual(filters["retailedge_branch"], "Abuja")
			self.assertEqual(filters["docstatus"], 1)
			self.assertEqual(filters["is_return"], 0)
			cursor = filters.get("name", ["", ""])[1]
			return [frappe._dict(row) for row in data if row.name > cursor and (not filters.get("outstanding_amount") or row.outstanding_amount > 0)][:kwargs["limit_page_length"]]
		with (
			patch("retailedge.customer_receivables._invoice_branch_scope", return_value=("retailedge_branch", "Abuja")),
			patch("retailedge.customer_receivables._sales_invoice_rows", side_effect=read),
		):
			filters = frappe._dict(company="Merchant", branch="Abuja")
			history = _get_permitted_invoice_headers(filters)
			current = _get_permitted_invoice_headers(filters, open_only=True)
		self.assertEqual(len(history), 10001)
		self.assertEqual(len(current), 3334)
		self.assertEqual(sum(row["outstanding_amount"] for row in current), 33340)
