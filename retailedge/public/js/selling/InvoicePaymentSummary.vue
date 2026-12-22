<template>
	<section v-if="summary" class="invoice-payment-summary">
		<h4>Payments &amp; Settlement</h4>
		<dl class="invoice-payment-metrics">
			<div>
				<dt>Payment status</dt>
				<dd><EdgeStatusBadge :status="summary.payment_status" /></dd>
			</div>
			<div>
				<dt>Net recorded payments</dt>
				<dd>{{ money(summary.net_payment_amount, summary.company_currency) }}</dd>
			</div>
			<div>
				<dt>Net cash / bank allocated</dt>
				<dd>{{ money(summary.net_money_amount, summary.company_currency) }}</dd>
			</div>
			<div>
				<dt>Outstanding</dt>
				<dd>{{ money(summary.outstanding_amount, summary.outstanding_currency) }}</dd>
			</div>
			<div v-if="summary.change_returned">
				<dt>Change returned</dt>
				<dd>{{ money(summary.change_returned, summary.company_currency) }}</dd>
			</div>
			<div v-if="summary.settled_company_amount != null">
				<dt>Amount settled</dt>
				<dd>{{ money(summary.settled_company_amount, summary.company_currency) }}</dd>
			</div>
		</dl>
		<div v-if="summary.payment_breakdown?.length" class="invoice-payment-table-wrap">
			<table class="invoice-payment-table">
				<thead>
					<tr>
						<th scope="col">Payment method</th>
						<th scope="col">Net amount ({{ summary.company_currency }})</th>
					</tr>
				</thead>
				<tbody>
					<tr v-for="row in summary.payment_breakdown" :key="row.mode_of_payment">
						<td>{{ row.mode_of_payment }}</td>
						<td>{{ money(row.amount, summary.company_currency) }}</td>
					</tr>
				</tbody>
			</table>
		</div>
		<p v-else>No payment amounts recorded for this invoice.</p>
		<p class="invoice-payment-note">
			Settlements may include credits and write-offs. Recorded payments include tender and
			allocations from earlier dates. Cash and bank allocations reflect invoice currency
			conversion, not the current till balance.
		</p>
	</section>
</template>

<script>
export default {
	name: "InvoicePaymentSummary",
	components: { EdgeStatusBadge: window.EdgeSuiteUI?.components?.EdgeStatusBadge },
	props: { summary: { type: Object, default: null } },
	methods: {
		money(value, currency) {
			if (value == null) return "Unavailable";
			try {
				return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(
					value
				);
			} catch {
				return String(value);
			}
		},
	},
};
</script>

<style scoped>
.invoice-payment-summary {
	display: grid;
	gap: 0.75rem;
	padding-block: 0.75rem;
	border-top: 1px solid var(--edge-border, var(--border-color));
}
.invoice-payment-summary h4,
.invoice-payment-summary p {
	margin: 0;
}
.invoice-payment-metrics {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
	gap: 0.75rem;
	margin: 0;
}
.invoice-payment-metrics dt,
.invoice-payment-note {
	color: var(--edge-text-muted, var(--text-muted));
	font-size: 0.85rem;
}
.invoice-payment-metrics dd {
	margin: 0.25rem 0 0;
	font-weight: 600;
}
.invoice-payment-table-wrap {
	min-width: 0;
	overflow-x: auto;
}
.invoice-payment-table {
	width: 100%;
	border-collapse: collapse;
}
.invoice-payment-table th,
.invoice-payment-table td {
	padding: 0.5rem;
	border-bottom: 1px solid var(--edge-border, var(--border-color));
	text-align: left;
}
.invoice-payment-table th:last-child,
.invoice-payment-table td:last-child {
	text-align: right;
}
</style>
