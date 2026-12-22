from unittest import TestCase
from unittest.mock import patch

import frappe

from retailedge.cashier_self_service import get_my_cashier_activity, get_my_invoice_details
from retailedge.invoice_payment_summary import collect_payment_breakdown, invoice_payment_summaries
from retailedge.standard_sales_invoice_completion import _item_summary


def invoice(name, **values):
	return {
		"name": name,
		"docstatus": 1,
		"company": "Co",
		"customer": "Customer",
		"currency": "NGN",
		"party_account_currency": "NGN",
		"debit_to": "Debtors",
		"conversion_rate": 1,
		"grand_total": 100,
		"outstanding_amount": 0,
		**values,
	}


def tender(name, mode, amount, account):
	return {"parent": name, "mode_of_payment": mode, "amount": amount, "account": account}


def allocation(name, voucher, amount, **values):
	return {
		"against_voucher_no": name,
		"voucher_no": voucher,
		"amount": amount,
		"amount_in_account_currency": amount,
		"account_currency": "NGN",
		"account": "Debtors",
		"company": "Co",
		"party": "Customer",
		**values,
	}


class TestInvoicePaymentSummary(TestCase):
	@patch("retailedge.invoice_payment_summary.frappe.get_cached_value", return_value="NGN")
	@patch("retailedge.invoice_payment_summary.frappe.get_all")
	def test_complete_batch(self, get_all, _currency):
		rows = [
			invoice("cash", change_amount=20, account_for_change_amount="Till"),
			invoice("card"),
			invoice("split"),
			invoice("credit", outstanding_amount=100),
			invoice("partial", outstanding_amount=60),
			invoice("later"),
			invoice("refund", grand_total=-100, is_return=1),
			invoice("credit-note", grand_total=-100, is_return=1, outstanding_amount=-100),
			invoice("cancelled", docstatus=2),
			invoice("reversed", outstanding_amount=100),
			invoice("settled"),
		]
		get_all.side_effect = [
			[
				tender("cash", "Cash", 120, "Till"),
				tender("card", "Card", 100, "Bank"),
				tender("split", "Cash", 40, "Till"),
				tender("split", "Bank Transfer", 60, "Bank"),
				tender("partial", "Cash", 20, "Till"),
				tender("later", "Cash", 20, "Till"),
				tender("refund", "Cash", -100, "Till"),
				tender("cancelled", "Cash", 100, "Till"),
			],
			[
				allocation("partial", "PE", -20),
				allocation("later", "PE", -80),
				allocation("reversed", "cancelled-PE", -100),
				allocation("reversed", "reversal", -100),
				allocation("reversed", "reversal", 100),
				allocation("later", "wrong-party", -100, party="Other"),
			],
			[
				{
					"name": name,
					"company": "Co",
					"party": "Customer",
					"mode_of_payment": "Bank Transfer",
					"payment_type": "Receive",
					"paid_to": "Bank",
				}
				for name in ("PE", "reversal", "wrong-party")
			],
			[{"name": name, "company": "Co"} for name in ("Till", "Bank")],
		]
		result = invoice_payment_summaries([frappe._dict(row) for row in rows])
		self.assertEqual(result["cash"]["net_payment_amount"], 100)
		self.assertEqual(result["cash"]["change_returned"], 20)
		self.assertEqual(result["card"]["payment_methods"], "Card")
		self.assertEqual(result["split"]["payment_methods"], "Bank Transfer, Cash")
		self.assertEqual(result["credit"]["payment_status"], "Unpaid")
		self.assertEqual(result["partial"]["net_payment_amount"], 40)
		self.assertEqual(result["partial"]["payment_status"], "Partly paid")
		self.assertEqual(result["later"]["net_payment_amount"], 100)
		self.assertEqual(result["later"]["payment_status"], "Paid")
		self.assertEqual(result["refund"]["net_money_amount"], -100)
		self.assertEqual(result["refund"]["payment_status"], "Refunded")
		self.assertEqual(result["credit-note"]["payment_status"], "Credit outstanding")
		self.assertEqual(result["credit-note"]["net_money_amount"], 0)
		self.assertEqual(result["cancelled"]["payment_status"], "Cancelled")
		self.assertEqual(result["cancelled"]["net_payment_amount"], 0)
		self.assertEqual(result["reversed"]["payment_methods"], "")
		self.assertEqual(result["settled"]["payment_status"], "Settled")
		self.assertEqual(result["settled"]["settled_company_amount"], 100)
		self.assertEqual(get_all.call_count, 4)
		self.assertEqual(get_all.call_args_list[1].kwargs["filters"]["delinked"], 0)

	@patch("retailedge.invoice_payment_summary.frappe.get_all")
	def test_large_payment_fanout_keeps_every_allocation(self, get_all):
		names = [f"INV-{i:05d}" for i in range(2001)]
		payment_ids = [f"PE-{i:05d}" for i in range(2501)]
		ledger_rows = [
			allocation(names[i % len(names)], voucher, -1)
			for i, voucher in enumerate(payment_ids)
		]

		def read(doctype, **kwargs):
			filters = kwargs["filters"]
			identifier_field = {
				"Sales Invoice Payment": "parent",
				"Payment Ledger Entry": "against_voucher_no",
				"Payment Entry": "name",
				"Account": "name",
			}[doctype]
			operator, identifiers = filters[identifier_field]
			self.assertEqual(operator, "in")
			self.assertTrue(identifiers)
			self.assertLessEqual(len(identifiers), 500)
			self.assertEqual(kwargs["limit_page_length"], 0)
			if doctype == "Sales Invoice Payment":
				return [tender(name, "Cash", 2, "Till") for name in identifiers]
			if doctype == "Payment Ledger Entry":
				self.assertEqual(filters["delinked"], 0)
				return [row for row in ledger_rows if row["against_voucher_no"] in identifiers]
			if doctype == "Payment Entry":
				self.assertEqual(filters["docstatus"], 1)
				self.assertEqual(filters["payment_type"], ["in", ["Receive", "Pay"]])
				self.assertTrue(all(name.startswith("PE-") for name in identifiers))
				return [
					{
						"name": name,
						"company": "Co",
						"party": "Customer",
						"payment_type": "Receive",
						"mode_of_payment": "Bank Transfer",
						"paid_to": "Bank",
					}
					for name in identifiers
				]
			self.assertEqual(doctype, "Account")
			return [{"name": name, "company": "Co"} for name in identifiers]

		get_all.side_effect = read
		total, modes, per_invoice, breakdown = collect_payment_breakdown(
			[invoice(name) for name in names], include_money=True
		)
		self.assertEqual(total, 6503)
		self.assertEqual(len(per_invoice), 2001)
		self.assertEqual(sum(row["amount"] for row in modes), total)
		self.assertEqual(sum(row["money_amount"] for mix in breakdown.values() for row in mix), total)
		self.assertEqual(per_invoice[names[-1]], 3)

	@patch("retailedge.invoice_payment_summary.frappe.get_cached_value", return_value="NGN")
	def test_company_and_account_currency(self, _currency):
		row = invoice(
			"foreign",
			currency="USD",
			party_account_currency="NGN",
			conversion_rate=1500,
			outstanding_amount=75000,
		)
		result = invoice_payment_summaries(
			[row],
			breakdown={"foreign": [{"mode_of_payment": "Card", "amount": 75000, "money_amount": 75000}]},
		)["foreign"]
		self.assertEqual(result["outstanding_amount"], 75000)
		self.assertEqual(result["outstanding_currency"], "NGN")
		self.assertEqual(result["outstanding_company_amount"], 75000)
		self.assertEqual(result["settled_company_amount"], 75000)
		self.assertEqual(result["invoice_currency"], "USD")

	@patch("retailedge.invoice_payment_summary.frappe.get_cached_value", return_value="NGN")
	@patch("retailedge.invoice_payment_summary.frappe.get_all")
	def test_native_pos_consolidation_multi_source_no_duplicate_allocation(self, get_all, _currency):
		rows = [invoice("native", outstanding_amount=50, consolidated_invoice="consolidated")]
		get_all.return_value = [
			{"name": "native", "consolidated_invoice": "consolidated"},
			{"name": "another", "consolidated_invoice": "consolidated"},
		]
		breakdown = {"native": [{"mode_of_payment": "Cash", "amount": 50, "money_amount": 50}]}
		result = invoice_payment_summaries(rows, doctype="POS Invoice", breakdown=breakdown)["native"]
		self.assertEqual(result["net_payment_amount"], 50)
		self.assertIsNone(result["outstanding_amount"])
		self.assertIn("Consolidated", result["payment_status"])
		get_all.assert_called_once()

	@patch("retailedge.invoice_payment_summary.frappe.get_cached_value", return_value="NGN")
	@patch("retailedge.invoice_payment_summary.frappe.get_all")
	def test_native_pos_before_consolidation_uses_native_parenttype(self, get_all, _currency):
		get_all.side_effect = [
			[tender("native", "Cash", 100, "Till")],
			[],
			[{"name": "Till", "company": "Co"}],
		]
		result = invoice_payment_summaries([invoice("native")], doctype="POS Invoice")["native"]
		self.assertEqual(result["payment_status"], "Paid")
		self.assertEqual(get_all.call_args_list[0].kwargs["filters"]["parenttype"], "POS Invoice")

	@patch("retailedge.invoice_payment_summary.frappe.get_meta")
	@patch("retailedge.invoice_payment_summary.frappe.get_cached_value", return_value="NGN")
	@patch("retailedge.invoice_payment_summary.frappe.get_all")
	def test_single_native_receipt_consolidated_later_payment(self, get_all, _currency, meta):
		meta.return_value.has_field.return_value = True
		native = invoice("native", outstanding_amount=50, consolidated_invoice="accounting", is_return=0)
		accounting = invoice("accounting", is_return=0)
		get_all.side_effect = [
			[{"name": "native", "consolidated_invoice": "accounting"}],
			[accounting],
			[tender("accounting", "Cash", 50, "Till")],
			[allocation("accounting", "PE", -50)],
			[
				{
					"name": "PE",
					"company": "Co",
					"party": "Customer",
					"payment_type": "Receive",
					"paid_to": "Bank",
					"mode_of_payment": "Bank Transfer",
				}
			],
			[{"name": "Bank", "company": "Co"}, {"name": "Till", "company": "Co"}],
		]
		result = invoice_payment_summaries(
			[native],
			doctype="POS Invoice",
			breakdown={"native": [{"mode_of_payment": "Cash", "amount": 50, "money_amount": 50}]},
		)["native"]
		self.assertEqual(result["payment_status"], "Paid")
		self.assertEqual(result["net_payment_amount"], 100)
		self.assertEqual(result["outstanding_amount"], 0)
		self.assertEqual(result["payment_methods"], "Bank Transfer, Cash")

	@patch(
		"retailedge.cashier_self_service.invoice_payment_summaries",
		return_value={"INV": {"payment_status": "Paid"}},
	)
	@patch("retailedge.cashier_self_service.frappe.get_doc")
	@patch("retailedge.cashier_self_service.frappe.db.exists", return_value=True)
	@patch("retailedge.cashier_self_service._has_field", return_value=True)
	@patch("retailedge.cashier_self_service._cashier_scope", return_value=("Co", "Main", {}))
	@patch("retailedge.cashier_self_service._assert_cashier_self_service_access", return_value="cashier")
	def test_cashier_detail_allowlist_and_scope(self, _access, _scope, _field, exists, get_doc, _summary):
		doc = frappe._dict(
			invoice(
				"INV",
				owner="cashier",
				retailedge_branch="Main",
				items=[
					frappe._dict(
						item_code="A",
						qty=2,
						uom="Carton",
						stock_qty=24,
						stock_uom="Nos",
						rate=100,
						amount=200,
						buying_rate=7,
						incoming_rate=7,
					)
				],
			)
		)
		get_doc.return_value = doc
		result = get_my_invoice_details("INV")
		self.assertEqual(result["items"][0]["rate"], 100)
		self.assertEqual(result["items"][0]["qty"], 2)
		self.assertEqual(result["items"][0]["uom"], "Carton")
		self.assertEqual(result["items"][0]["stock_qty"], 24)
		self.assertEqual(result["items"][0]["stock_uom"], "Nos")
		pos_result = get_my_invoice_details("INV", doctype="POS Invoice")
		self.assertEqual(pos_result["items"], result["items"])
		preview_item = _item_summary(doc)[0]
		for key in ("qty", "uom", "stock_qty", "stock_uom", "rate", "amount"):
			self.assertEqual(preview_item[key], result["items"][0][key])
		self.assertNotIn("buying_rate", result["items"][0])
		self.assertNotIn("incoming_rate", result["items"][0])
		self.assertEqual(exists.call_args.args[1]["owner"], "cashier")
		for key, value in (("owner", "other"), ("company", "Foreign"), ("retailedge_branch", "Other")):
			previous = doc[key]
			doc[key] = value
			with self.assertRaises(frappe.PermissionError):
				get_my_invoice_details("INV")
			doc[key] = previous
		exists.return_value = False
		with self.assertRaises(frappe.PermissionError):
			get_my_invoice_details("INV")

	@patch("retailedge.cashier_self_service.frappe.get_cached_value", return_value="NGN")
	@patch("retailedge.cashier_self_service.frappe.db.exists", return_value=True)
	@patch("retailedge.cashier_self_service._has_field", return_value=True)
	@patch("retailedge.cashier_self_service._cashier_scope", return_value=("Co", "Main", {}))
	@patch("retailedge.cashier_self_service._assert_cashier_self_service_access", return_value="cashier")
	@patch("retailedge.cashier_self_service._invoices_for_date")
	@patch("retailedge.invoice_payment_summary.frappe.get_all")
	def test_my_work_does_not_duplicate_consolidated_sales_invoice(
		self, get_all, invoices, _access, _scope, _field, _exists, _currency
	):
		invoices.side_effect = [
			[invoice("direct"), invoice("consolidated", is_consolidated=1)],
			[invoice("native", consolidated_invoice="consolidated")],
		]
		get_all.side_effect = [
			[tender("direct", "Cash", 100, "Till")],
			[],
			[{"name": "Till", "company": "Co"}],
			[tender("native", "Cash", 100, "Till")],
			[],
			[{"name": "Till", "company": "Co"}],
			[
				{"name": "native", "consolidated_invoice": "consolidated"},
				{"name": "other", "consolidated_invoice": "consolidated"},
			],
		]
		result = get_my_cashier_activity(work_date="2020-01-01")
		self.assertEqual(result["summary"]["transaction_count"], 2)
		self.assertEqual(result["summary"]["payments_total"], 200)
		self.assertEqual({row["reference"] for row in result["recent_activity"]}, {"native", "direct"})
