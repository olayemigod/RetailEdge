<template>
	<EdgeModal
		:open="true"
		title="Invoice Details"
		:subtitle="reference.name"
		size="lg"
		@close="$emit('close')"
	>
		<EdgeLoadingState v-if="loading" message="Loading invoice..." />
		<p v-else-if="error" role="alert">{{ error }}</p>
		<template v-else-if="invoice">
			<dl class="invoice-details-grid">
				<div>
					<dt>Customer</dt>
					<dd>{{ invoice.customer }}</dd>
				</div>
				<div>
					<dt>Posting date</dt>
					<dd>{{ invoice.posting_date }}</dd>
				</div>
				<div>
					<dt>Type</dt>
					<dd>{{ invoice.is_return ? "Return / Credit Note" : "Sale" }}</dd>
				</div>
				<div v-if="invoice.return_against">
					<dt>Return against</dt>
					<dd>{{ invoice.return_against }}</dd>
				</div>
				<div>
					<dt>Net total</dt>
					<dd>{{ money(invoice.net_total) }}</dd>
				</div>
				<div>
					<dt>Tax</dt>
					<dd>{{ money(invoice.taxes) }}</dd>
				</div>
				<div>
					<dt>Grand total</dt>
					<dd>{{ money(invoice.grand_total) }}</dd>
				</div>
				<div
					v-if="
						invoice.payable_total != null &&
						invoice.payable_total !== invoice.grand_total
					"
				>
					<dt>Rounded total</dt>
					<dd>{{ money(invoice.payable_total) }}</dd>
				</div>
			</dl>
			<div class="invoice-details-table-wrap">
				<table class="invoice-details-table">
					<thead>
						<tr>
							<th>Item</th>
							<th>Qty</th>
							<th>Rate</th>
							<th>Amount</th>
						</tr>
					</thead>
					<tbody>
						<tr v-for="(item, index) in invoice.items" :key="index">
							<td>
								{{ item.item_name || item.item_code
								}}<small v-if="item.item_name">{{ item.item_code }}</small>
							</td>
							<td>
								{{ item.qty }} {{ item.uom || "" }}
								<small v-if="item.uom && item.stock_uom && item.uom !== item.stock_uom && item.stock_qty != null">
									{{ item.stock_qty }} {{ item.stock_uom }} in stock units
								</small>
							</td>
							<td>{{ money(item.rate) }}</td>
							<td>{{ money(item.amount) }}</td>
						</tr>
					</tbody>
				</table>
			</div>
			<InvoicePaymentSummary :summary="invoice.payment_summary" />
		</template>
		<template #footer
			><button
				type="button"
				class="edge-button edge-button--secondary"
				@click="$emit('close')"
			>
				Close
			</button></template
		>
	</EdgeModal>
</template>

<script>
import InvoicePaymentSummary from "../selling/InvoicePaymentSummary.vue";

export default {
	name: "CashierInvoiceDetails",
	components: {
		EdgeModal: window.EdgeSuiteUI?.components?.EdgeModal,
		EdgeLoadingState: window.EdgeSuiteUI?.components?.EdgeLoadingState,
		InvoicePaymentSummary,
	},
	props: { reference: { type: Object, required: true } },
	emits: ["close"],
	data() {
		return { loading: true, invoice: null, error: "" };
	},
	async mounted() {
		try {
			const { message } = await frappe.call({
				method: "retailedge.cashier_self_service.get_my_invoice_details",
				type: "GET",
				args: { name: this.reference.name, doctype: this.reference.doctype },
			});
			this.invoice = message;
		} catch {
			this.error = "This invoice is unavailable in your current work context.";
		} finally {
			this.loading = false;
		}
	},
	methods: {
		money(value) {
			try {
				return new Intl.NumberFormat(undefined, {
					style: "currency",
					currency: this.invoice.currency,
				}).format(value);
			} catch {
				return String(value);
			}
		},
	},
};
</script>

<style scoped>
.invoice-details-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
	gap: 0.75rem;
	margin-bottom: 1rem;
}
.invoice-details-grid dt {
	color: var(--edge-text-muted, var(--text-muted));
	font-size: 0.85rem;
}
.invoice-details-grid dd {
	margin: 0.25rem 0 0;
	font-weight: 600;
	overflow-wrap: anywhere;
}
.invoice-details-table-wrap {
	overflow-x: auto;
}
.invoice-details-table {
	width: 100%;
	border-collapse: collapse;
}
.invoice-details-table th,
.invoice-details-table td {
	text-align: left;
	padding: 0.5rem;
	border-bottom: 1px solid var(--edge-border, var(--border-color));
}
.invoice-details-table small {
	display: block;
	color: var(--edge-text-muted, var(--text-muted));
}
</style>
