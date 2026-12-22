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


	def test_collection_fanout_above_old_ceiling(self):
		from retailedge.receivables_collections import (
			_active_dunning_map,
			_dunning_eligible_invoice_names,
			_payment_request_map,
		)

		names = [f"INV-{i:05d}" for i in range(2101)]
		sources = {
			"Payment Request": [
				frappe._dict(name=f"PR-{i:05d}", reference_name=name, status="Requested", creation="2026-01-01")
				for i, name in enumerate(names)
			],
			"Payment Schedule": [
				frappe._dict(name=f"PS-{i:05d}", parent=name, due_date="2000-01-01", outstanding=10)
				for i, name in enumerate(names)
			],
			"Overdue Payment": [
				frappe._dict(name=f"OP-{i:05d}", parent=f"DUN-{i:05d}", sales_invoice=name)
				for i, name in enumerate(names)
			],
			"Dunning": [
				frappe._dict(name=f"DUN-{i:05d}", status="Unresolved", creation="2026-01-01")
				for i in range(len(names))
			],
		}
		# More than one page of child rows can belong to one authorized invoice.
		sources["Payment Schedule"].extend(
			frappe._dict(name=f"ZZ-{i:05d}", parent=names[0], due_date="2000-01-01", outstanding=0)
			for i in range(2200)
		)

		def read(doctype, **kwargs):
			filters = kwargs["filters"]
			field = {"Payment Request": "reference_name", "Payment Schedule": "parent", "Overdue Payment": "sales_invoice", "Dunning": "name"}[doctype]
			ids = filters[field][1]
			self.assertLessEqual(len(ids), 500)
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = filters.get("name", ["", ""])
			rows = [row for row in sources[doctype] if row[field] in ids]
			if cursor[0] == ">":
				rows = [row for row in rows if row.name > cursor[1]]
			if doctype == "Dunning":
				self.assertEqual(filters["company"], "Merchant")
				rows = [row for row in rows if row.name != "DUN-00000"]
			rows.sort(key=lambda row: row.name)
			start = kwargs["limit_start"]
			return rows[start : start + kwargs["limit_page_length"]]

		with (
			patch("retailedge.receivables_collections._can_read_doctype", return_value=True),
			patch("retailedge.receivables_collections.frappe.get_list", side_effect=read),
			patch("retailedge.receivables_collections.frappe.get_all", side_effect=read),
		):
			self.assertEqual(len(_payment_request_map(names)), 2101)
			self.assertEqual(len(_dunning_eligible_invoice_names(names, [])), 2101)
			dunnings = _active_dunning_map(names, company="Merchant")
			self.assertEqual(len(dunnings), 2100)
			self.assertNotIn(names[0], dunnings)
			self.assertIn(names[-1], dunnings)


	def test_sales_headers_complete_and_permission_scoped(self):
		from retailedge import sales_reporting

		for count in (1999, 2000, 2001, 10001):
			with self.subTest(count=count):
				names = [f"SALE-{i:06d}" for i in range(count)]
				def read(doctype, **kwargs):
					self.assertEqual(doctype, "Sales Invoice")
					filters = kwargs["filters"]
					self.assertEqual(filters["company"], "Merchant")
					self.assertEqual(filters["retailedge_branch"], "Abuja")
					self.assertEqual(filters["docstatus"], 1)
					self.assertEqual(filters["is_return"], 0)
					self.assertEqual(filters["posting_date"], ["between", ["2026-01-01", "2026-12-31"]])
					cursor = filters.get("name", ["", ""])[1]
					self.assertLessEqual(kwargs["limit_page_length"], 500)
					return [
						frappe._dict(name=name, posting_date="2026-06-01", retailedge_branch="Abuja")
						for name in names if name > cursor
					][:kwargs["limit_page_length"]]
				with (
					patch.object(sales_reporting, "_invoice_branch_scope", return_value=("retailedge_branch", "Abuja")),
					patch.object(sales_reporting.frappe, "get_list", side_effect=read),
					patch.object(sales_reporting.frappe, "get_all") as unscoped,
				):
					rows = sales_reporting._get_permitted_invoice_headers(
						frappe._dict(company="Merchant", branch="Abuja", from_date="2026-01-01", to_date="2026-12-31", invoice_kind="Sales")
					)
				self.assertEqual([row.name for row in rows], list(reversed(names)))
				self.assertTrue(all(row.branch == "Abuja" for row in rows))
				unscoped.assert_not_called()

	def test_salesperson_options_include_late_permitted_invoice(self):
		from retailedge import sales_reporting

		names = [f"SALE-{i:06d}" for i in range(2001)]
		def read_list(doctype, **kwargs):
			if doctype == "Sales Invoice":
				filters = kwargs["filters"]
				self.assertEqual(filters["company"], "Merchant")
				self.assertEqual(filters["retailedge_branch"], "Abuja")
				cursor = filters.get("name", ["", ""])[1]
				return [frappe._dict(name=name) for name in names if name > cursor][:kwargs["limit_page_length"]]
			self.assertEqual(doctype, "Sales Person")
			self.assertIn(["Sales Person", "enabled", "=", 1], kwargs["filters"])
			return [frappe._dict(name=name) for name in kwargs["filters"][0][3] if name == "Late Allowed"]

		def read_children(doctype, **kwargs):
			self.assertEqual(doctype, "Sales Team")
			filters = kwargs["filters"]
			self.assertEqual(filters["parenttype"], "Sales Invoice")
			self.assertLessEqual(len(filters["parent"][1]), 500)
			return [
				frappe._dict(name=f"TEAM-{name}", sales_person="Late Allowed" if name == names[-1] else "Denied")
				for name in filters["parent"][1] if f"TEAM-{name}" > filters.get("name", ["", ""])[1]
			][:kwargs["limit_page_length"]]

		with (
			patch.object(sales_reporting.frappe, "get_list", side_effect=read_list),
			patch.object(sales_reporting.frappe, "get_all", side_effect=read_children),
		):
			result = sales_reporting._search_salespeople("", {"company": "Merchant", "retailedge_branch": "Abuja", "docstatus": 1})
		self.assertEqual(result, [{"value": "Late Allowed", "label": "Late Allowed"}])


	def test_complete_sales_child_rows_and_allocations(self):
		from retailedge import sales_analysis, sales_reporting
		from retailedge.sales_team_allocation import get_sales_team_allocations

		names = [f"SALE-{i:06d}" for i in range(2001)]
		items = [
			frappe._dict(name=f"ITEM-{i:06d}", parent=names[i % len(names)], idx=i // len(names) + 1, item_code="Product", base_net_amount=10)
			for i in range(10001)
		]
		teams = [
			frappe._dict(name=f"TEAM-{i:06d}", parent=names[i % len(names)], idx=i // len(names) + 1, sales_person=f"Seller {i // len(names)}", allocated_percentage=0)
			for i in range(6003)
		]

		def read(doctype, **kwargs):
			filters = kwargs["filters"]
			self.assertEqual(filters["parenttype"], "Sales Invoice")
			parents = set(filters["parent"][1])
			self.assertTrue(parents.issubset(names))
			self.assertLessEqual(len(parents), 500)
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			self.assertEqual(kwargs["order_by"], "name asc")
			cursor = filters.get("name", ["", ""])[1]
			source = items if doctype == "Sales Invoice Item" else teams
			rows = [row for row in source if row.parent in parents and row.name > cursor]
			if filters.get("sales_person"):
				rows = [row for row in rows if row.sales_person == filters["sales_person"]]
			return rows[:kwargs["limit_page_length"]]

		with patch.object(sales_reporting.frappe, "get_all", side_effect=read):
			report_items = sales_reporting._get_invoice_items(names, frappe._dict())
			analysis_items = sales_analysis._get_analysis_items(names, frappe._dict(), include_cost=False)
			allocations = get_sales_team_allocations(names)
			salespeople = sales_reporting._salespeople_by_invoice(names)
			headers = [frappe._dict(name=name) for name in names]
			filtered = sales_reporting._filter_headers_by_salesperson(headers, "Seller 2")

		self.assertEqual(len(report_items), 10001)
		self.assertEqual(sum(row.base_net_amount for row in report_items), 100010)
		self.assertEqual(len(analysis_items), 10001)
		self.assertNotIn("incoming_rate", analysis_items[0])
		self.assertNotIn("name", report_items[0])
		self.assertEqual(len(allocations), 2001)
		self.assertEqual(len(salespeople), 2001)
		self.assertEqual(len(filtered), 2001)
		self.assertTrue(all(people == ["Seller 0", "Seller 1", "Seller 2"] for people in salespeople.values()))
		for allocation in allocations.values():
			self.assertAlmostEqual(sum(weight for _, weight in allocation), 1.0)


	def test_purchase_header_batches_preserve_historical_membership(self):
		from retailedge import purchase_reporting

		for count in (1999, 2000, 2001, 10001):
			with self.subTest(count=count):
				names = [f"BUY-{i:06d}" for i in range(count)]
				for as_of in (False, True):
					def read(doctype, **kwargs):
						self.assertEqual(doctype, "Purchase Invoice")
						filters = kwargs["filters"]
						self.assertEqual(filters["company"], "Merchant")
						self.assertEqual(filters["retailedge_branch"], "Abuja")
						self.assertEqual(filters["docstatus"], 1)
						self.assertEqual(filters["supplier"], "Supplier")
						self.assertEqual(filters["posting_date"], ["<=", "2026-12-31"] if as_of else ["between", ["2026-01-01", "2026-12-31"]])
						self.assertNotIn("outstanding_amount", filters)
						self.assertNotIn("is_return", filters)
						cursor = filters.get("name", ["", ""])[1]
						self.assertLessEqual(kwargs["limit_page_length"], 500)
						return [
							frappe._dict(name=name, posting_date="2026-06-01", retailedge_branch="Abuja", outstanding_amount=0, is_return=0)
							for name in names if name > cursor
						][:kwargs["limit_page_length"]]

					with (
						patch.object(purchase_reporting, "_invoice_branch_scope", return_value=("retailedge_branch", "Abuja")),
						patch.object(purchase_reporting.frappe, "get_list", side_effect=read),
						patch.object(purchase_reporting.frappe, "get_all") as unscoped,
					):
						rows = purchase_reporting._get_permitted_invoice_headers(
							frappe._dict(company="Merchant", branch="Abuja", supplier="Supplier", from_date="2026-01-01", to_date="2026-12-31", as_of_date="2026-12-31", invoice_kind="All"),
							as_of=as_of,
						)
					self.assertEqual([row.name for row in rows], list(reversed(names)))
					unscoped.assert_not_called()

	def test_purchase_item_fanout_preserves_parent_scope_and_order(self):
		from retailedge import purchase_reporting

		names = [f"BUY-{i:06d}" for i in range(2001)]
		items = [
			frappe._dict(name=f"ITEM-{i:06d}", parent=names[i % len(names)], idx=i // len(names) + 1, item_code="Product", base_net_amount=10)
			for i in range(10001)
		]
		# Also exercise a single invoice with more than one child page.
		items.extend(
			frappe._dict(name=f"ZZ-{i:06d}", parent=names[0], idx=10 + i, item_code="Product", base_net_amount=10)
			for i in range(1200)
		)

		def read(doctype, **kwargs):
			self.assertEqual(doctype, "Purchase Invoice Item")
			filters = kwargs["filters"]
			self.assertEqual(filters["parenttype"], "Purchase Invoice")
			self.assertEqual(filters["item_code"], "Product")
			self.assertEqual(filters["warehouse"], "Abuja Store")
			parents = set(filters["parent"][1])
			self.assertTrue(parents.issubset(names))
			self.assertLessEqual(len(parents), 500)
			self.assertLessEqual(kwargs["limit_page_length"], 500)
			cursor = filters.get("name", ["", ""])[1]
			return [row for row in items if row.parent in parents and row.name > cursor][:kwargs["limit_page_length"]]

		with patch.object(purchase_reporting.frappe, "get_all", side_effect=read):
			rows = purchase_reporting._get_invoice_items(names, frappe._dict(item_code="Product", warehouse="Abuja Store"))

		self.assertEqual(len(rows), 11201)
		self.assertEqual(sum(row.base_net_amount for row in rows), 112010)
		self.assertEqual([row.parent for row in rows], sorted(row.parent for row in rows))
		self.assertNotIn("name", rows[0])
