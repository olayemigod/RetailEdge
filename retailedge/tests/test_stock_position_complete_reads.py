from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from retailedge import operating_report_defaults, stock_position


class TestStockPositionCompleteReads(unittest.TestCase):
	def test_complete_stock_and_reorder_reads_across_legacy_limits(self):
		items = [
			frappe._dict(
				name=f"ITEM-{index:06d}", item_name="Identical product name" if index < 2 else f"Product {index:06d}",
				item_group="Group A", stock_uom="Nos",
			)
			for index in range(5101)
		]
		bins = [
			frappe._dict(
				name=f"BIN-{item.name}-{warehouse}", item_code=item.name, warehouse=warehouse,
				actual_qty=2, reserved_qty=1, ordered_qty=3, projected_qty=4, stock_uom="Nos",
				valuation_rate=10, stock_value=20,
			)
			for item in items for warehouse in ("A", "B")
		]
		rules = [
			frappe._dict(
				name=f"RULE-{item.name}-{warehouse}", parent=item.name, warehouse=warehouse,
				warehouse_group="", warehouse_reorder_level=5, warehouse_reorder_qty=2,
				material_request_type="Purchase",
			)
			for item in items for warehouse in ("A", "B")
		]
		items.append(frappe._dict(name="REORDER-ONLY", item_name="Reorder only", item_group="Group A", stock_uom="Nos"))
		rules.append(frappe._dict(
			name="RULE-ZERO", parent="REORDER-ONLY", warehouse="A", warehouse_group="",
			warehouse_reorder_level=5, warehouse_reorder_qty=2, material_request_type="Purchase",
		))
		# No Bin and no direct reorder rule: this Item does not represent a stock position.
		items.append(frappe._dict(name="UNUSED", item_name="Unused", item_group="Group A", stock_uom="Nos"))
		item_names = {row.name for row in items}
		bins.append(frappe._dict(**{**bins[0], "name": "FOREIGN-BIN", "item_code": "FORBIDDEN", "actual_qty": 99999}))
		bins.append(frappe._dict(**{**bins[0], "name": "FOREIGN-WAREHOUSE", "warehouse": "C", "actual_qty": 99999}))
		rules.append(frappe._dict(**{**rules[0], "name": "FOREIGN-RULE", "parent": "FORBIDDEN"}))
		rules.append(frappe._dict(**{**rules[0], "name": "GROUP-RULE", "warehouse_group": "All"}))
		for rows in (items, bins, rules):
			rows.sort(key=lambda row: row.name)

		cost_reads = []

		def read(doctype, **kwargs):
			query = kwargs["filters"]
			self.assertEqual(kwargs["order_by"], "name asc")
			self.assertLessEqual(kwargs["limit_page_length"], stock_position.STOCK_POSITION_BATCH_SIZE)
			self.assertIn("name", kwargs["fields"])
			if doctype == "Item":
				self.assertEqual(query["disabled"], 0)
				self.assertEqual(query["is_stock_item"], 1)
				self.assertEqual(query["item_group"], "Group A")
				rows = items
			else:
				self.assertEqual(query["warehouse"], ["in", ["A", "B"]])
				key = "item_code" if doctype == "Bin" else "parent"
				parents = set(query[key][1])
				self.assertLessEqual(len(parents), stock_position.STOCK_POSITION_BATCH_SIZE)
				self.assertTrue(parents.issubset(item_names))
				if doctype == "Item Reorder":
					self.assertEqual(query["parenttype"], "Item")
					self.assertEqual(query["parentfield"], "reorder_levels")
				else:
					cost_reads.append("stock_value" in kwargs["fields"])
				rows = [
					row for row in (bins if doctype == "Bin" else rules)
					if row[key] in parents and row.warehouse in ("A", "B")
				]
			cursor = query.get("name")
			if isinstance(cursor, list):
				rows = [row for row in rows if row.name > cursor[1]]
			elif cursor:
				rows = [row for row in rows if row.name == cursor]
			start = kwargs["limit_start"]
			return [
				frappe._dict({field: row.get(field) for field in kwargs["fields"]})
				for row in rows[start:start + kwargs["limit_page_length"]]
			]

		filters = {"company": "Test", "item_group": "Group A"}
		with (
			patch.object(stock_position, "_assert_report_access"),
			patch.object(stock_position, "_resolve_warehouse_scope", return_value=["A", "B"]),
			patch.object(stock_position, "_company_currency", return_value="NGN"),
			patch.object(stock_position, "should_hide_cost_price", return_value=False),
			patch.object(stock_position.frappe, "get_list", side_effect=read),
			patch.object(stock_position.frappe, "get_all", side_effect=read),
		):
			export = stock_position.get_stock_position_export(filters)
			page = stock_position.get_stock_position(filters, page=1, page_size=25, sort={"field": "actual_qty", "direction": "asc"})
			self.assertEqual(export["scan"], page["scan"])
			self.assertEqual(export["scan"]["bin_rows"], 10202)
			self.assertEqual(export["scan"]["reorder_rows"], 10203)
			self.assertTrue(export["scan"]["complete"])
			self.assertEqual(page["pagination"]["total_rows"], 5102)
			self.assertEqual(export["summary"], page["summary"])
			self.assertEqual(page["rows"][0]["item_code"], "REORDER-ONLY")
			self.assertEqual(page["sort"], {"field": "actual_qty", "direction": "asc"})
			by_code = {row["item_code"]: row for row in export["rows"]}
			self.assertEqual(len(by_code), 5102)
			self.assertEqual(by_code["ITEM-000000"]["item_name"], by_code["ITEM-000001"]["item_name"])
			self.assertEqual(by_code["ITEM-000000"]["actual_qty"], 4)
			self.assertEqual(by_code["ITEM-000000"]["available_qty"], 2)
			self.assertEqual(by_code["ITEM-000000"]["stock_value"], 40)
			self.assertEqual(by_code["ITEM-000000"]["valuation_rate"], 10)
			self.assertEqual(by_code["ITEM-000000"]["suggested_reorder_qty"], 4)
			self.assertEqual(by_code["REORDER-ONLY"]["suggested_reorder_qty"], 5)
			self.assertEqual({card["label"]: card["value"] for card in export["summary"]}["Stock Value"], 204040)
			self.assertEqual(export["columns"][0]["fieldname"], "item_name")
			self.assertTrue(all(cost_reads))
			cost_reads.clear()
			with patch.object(stock_position, "should_hide_cost_price", return_value=True):
				hidden = stock_position.get_stock_position_export(filters)
			self.assertFalse(any(cost_reads))
			self.assertEqual(len(hidden["rows"]), len(export["rows"]))
			self.assertTrue(all("stock_value" not in row and "valuation_rate" not in row for row in hidden["rows"]))
			self.assertFalse(any(card["label"] == "Stock Value" for card in hidden["summary"]))

	def test_operating_wrapper_preserves_requested_sort(self):
		sort = {"field": "item_name", "direction": "desc"}
		filters = {"company": "Test", "branch": "A"}
		with (
			patch.object(operating_report_defaults, "_constrain_report_filters", return_value=filters),
			patch.object(operating_report_defaults, "_base_get_stock_position", return_value={}) as read,
		):
			operating_report_defaults.get_stock_position(filters, page=2, page_size=25, sort=sort)
		read.assert_called_once_with(filters=filters, page=2, page_size=25, sort=sort)

	def test_visible_rows_and_actions_share_applied_filter_snapshot(self):
		source = (Path(__file__).resolve().parents[1] / "public/js/stock_position/StockPositionReport.vue").read_text()
		self.assertIn("filters: { ...this.appliedFilters }", source)
		self.assertIn("request !== this.requestSequence", source)
		self.assertIn("request === this.requestSequence && !this.loading", source)
		self.assertIn("if (!stillSelected()) return;", source)
		self.assertIn("this.fetchData(true)", source)
		self.assertNotIn("export-row cap", source)
