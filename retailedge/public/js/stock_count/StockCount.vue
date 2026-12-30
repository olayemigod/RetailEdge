<template>
	<EdgeAppShell product="RetailEdge" title="Stock Count" :tenantName="context.company"
		:branchName="context.branch" :userName="userName" :menuItems="menuItems"
		activeRoute="/app/stock-count" :hideNativeSidebar="true" @navigate="navigate">
		<div class="count-page">
			<EdgeLoadingState v-if="initializing" message="Loading Stock Count…" />
			<EdgeErrorState v-else-if="startupError" title="Stock Count unavailable" :message="startupError" @retry="initialize" />
			<template v-else>
				<header class="count-actions">
					<div><h2>{{ draft ? (draft.name || (isSerial ? "New Serial Count" : isBatch ? "New Batch Count" : "New Stock Count")) : (isSerial ? "Serial Count Register" : isBatch ? "Batch Count Register" : "Stock Count Register") }}</h2>
						<p>{{ draft ? (canEdit ? "Record physical quantities against the saved stock balance." : "Review saved physical quantities and differences.") : "Review physical counts, differences and reconciliation status." }}</p></div>
					<div v-if="!draft" class="count-buttons">
						<button v-if="basis !== 'Item'" type="button" class="edge-button" :disabled="busy" @click="switchBasis('Item')">Item Counts</button>
						<button v-if="context.can_view_batch && basis !== 'Batch'" type="button" class="edge-button" :disabled="busy" @click="switchBasis('Batch')">Batch Counts</button>
						<button v-if="context.can_view_serial && basis !== 'Serial'" type="button" class="edge-button" :disabled="busy" @click="switchBasis('Serial')">Serial Counts</button>
						<button v-if="canCreate" type="button" class="edge-button edge-button--primary" :disabled="busy" @click="newCount">{{ isSerial ? "New Serial Count" : isBatch ? "New Batch Count" : "New Stock Count" }}</button>
					</div>
					<button v-if="draft" type="button" class="edge-button" :disabled="busy" @click="returnToRegister">Back to Register</button>
				</header>
				<p v-if="error" class="count-error" role="alert">{{ error }}</p>
				<section v-if="!draft" class="count-card">
					<EdgeDocumentForm :schema="filterSchema"  :modelValue="filters" :linkSearcher="filterSearch" @update:modelValue="updateFilters" />
					<div class="count-actions"><button type="button" class="edge-button edge-button--primary" :disabled="busy" @click="loadRegister(1)">Apply Filters</button></div>
					<EdgeLoadingState v-if="busy" message="Loading counts…" />
					<EdgeDataTable v-else :columns="registerColumns" :rows="registerRows" emptyTitle="No counts found"  :emptyDescription="canCreate ? 'Create a count or change the selected filters.' : 'Change the selected filters to find a count.'" @row-click="row => openCount(row.name)" />
					<div class="count-actions"><span>Page {{ register.page || 1 }}</span>
						<div class="count-buttons"><button type="button" class="edge-button" :disabled="busy || !register.has_previous" @click="loadRegister(register.page - 1)">Previous</button>
						<button type="button" class="edge-button" :disabled="busy || !register.has_next" @click="loadRegister(register.page + 1)">Next</button></div></div>
				</section>
				<template v-else>
					<section class="count-card">
						<div class="count-actions"><EdgeStatusBadge :label="draft.action_status || draft.count_status || 'Draft'" :status="draft.action_status || draft.count_status || 'Draft'" />
							<span>{{ isTracked || !canEdit ? draft.items_counted || 0 : liveCounted }} {{ isSerial ? "serials" : isBatch ? "batches" : "items" }} counted · {{ isTracked || !canEdit ? draft.variance_items || 0 : liveDifferences }} with differences</span></div>
						<EdgeDocumentForm :schema="countSchema" :modelValue="draft" :readonly="!canEdit || busy" :linkSearcher="formSearch" @update:modelValue="updateHeader" />
						<p v-if="needsBaseline">{{ isSerial ? "Save the selected items to establish the serial count sheet before recording presence." : isBatch ? "Save the selected items to establish the batch count sheet before recording physical quantities." : "Save the item selection to establish the system quantities before recording physical quantities." }}</p>
						<p v-else-if="draft.later_movements">Stock moved after the count date. {{ isTracked ? (draft.can_recount ? "Start a recount to establish a new stock balance." : "The original count balance is retained.") : "Review the movements before preparing reconciliation." }}</p>
					</section>
					<section class="count-card">
						<h3>{{ isSerial && draft.name ? "Serial numbers counted" : isBatch && draft.name ? "Batches counted" : "Count sheet" }}</h3>
						<div v-if="canAddItems" class="count-buttons">
							<EdgeLinkField v-model="selectedItem" label="Add item" :searcher="itemSearch" :disabled="busy || !draft.warehouse" @select="addItem" />
							<template v-if="!isTracked && canChangeSelection">
								<EdgeLinkField v-model="loadGroup" label="Item Group (optional)" :searcher="groupSearch" :disabled="busy || !draft.warehouse" />
								<button type="button" class="edge-button" :disabled="busy || !draft.warehouse || !draft.as_at_date" @click="loadWarehouseItems">Load Warehouse Items</button>
							</template>
						</div>
						<p v-if="canChangeSelection && !isTracked">Load ordinary stock items with movement history as at the selected date. Tracked items have separate counts. Select an item group to load only that group, or add individual items.</p>
						<p v-else-if="canAddItems && !isTracked">Add missing items, then save the draft before counting them. Existing items cannot be removed, and the count location and date stay the same.</p>
						<p v-if="!draft.docstatus && !draft.recount && !needsBaseline && missingReasonCount" role="status">{{ missingReasonCount }} {{ missingReasonCount === 1 ? "difference needs" : "differences need" }} a reason before approval. {{ canEdit ? "You can save an incomplete count." : "Ask the counter to complete the reasons." }}</p>
						<EdgeDataTable v-if="!canEdit" :columns="itemColumns" :rows="displayItems" />
						<div v-else-if="!isTracked" class="count-sheet">
							<div v-if="draft.items.length" class="count-actions">
								<strong>{{ draft.items.length }} selected · {{ liveCounted }} counted · {{ draft.items.length - liveCounted }} pending · {{ liveDifferences }} with differences</strong>
								<div class="count-buttons">
									<EdgeLinkField v-model="findItemKey" label="Find item on count sheet" :options="sheetOptions" :disabled="busy" @select="findItem" />
									<EdgeDropdown v-model="sheetFilter" label="Show items" :options="sheetFilterOptions" :disabled="busy" @select="applySheetFilter" />
									<button type="button" class="edge-button" :disabled="busy" @click="applySheetFilter()">Refresh Filter</button>
								</div>
							</div>
							<div v-if="captureReady" class="count-capture">
								<div class="count-buttons">
									<button type="button" class="edge-button" :disabled="busy || dirty" @click="downloadCountTemplate">Download Excel Template</button>
									<button type="button" class="edge-button" :disabled="busy || dirty" @click="importCountSheet">Import Excel / CSV</button>
								</div>
								<small>Use the template for this saved count. Blank quantities are skipped; type 0 for no stock. Save changes before importing.</small>
								<div class="count-buttons">
									<EdgeDropdown v-model="scanMode" label="Barcode action" :options="scanModes" :disabled="busy" />
									<EdgeInput id="stock-count-barcode" v-model="scanValue" label="Item barcode" placeholder="Scan or enter barcode" autocomplete="off" :disabled="busy && !scanning" @keydown.enter.prevent="queueBarcode" />
									<button type="button" class="edge-button" :disabled="(busy && !scanning) || !scanValue.trim()" @click="queueBarcode">Scan</button>
								</div>
								<small>{{ scanMode === "count" ? "Each scan adds the registered barcode unit to the physical quantity. Review and save when finished." : "Find an item by scanning its registered barcode, then enter the physical quantity." }}</small>
								<p v-if="scanning" role="status">Processing scans · {{ scanQueue.length }} waiting</p>
								<p v-if="scanMessage" role="status">{{ scanMessage }}</p>
								<p v-if="scanError" role="alert" class="count-error">{{ scanError }}</p>
							</div>
							<section v-if="importPreview" class="count-capture">
								<h4>Review imported quantities</h4>
								<p>{{ importPreview.rows.length }} item quantities ready to apply. Existing values for these items will be replaced; blank spreadsheet quantities were skipped.</p>
								<EdgeDataTable :columns="importColumns" :rows="importPageRows" rowKey="item_code" compact />
								<div v-if="importPreview.rows.length > sheetPageSize" class="count-buttons"><button type="button" class="edge-button" :disabled="importPage <= 1" @click="importPage--">Previous preview items</button><span>Page {{ importPage }} of {{ importPages }}</span><button type="button" class="edge-button" :disabled="importPage >= importPages" @click="importPage++">Next preview items</button></div>
								<div class="count-buttons"><button type="button" class="edge-button edge-button--primary" :disabled="busy || dirty" @click="applyCountImport">Apply Quantities</button><button type="button" class="edge-button" :disabled="busy" @click="importPreview=null">Discard Preview</button></div>
							</section>
							<p v-if="needsBaseline && draft.items.length">Save Draft to establish system quantities and start counting.</p>
							<p v-else-if="draft.items.length">Enter physical quantities and press Enter to move to the next item. Leave uncounted quantities blank; enter 0 when no stock is found.</p>
							<div v-if="pageItems.length" class="edge-data-table-card is-compact">
								<div class="edge-data-table-scroll count-sheet-scroll">
									<table ref="entryTable" class="edge-data-table count-entry-table" aria-label="Stock count sheet">
										<thead><tr><th scope="col">Item</th><th scope="col">Stock unit</th><th scope="col">System quantity</th><th scope="col">Physical quantity</th><th scope="col">Difference</th><th scope="col">Status</th><th scope="col">Reason for difference</th><th v-if="canChangeSelection" scope="col">Actions</th></tr></thead>
										<tbody><tr v-for="(item, index) in pageItems" :key="rowKey(item)">
											<td data-label="Item"><strong>{{ item.item_name || item.item_code }}</strong><small class="count-code">{{ item.item_code }}</small><small v-if="item.counted_by" class="count-code">Recorded by {{ item.counted_by }} · {{ item.counted_on }}</small></td>
											<td data-label="Stock unit">{{ item.stock_uom }}</td>
											<td data-label="System quantity">{{ needsBaseline ? "—" : quantity(item.system_qty) }}</td>
											<td data-label="Physical quantity"><EdgeInput :modelValue="Number(item.counted) ? item.physical_qty : ''" :aria-label="'Physical quantity: ' + item.item_code" :data-count-index="index" type="number" :min="0" step="any" inputmode="decimal" :disabled="busy || needsBaseline" @update:modelValue="value => updatePhysical(item, value)" @keydown.enter.prevent="nextQuantity(index)" /></td>
											<td data-label="Difference">{{ difference(item) == null ? "—" : quantity(difference(item)) }}</td>
											<td data-label="Status"><EdgeStatusBadge :label="itemStatus(item)" :status="itemStatus(item)" /></td>
											<td data-label="Reason for difference">
												<div v-if="showReason(item)" class="count-reason">
													<EdgeDropdown :modelValue="reasonChoice(item)" :options="reasonOptions" placeholder="Select reason" :aria-label="'Reason for difference: ' + reasonIdentity(item)" :disabled="busy || needsBaseline" @update:modelValue="value => setReasonChoice(item, value)" />
													<EdgeTextarea v-if="reasonChoice(item) === customReason" v-model="item.reason" :aria-label="'Custom reason: ' + reasonIdentity(item)" placeholder="Enter custom reason" :rows="1" :disabled="busy || needsBaseline" />
												</div>
												<span v-else>—</span>
											</td>
											<td v-if="canChangeSelection" data-label="Actions"><button type="button" class="edge-button edge-button--compact" :disabled="busy" :aria-label="'Remove ' + item.item_code" @click="removeItem(draft.items.indexOf(item))">Remove</button></td>
										</tr></tbody>
									</table>
								</div>
							</div>
							<EdgeEmptyState v-else :title="draft.items.length ? 'No matching items' : 'No items selected'" :description="draft.items.length ? 'Change or refresh the filter to find more items.' : 'Add stock items or load the warehouse items to prepare the count sheet.'" />
							<div v-if="filteredItems.length" class="count-actions"><span>{{ (sheetPage - 1) * sheetPageSize + 1 }}–{{ Math.min(sheetPage * sheetPageSize, filteredItems.length) }} of {{ filteredItems.length }} items</span>
								<div class="count-buttons"><button type="button" class="edge-button" :disabled="busy || sheetPage <= 1" @click="sheetPage--">Previous items</button><button type="button" class="edge-button" :disabled="busy || sheetPage >= sheetPages" @click="sheetPage++">Next items</button></div></div>
						</div>
						<div v-else class="count-items">
							<article v-for="(item, index) in draft.items" :key="rowKey(item)" class="count-item">
								<div class="count-actions"><strong>{{ item.item_name || item.item_code }}</strong><button v-if="canChangeSelection" type="button" class="edge-button" :disabled="busy" @click="removeItem(index)">Remove</button></div>
								<small>{{ item.item_code }} · {{ item.stock_uom || "Stock unit" }}</small>
								<div v-if="isSerial && item.serial_no"><small>Serial number</small><div><strong>{{ item.serial_no }}</strong></div></div>
								<div v-if="isTracked && item.batch_no"><small>Batch</small><div><strong>{{ item.batch_no }}</strong></div></div>
								<div class="count-item-grid">
									<div><small>System quantity</small><div>{{ needsBaseline ? "—" : quantity(item.system_qty) }}</div></div>
									<EdgeCheckbox v-if="!isSerial" :modelValue="Boolean(Number(item.counted))" label="Counted" :disabled="busy || needsBaseline || (isTracked && wasCounted(item))" @update:modelValue="value => setCounted(item, value)" />
									<EdgeInput v-if="!isSerial" v-model="item.physical_qty" label="Physical quantity" type="number" :min="0" step="any" :disabled="busy || needsBaseline || !Number(item.counted)" />
									<div v-else class="count-buttons">
										<button type="button" class="edge-button" :aria-pressed="Number(item.physical_qty) === 1 && Boolean(Number(item.counted))" :class="{'edge-button--primary': Number(item.physical_qty) === 1 && Number(item.counted)}" :disabled="busy || needsBaseline" @click="setPresence(item,1)">Present</button>
										<button type="button" class="edge-button" :aria-pressed="Number(item.physical_qty) === 0 && Boolean(Number(item.counted))" :class="{'edge-button--primary': Number(item.physical_qty) === 0 && Number(item.counted)}" :disabled="busy || needsBaseline" @click="setPresence(item,0)">Missing</button>
									</div>
									<small v-if="isSerial">{{ Number(item.counted) ? (Number(item.physical_qty) === 1 ? "Present" : "Missing") : "Not counted" }}</small>
									<div><small>Quantity difference</small><div>{{ Number(item.counted) && item.physical_qty !== '' && item.physical_qty != null && !needsBaseline ? quantity(Number(item.physical_qty) - Number(item.system_qty)) : "—" }}</div></div>
									<div v-if="showReason(item)" class="count-reason">
										<EdgeDropdown :modelValue="reasonChoice(item)" :options="reasonOptions" label="Reason for difference" placeholder="Select reason" :aria-label="'Reason for difference: ' + reasonIdentity(item)" :disabled="busy || needsBaseline" @update:modelValue="value => setReasonChoice(item, value)" />
										<EdgeTextarea v-if="reasonChoice(item) === customReason" v-model="item.reason" label="Custom reason" :aria-label="'Custom reason: ' + reasonIdentity(item)" placeholder="Enter custom reason" :disabled="busy || needsBaseline" :rows="2" />
									</div>
								</div>
								<small v-if="item.counted_by">Recorded by {{ item.counted_by }} · {{ item.counted_on }}</small>
							</article>
							<EdgeEmptyState v-if="!draft.items.length" title="No items selected" description="Add stock items to prepare the count sheet." />
						</div>
						<div v-if="canEdit" class="count-buttons">
							<button v-if="hasCounts && !draft.name" type="button" class="edge-button" :disabled="busy" @click="clearCounts">Clear Physical Counts</button>
							<button type="button" class="edge-button edge-button--primary" data-edgesuite-save :disabled="busy || !draft.items.length" @click="save">Save Draft</button>
						</div>
					</section>
					<section v-if="draft.name && isTracked" class="count-card">
						<h3>{{ isSerial ? "Serial count evidence" : "Batch count evidence" }}</h3>
						<p>{{ isSerial ? (canEdit ? "Record whether each expected serial is present or missing." : "This serial count is read-only.") : (canEdit ? "Record physical quantities for each batch." : "This batch count is read-only.") }}</p>
						<p v-if="isSerial">Unexpected serial numbers must be investigated separately.</p>
						<div class="count-buttons"><button v-if="canUseNativeDesk" type="button" class="edge-button" :disabled="busy || dirty" @click="advancedCount">Advanced</button></div>
						<p v-if="canUseNativeDesk && canEdit && !draft.native_editable">Use this page to save physical quantities. The Advanced view is read-only.</p>
					</section>
					<section v-if="draft.name && (draft.recount || draft.can_recount || draft.can_abandon)" class="count-card">
						<h3>{{ draft.recount ? "Count history" : "Recount or abandon" }}</h3>
						<div v-if="draft.recount"><p>{{ draft.recount.status === "Abandoned" ? "Abandonment reason:" : "Recount reason:" }} {{ draft.recount.reason }}</p><p>Requested by {{ draft.recount.requested_by }}</p><button v-if="draft.recount.replacement_count" type="button" class="edge-button" :disabled="busy" @click="openCount(draft.recount.replacement_count)">Open Replacement Count</button></div>
						<div v-if="draft.can_recount || draft.can_abandon"><EdgeTextarea v-model="recountReason" label="Reason for closing this count" :disabled="busy || dirty" :rows="2" /><div class="count-buttons"><button v-if="draft.can_recount" type="button" class="edge-button" :disabled="busy || dirty || !recountReason.trim()" @click="recount">Start Recount</button><button v-if="draft.can_abandon" type="button" class="edge-button" :disabled="busy || dirty || !recountReason.trim()" @click="abandon">Abandon Count</button></div></div>
					</section>
					<section v-if="draft.name && isTracked && (showTrackedCosts || draft.approved_by)" class="count-card">
						<h3>Count review</h3>
						<p v-if="draft.approved_by">Approved by {{ draft.approved_by }} · {{ draft.approved_on }}</p>
						<div class="count-buttons">
							<button v-if="showTrackedCosts && !draft.recount && !draft.docstatus && draft.count_status === 'Ready for Review'" type="button" class="edge-button" :disabled="busy || dirty" @click="preview">Review Valuation</button>
							<button v-if="draft.can_approve" type="button" class="edge-button edge-button--primary" :disabled="busy || dirty" @click="approve">Approve Count</button>
							<button v-if="draft.can_prepare_reconciliation" type="button" class="edge-button edge-button--primary" :disabled="busy || dirty" @click="prepare">Prepare Reconciliation</button>
							<button v-if="canUseNativeDesk && draft.reconciliation?.name" type="button" class="edge-button" :disabled="busy || dirty" @click="advancedReconciliation">Advanced Reconciliation</button>
						</div>
						<p v-if="draft.reconciliation?.status === 'Reconciliation Draft' && !(isSerial ? context.serial_posting_enabled : context.batch_posting_enabled)">This adjustment is awaiting stock posting authorization.</p>
						<p v-if="draft.reconciliation?.status === 'Reconciliation Draft' && (isSerial ? context.serial_posting_enabled : context.batch_posting_enabled)">Open the reconciliation to review and post the adjustment.</p>
						<p v-if="isSerial && draft.docstatus === 1 && draft.count_status === 'Awaiting Reconciliation' && !draft.can_prepare_reconciliation && !draft.reconciliation">These serial differences require reconciliation review before stock can be adjusted.</p>
						<div v-if="showTrackedCosts && draft.valuation" class="count-item-grid">
							<div><small>Shortage value</small><div>{{ money(draft.valuation.shortage_value, draft.valuation.currency) }}</div></div>
							<div><small>Excess value</small><div>{{ money(draft.valuation.excess_value, draft.valuation.currency) }}</div></div>
							<div><small>Net variance value</small><div>{{ money(draft.valuation.net_variance_value, draft.valuation.currency) }}</div></div>
						</div>
						<p v-if="draft.valuation && !draft.valuation.cost_available">Some stock costs could not be verified. Review valuation before adjusting stock.</p>
					</section>
					<section v-if="draft.name && !isTracked" class="count-card">
						<h3>Count sheet and approval</h3>
						<p>{{ draft.evidence ? "Evidence: " + String(draft.evidence).split('/').pop() : "No count sheet attached." }}</p>
						<a v-if="draft.evidence && String(draft.evidence).startsWith('/private/files/')" class="edge-button" :href="draft.evidence" target="_blank" rel="noopener noreferrer">View Count Sheet</a>
						<p v-if="draft.approved_by">Approved by {{ draft.approved_by }} · {{ draft.approved_on }}</p>
						<div class="count-buttons">
							<button v-if="canEdit" type="button" class="edge-button" :disabled="busy || dirty" @click="uploadEvidence">Attach Count Sheet</button>
							<button v-if="context.show_costs && !draft.recount && !draft.docstatus && draft.count_status === 'Ready for Review'" type="button" class="edge-button" :disabled="busy || dirty" @click="preview">Review Valuation</button>
							<button v-if="draft.can_approve" type="button" class="edge-button edge-button--primary" :disabled="busy || dirty" @click="approve">Approve Count</button>
							<button v-if="draft.can_prepare_reconciliation" type="button" class="edge-button edge-button--primary" :disabled="busy || dirty" @click="prepare">Prepare Reconciliation</button>
							<button v-if="canUseNativeDesk && draft.reconciliation?.name" type="button" class="edge-button" :disabled="busy || dirty" @click="advancedReconciliation">Advanced Reconciliation</button>
							<button v-if="canUseNativeDesk" type="button" class="edge-button" :disabled="busy || dirty" @click="advancedCount">Advanced</button>
						</div>
						<div v-if="context.show_costs && draft.valuation" class="count-item-grid">
							<div><small>Shortage value</small><div>{{ money(draft.valuation.shortage_value, draft.valuation.currency) }}</div></div>
							<div><small>Excess value</small><div>{{ money(draft.valuation.excess_value, draft.valuation.currency) }}</div></div>
							<div><small>Net variance value</small><div>{{ money(draft.valuation.net_variance_value, draft.valuation.currency) }}</div></div>
						</div>
						<p v-if="!draft.recount && draft.reconciliation?.status === 'Reconciliation Draft' && !context.posting_enabled">This adjustment is awaiting stock posting authorization.</p>
					</section>
				</template>
			</template>
		</div>
	</EdgeAppShell>
</template>

<script>
const API = "retailedge.stock_count_workspace.";
const CAPTURE_API = "retailedge.stock_count_capture.";
const COMPONENTS = ["EdgeAppShell", "EdgeDocumentForm", "EdgeDataTable", "EdgeLinkField", "EdgeDropdown", "EdgeCheckbox", "EdgeInput", "EdgeTextarea", "EdgeStatusBadge", "EdgeLoadingState", "EdgeErrorState", "EdgeEmptyState"];
// Persist only the selected or typed explanation, never the UI-only choice.
const REASON_PRESETS = ["Counting error", "Unrecorded stock receipt", "Unrecorded sale or stock issue", "Stock transfer discrepancy", "Damaged stock", "Expired stock", "Missing stock", "Found stock"];
const CUSTOM_REASON = "__custom_reason__";
const CLEAR_REASON = "__clear_reason__";
const clone = (value) => JSON.parse(JSON.stringify(value));
function call(method, args = {}) {
	return new Promise((resolve, reject) => frappe.call({method, args, callback: response => resolve(response.message), error: reject}));
}
const field = (fieldname, label, fieldtype = "Data", extra = {}) => ({fieldname, label, fieldtype, ...extra});
const schema = fields => ({sections: [{columns: 3, fields}]});
const scopeFields = readonly => [
	field("company", "Company", "Link", {options: "Company", read_only: readonly}),
	field("branch", "Branch", "Link", {options: "Branch", read_only: readonly}),
	field("warehouse", "Warehouse", "Link", {options: "Warehouse", read_only: readonly}),
	field("as_at_date", "As at Date", "Date", {read_only: readonly}),
];
const editableData = doc => ({
	count_basis: doc.count_basis || "Item",
	company: doc.company || "", branch: doc.branch || "", warehouse: doc.warehouse || "", as_at_date: doc.as_at_date || "",
	notes: doc.notes || "", items: (doc.items || []).map(row => ({item_code: row.item_code, ...(["Batch", "Serial"].includes(doc.count_basis) && row.batch_no ? {batch_no:row.batch_no} : {}), ...(doc.count_basis === "Serial" && row.serial_no ? {serial_no:row.serial_no} : {}),
		counted: Number(Boolean(Number(row.counted))), physical_qty: Number(row.counted) ? row.physical_qty : 0, reason: row.reason || ""})),
});
export default {
	name: "StockCount",
	components: Object.fromEntries(COMPONENTS.map(name => [name, window.EdgeSuiteUI?.components?.[name]])),
	data() {
		return {context: {}, userName: "", menuItems: [], canUseNativeDesk: false, filters: {},
			register: {rows: [], page: 1}, basis:"Item", draft: null, saved: "", needsBaseline: false, selectedItem: "", recountReason: "",
			customReasonRows: new Set(), importPreview:null, importPage:1, scanMode:"find", scanValue:"", scanQueue:[], scanning:false, scanMessage:"", scanError:"",
			loadGroup: "", findItemKey: "", sheetFilter: "All", sheetFilterKeys: [], sheetPage: 1, sheetPageSize: 50,
			initializing: true, startupError: "", busy: false, error: "", sequence: 0};
	},
	computed: {
		isBatch() { return (this.draft?.count_basis || this.basis) === "Batch"; },
		isSerial() { return (this.draft?.count_basis || this.basis) === "Serial"; },
		isTracked() { return this.isBatch || this.isSerial; },
		showTrackedCosts() { return this.isSerial ? this.context.show_serial_costs : this.context.show_batch_costs; },
		canCaptureBasis() { return this.isSerial ? !!this.context.can_capture_serial : this.isBatch ? !!this.context.can_capture_batch : true; },
		canCreate() { return !!this.context.can_create && this.canCaptureBasis; },
		canEdit() { return !!this.draft && this.canCaptureBasis && (!this.draft.name ? this.canCreate : this.draft.can_edit); },
		canChangeSelection() { return this.canEdit && !this.hasCounts && !this.hasSavedCounts && !this.draft.is_recount && !(this.isTracked && this.draft.name); },
		canAddItems() { return this.canChangeSelection || (this.canEdit && !this.isTracked && !!this.draft.name && !this.draft.is_recount); },
		hasSavedCounts() { return !!this.draft?.name && Number(this.draft.items_counted || 0) > 0; },
		dirty() { return !!this.draft && JSON.stringify(editableData(this.draft)) !== this.saved; },
		hasCounts() { return (this.draft?.items || []).some(row => Number(row.counted)); },
		filterSchema() { return schema([...scopeFields(false), field("count_status", "Status", "Select", {options: this.isSerial ? this.context.serial_statuses || [] : this.isBatch ? this.context.batch_statuses || [] : this.context.statuses || []}), field("reference", "Reference")]); },
		countSchema() { return schema([...scopeFields(this.hasCounts || this.hasSavedCounts || !!this.draft?.is_recount || (this.isTracked && !!this.draft?.name)), field("notes", "Count Notes", "Small Text")]); },
		registerColumns() {
			const cols = [field("name","Count"),field("as_at_date","As at Date"),field("company","Company"),field("branch","Branch"),field("warehouse","Warehouse"),
				field("items_counted",this.isSerial ? "Serials Counted" : this.isBatch ? "Batches Counted" : "Items Counted","Int"),field("variance_items",this.isSerial ? "Serials with Differences" : this.isBatch ? "Batches with Differences" : "Items with Differences","Int"),
				field("shortage_qty","Shortage Quantity"),field("excess_qty","Excess Quantity"),field("action_status","Status","Data",{status:true})];
			if (this.isTracked ? this.showTrackedCosts : this.context.show_costs) cols.push(field("shortage","Shortage Value"),field("excess","Excess Value"),field("net_value","Net Variance Value"));
			return cols;
		},
		registerRows() { return (this.register.rows || []).map(row => ({...row,
			shortage_qty: this.unitDifferences(row.quantity_differences, "shortage_qty"),
			excess_qty: this.unitDifferences(row.quantity_differences, "excess_qty"),
			shortage: this.money(row.shortage_value,row.currency),excess: this.money(row.excess_value,row.currency),net_value: this.money(row.net_variance_value,row.currency)})); },
		customReason() { return CUSTOM_REASON; },
		reasonOptions() { return [...REASON_PRESETS.map(value=>({value,label:value})), {value:CUSTOM_REASON,label:"Other / Custom reason"}, {value:CLEAR_REASON,label:"Clear reason"}]; },
		missingReasonCount() { return (this.draft?.items || []).filter(row=>this.hasDifference(row) && !String(row.reason || "").trim()).length; },
		captureReady() { return this.canEdit && !this.isTracked && !!this.draft?.name && !this.needsBaseline; },
		scanModes() { return [{value:"find",label:"Find item"},{value:"count",label:"Add scanned unit to count"}]; },
		importColumns() { return [field("item_name","Item"),field("item_code","Item Code"),field("stock_uom","Stock Unit"),field("previous_qty","Previous Quantity"),field("physical_qty","Imported Quantity"),field("reason","Reason for Difference")]; },
		importPages() { return Math.max(1,Math.ceil((this.importPreview?.rows.length || 0)/this.sheetPageSize)); },
		importPageRows() { const start=(this.importPage-1)*this.sheetPageSize;return (this.importPreview?.rows || []).slice(start,start+this.sheetPageSize); },
		liveCounted() { return (this.draft?.items || []).filter(row => Number(row.counted) && row.physical_qty !== "" && row.physical_qty != null).length; },
		liveDifferences() { return (this.draft?.items || []).filter(row => this.difference(row) != null && this.difference(row) !== 0).length; },
		sheetFilterOptions() { return ["All", "Pending", "Counted", "Differences"].map(value => ({value, label:value})); },
		sheetOptions() { return (this.draft?.items || []).map(row => ({value:this.rowKey(row), label:row.item_name || row.item_code, description:row.item_code})); },
		filteredItems() { const rows = this.draft?.items || []; if (this.sheetFilter === "All") return rows;
			const keys = new Set(this.sheetFilterKeys); return rows.filter(row => keys.has(this.rowKey(row))); },
		sheetPages() { return Math.max(1, Math.ceil(this.filteredItems.length / this.sheetPageSize)); },
		pageItems() { const start = (this.sheetPage - 1) * this.sheetPageSize; return this.filteredItems.slice(start, start + this.sheetPageSize); },
		itemColumns() { return [field("item_name","Item"),...(this.isTracked ? [field("batch_no","Batch")] : []),...(this.isSerial ? [field("serial_no","Serial Number")] : []),field("stock_uom","Stock Unit"),field("system_qty","System Quantity"),field("physical_qty","Physical Quantity"),field("variance_qty","Quantity Difference"),field("reason","Reason"),field("counted_by","Counted By"),field("counted_on","Counted On")]; },
		displayItems() { return (this.draft?.items || []).map(row => ({...row, name: this.rowKey(row), system_qty: this.quantity(row.system_qty),
			physical_qty: Number(row.counted) ? this.quantity(row.physical_qty) : "—", variance_qty: Number(row.counted) ? this.quantity(row.variance_qty) : "—"})); },
	},
	mounted() { this.initialize(); window.addEventListener("beforeunload", this.beforeUnload); },
	beforeUnmount() { window.removeEventListener("beforeunload", this.beforeUnload); },
	methods: {
		rowKey(row) { return JSON.stringify([row.item_code, row.batch_no || "", row.serial_no || ""]); },
		reasonIdentity(row) { return [row.item_code,row.batch_no,row.serial_no].filter(Boolean).join(" / "); },
		hasDifference(row) { const value=this.difference(row);return value != null && value !== 0; },
		reasonChoice(row) {
			if(this.customReasonRows.has(this.rowKey(row)))return CUSTOM_REASON;
			if(!row.reason)return "";
			return REASON_PRESETS.includes(row.reason) ? row.reason : CUSTOM_REASON;
		},
		showReason(row) { return this.hasDifference(row) || !!row.reason || this.customReasonRows.has(this.rowKey(row)); },
		setReasonChoice(row,value) {
			if(!this.canEdit || this.busy || this.needsBaseline)return;
			const key=this.rowKey(row);
			if(value === CUSTOM_REASON){
				if(this.reasonChoice(row) !== CUSTOM_REASON)row.reason="";
				this.customReasonRows.add(key);
			}else if(value === CLEAR_REASON || REASON_PRESETS.includes(value)){
				this.customReasonRows.delete(key);row.reason=value === CLEAR_REASON ? "" : value;
			}
		},
		wasCounted(row) {
			if (!this.saved) return false;
			return (JSON.parse(this.saved).items || []).some(saved => this.rowKey(saved) === this.rowKey(row) && Number(saved.counted));
		},
		quantity(value) { return value == null || value === "" ? "—" : Number(value).toLocaleString(undefined, {maximumFractionDigits: 9}); },
		unitDifferences(groups, field) {
			if (!groups?.length) return "—";
			return groups.map(group => this.quantity(group[field]) + " " + group.stock_uom).join("; ");
		},
		money(value, currency) { if (value == null || !currency) return "—"; try { return Number(value).toLocaleString(undefined,{style:"currency",currency}); } catch (_) { return currency + " " + this.quantity(value); } },
		message(error, fallback) { return window.retailedge?.userErrorMessage?.(error, fallback) || fallback; },
		routeFor(item) { if(item.target_type === "Page") return "/app/" + item.target; if(item.target_type === "DocType") return "/app/" + String(item.target).toLowerCase().replace(/\s+/g,"-"); if(item.target_type === "Report") return "/app/query-report/" + encodeURIComponent(item.target); return item.target || ""; },
		async initialize() {
			this.initializing = true; this.startupError = "";
			try {
				const [context, navigation] = await Promise.all([call(API+"get_context"), call("retailedge.edgesuite_ui.get_retailedge_business_hub_context")]);
				this.context = context; this.canUseNativeDesk = !!navigation.access?.can_use_native_desk;
				this.userName = navigation.context?.user_name || "";
				this.menuItems = (navigation.navigation_groups || []).map(group => ({...group, items: (group.items || []).map(item => ({...item,route:this.routeFor(item)}))}));
				this.basis = "Item";
				this.filters = {company:context.company, branch:context.branch, warehouse:"", as_at_date:"",count_status:"",reference:""};
				await this.loadRegister(1);
			} catch(error) { this.startupError = this.message(error,"Unable to open Stock Count."); }
			finally { this.initializing = false; }
		},
		async loadRegister(page = 1) {
			const seq = ++this.sequence; this.busy = true; this.error = "";
			try { const result = await call(API+"get_register",{filters:clone(this.filters),page,page_size:25,basis:this.basis}); if(seq===this.sequence) this.register=result; }
			catch(error) { if(seq===this.sequence) this.error=this.message(error,"Unable to load the register."); }
			finally { if(seq===this.sequence) this.busy=false; }
		},
		async options(kind, txt, values, register) {
			const company=values.company || "", branch=values.branch || "", warehouse=values.warehouse || "", basis=this.basis;
			const result=await call(API+"search_options",{kind,txt,company,branch,register:register?1:0,count_basis:basis});
			const current=register?this.filters:this.draft;
			return current && basis===this.basis && company===(current.company||"") && branch===(current.branch||"") && warehouse===(current.warehouse||"") ? result || [] : [];
		},
		filterSearch(field, txt, values) { return this.options(field.fieldname,txt,values,true); },
		formSearch(field, txt, values) { return this.options(field.fieldname,txt,values,false); },
		itemSearch(txt) { return this.options("item",txt,this.draft,false); },
		downloadCountTemplate() {
			if(!this.captureReady || this.busy || this.dirty)return;
			const query=new URLSearchParams({name:this.draft.name,modified:this.draft.modified});
			window.open("/api/method/"+CAPTURE_API+"download_template?"+query.toString(), "_blank", "noopener,noreferrer");
		},
		async ensureFileUploader() {
			if(!frappe.ui?.FileUploader)await new Promise((resolve,reject)=>{try{const pending=frappe.require("file_uploader.bundle.js",resolve);if(pending?.then)pending.then(resolve).catch(reject);}catch(error){reject(error);}});
		},
		async importCountSheet() {
			if(!this.captureReady || this.busy || this.dirty)return;
			const name=this.draft.name, modified=String(this.draft.modified);
			try {
				await this.ensureFileUploader();
				if(!this.captureReady || this.draft.name!==name || String(this.draft.modified)!==modified || this.dirty || this.busy)return;
				new frappe.ui.FileUploader({
					doctype:"RetailEdge Stock Count",docname:name,method:CAPTURE_API+"preview_import",
					allow_multiple:false,make_attachments_public:false,allow_toggle_private:false,allow_toggle_optimize:false,
					allow_web_link:false,allow_take_photo:false,allow_google_drive:false,disable_file_browser:true,
					restrictions:{allowed_file_types:[".csv",".xlsx"],max_file_size:5*1024*1024,max_number_of_files:1},
					on_success:(_file,response)=>{
						const preview=response?.message;
						if(!this.captureReady || this.busy || this.dirty || this.draft.name!==name || String(this.draft.modified)!==modified || preview?.name!==name || String(preview?.modified)!==modified || !Array.isArray(preview?.rows)){
							this.error="The count changed or the spreadsheet could not be previewed. Save and try importing again.";return;
						}
						this.importPreview=preview;this.importPage=1;this.error="";
					},
				});
			} catch(error){this.error=this.message(error,"Unable to open the spreadsheet uploader.");}
		},
		applyCountImport() {
			const preview=this.importPreview;
			if(!preview || !this.captureReady || this.busy || this.dirty || this.draft.name!==preview.name || String(this.draft.modified)!==String(preview.modified))return;
			const rows=new Map(this.draft.items.map(row=>[row.item_code,row]));
			if(preview.rows.some(value=>!rows.has(value.item_code) || rows.get(value.item_code).stock_uom!==value.stock_uom || value.physical_qty===null || value.physical_qty==="" || !Number.isFinite(Number(value.physical_qty)) || Number(value.physical_qty)<0)){
				this.error="The imported quantities no longer match the count sheet.";return;
			}
			for(const value of preview.rows){const row=rows.get(value.item_code);this.updatePhysical(row,value.physical_qty);this.customReasonRows.delete(this.rowKey(row));row.reason=value.reason||"";}
			this.importPreview=null;this.sheetFilter="All";this.sheetPage=1;this.error="";
		},
		queueBarcode() {
			if(!this.captureReady || (this.busy && !this.scanning) || !this.scanValue.trim())return;
			this.scanQueue.push({barcode:this.scanValue.trim(),mode:this.scanMode,name:this.draft.name,modified:String(this.draft.modified)});
			this.scanValue="";
			if(!this.scanning)this.processBarcodeQueue();
		},
		async processBarcodeQueue() {
			if(this.scanning)return;
			this.scanning=true;this.busy=true;this.scanError="";this.scanMessage="";
			let found=null;
			try {
				while(this.scanQueue.length){
					const job=this.scanQueue.shift();
					try {
						const result=await call(CAPTURE_API+"resolve_barcode",job);
						if(!this.captureReady || this.draft.name!==job.name || String(this.draft.modified)!==job.modified)throw Error("Count changed");
						const row=this.draft.items.find(item=>item.item_code===result.item_code && item.stock_uom===result.stock_uom);
						if(!row)throw Error("Item not on sheet");
						if(job.mode==="count"){
							const increment=Number(result.increment),previous=Number(row.counted)?Number(row.physical_qty):0;
							const next=Number((previous+increment).toFixed(9));
							if(!Number.isFinite(next)||!Number.isFinite(increment)||increment<=0||previous<0||next<=previous)throw Error("Invalid scanned quantity");
							row.counted=1;row.physical_qty=next;
							this.scanMessage=(row.item_name||row.item_code)+": added "+this.quantity(increment)+" "+row.stock_uom+"; physical quantity "+this.quantity(next)+".";
						}else{found=this.rowKey(row);this.scanMessage="Found "+(row.item_name||row.item_code)+".";}
					}catch(error){this.scanError+=(this.scanError?" · ":"")+job.barcode+": "+this.message(error,"Barcode not counted. Check the item and stock unit.");}
				}
			}finally{this.busy=false;this.scanning=false;if(found)this.findItem({value:found});else this.$nextTick(()=>document.getElementById("stock-count-barcode")?.focus());}
		},
		groupSearch(txt) { return this.options("item_group",txt,this.draft,false); },
		async loadWarehouseItems() {
			if(this.isTracked || !this.canChangeSelection || this.busy || !this.draft.warehouse || !this.draft.as_at_date)return;
			this.busy=true;this.error="";
			const {company,branch,warehouse,as_at_date,name}=this.draft;
			try {
				const rows=await call(API+"get_warehouse_items",{company,branch,warehouse,as_at_date,name:name||"",item_group:this.loadGroup||""});
				const existing=new Set(this.draft.items.map(row=>row.item_code));let added=0;
				for(const row of rows || [])if(!existing.has(row.item_code)){
					this.draft.items.push({...row,counted:0,physical_qty:0,reason:""});existing.add(row.item_code);added++;
				}
				if(added){this.needsBaseline=true;this.sheetFilter="All";this.sheetPage=1;}
				else this.error="No additional eligible items found for this warehouse and item group.";
			} catch(error){this.error=this.message(error,"Unable to load warehouse items.");}
			finally{this.busy=false;}
		},
		difference(row) { if(this.needsBaseline || !Number(row.counted) || row.physical_qty === "" || row.physical_qty == null)return null;
			const difference=Number(row.physical_qty)-Number(row.system_qty);return Number.isFinite(difference) ? Number(difference.toFixed(9)) : null; },
		itemStatus(row) { const value=this.difference(row);return value==null ? "Not counted" : value<0 ? "Shortage" : value>0 ? "Excess" : "Balanced"; },
		updatePhysical(row,value) {
			if(!this.canEdit || this.busy || this.needsBaseline || this.isTracked)return;
			if(value === "" || value == null){row.counted=0;row.physical_qty=0;return;}
			row.counted=1;row.physical_qty=value;
		},
		applySheetFilter() {
			const rows=this.draft?.items || [];
			this.sheetFilterKeys=rows.filter(row=>this.sheetFilter==="Pending" ? !Number(row.counted) : this.sheetFilter==="Counted" ? !!Number(row.counted) : this.sheetFilter==="Differences" ? this.difference(row)!=null && this.difference(row)!==0 : true).map(row=>this.rowKey(row));
			this.sheetPage=1;
		},
		focusQuantity(index) { this.$nextTick(()=>{const input=this.$refs.entryTable?.querySelector('input[data-count-index="'+index+'"]');if(input){input.scrollIntoView({block:"nearest"});if(!input.disabled)input.focus();}}); },
		nextQuantity(index) {
			if(this.busy || this.needsBaseline)return;
			if(index+1<this.pageItems.length)this.focusQuantity(index+1);
			else if(this.sheetPage<this.sheetPages){this.sheetPage++;this.focusQuantity(0);}
		},
		findItem(option) {
			this.sheetFilter="All";const index=this.draft.items.findIndex(row=>this.rowKey(row)===option.value);
			if(index>=0){this.sheetPage=Math.floor(index/this.sheetPageSize)+1;this.focusQuantity(index%this.sheetPageSize);}
		},

		updateFilters(next) { if(next.company!==this.filters.company){next.branch="";next.warehouse="";} else if(next.branch!==this.filters.branch)next.warehouse="";this.filters=next; },
		updateHeader(next) {
			if(!this.canEdit || this.busy)return;
			const changed=["company","branch","warehouse","as_at_date"].some(key=>next[key]!==this.draft[key]);
			if(changed && (this.hasCounts || this.hasSavedCounts || this.draft.is_recount || (this.isTracked && this.draft.name)))return;
			if(next.company!==this.draft.company){next.branch="";next.warehouse="";}
			else if(next.branch!==this.draft.branch)next.warehouse="";
			if(changed){this.needsBaseline=true;next.valuation=null;this.loadGroup="";}
			this.draft=next;
		},
		installDraft(doc) { this.draft=clone(doc);this.saved=JSON.stringify(editableData(this.draft));this.needsBaseline=!doc.name;this.customReasonRows.clear();this.selectedItem="";this.recountReason="";this.loadGroup="";this.findItemKey="";this.sheetFilter="All";this.sheetFilterKeys=[];this.sheetPage=1;this.importPreview=null;this.importPage=1;this.scanMode="find";this.scanValue="";this.scanQueue=[];this.scanning=false;this.scanMessage="";this.scanError=""; },
		switchBasis(basis) {
			if(this.busy || this.draft || !["Item","Batch","Serial"].includes(basis) || (basis==="Batch"&&!this.context.can_view_batch) || (basis==="Serial"&&!this.context.can_view_serial))return;
			this.basis=basis;this.filters={...this.filters,count_status:"",reference:""};
			this.register={rows:[],page:1};return this.loadRegister(1);
		},
		newCount() { if(!this.canCreate || this.busy)return;this.error="";this.installDraft({count_basis:this.basis,company:this.context.company,branch:this.context.branch,warehouse:"",as_at_date:this.context.as_at_date,notes:"",items:[],docstatus:0,can_edit:true}); },
		async openCount(name) {
			if(this.busy)return;this.busy=true;this.error="";
			try {this.installDraft(await call(API+(this.isSerial?"get_serial_count":this.isBatch?"get_batch_count":"get_count"),{name}));} catch(error){this.error=this.message(error,"Unable to open the count.");}
			finally{this.busy=false;}
		},
		addItem(option) {if(!this.canAddItems || this.busy)return;const code=option.value;if(code && !this.draft.items.some(row=>row.item_code===code)){this.draft.items.push({item_code:code,item_name:option.label,stock_uom:option.description,counted:0,physical_qty:0,reason:""});this.needsBaseline=true;this.sheetFilter="All";this.sheetPage=this.sheetPages;}this.selectedItem="";},
		removeItem(index) {if(!this.canChangeSelection || this.busy)return;this.customReasonRows.delete(this.rowKey(this.draft.items[index]));this.draft.items.splice(index,1);this.needsBaseline=true;this.sheetPage=Math.min(this.sheetPage,this.sheetPages);},
		setCounted(row,value){if(!value && this.isTracked && this.wasCounted(row))return;row.counted=value?1:0;if(!value)row.physical_qty=0;else row.physical_qty="";},
		setPresence(row,qty){if(!this.canEdit || this.busy || this.needsBaseline || ![0,1].includes(qty))return;row.counted=1;row.physical_qty=qty;},
		clearCounts(){if(!window.confirm("Clear unsaved physical quantities? Saved counts must be replaced using Start Recount."))return;for(const row of this.draft.items){row.counted=0;row.physical_qty=0;row.reason="";}this.customReasonRows.clear();this.needsBaseline=true;},
		async save() {
			if(!this.canEdit || this.busy)return;
			if(this.draft.items.some(row=>Number(row.counted)&&(row.physical_qty===""||row.physical_qty==null||!Number.isFinite(Number(row.physical_qty))||Number(row.physical_qty)<0))){this.error=this.isSerial?"Mark every counted serial as present or missing.":this.isBatch?"Enter a physical quantity for every counted batch.":"Enter a physical quantity for every counted item.";return;}
			this.busy=true;this.error="";
			const currentPage=this.sheetPage,currentFilter=this.sheetFilter,currentScanMode=this.scanMode;
			try {
				this.installDraft(await call(API+(this.isSerial?"save_serial_count":this.isBatch?"save_batch_count":"save_count"),{values:editableData(this.draft),name:this.draft.name||"",modified:this.draft.modified||""}));
				if(!this.isTracked){this.sheetFilter=currentFilter;this.applySheetFilter();this.sheetPage=Math.min(currentPage,this.sheetPages);this.scanMode=currentScanMode;}
			}
			catch(error){this.error=this.message(error,"Unable to save the count.");}finally{this.busy=false;}
		},
		async action(method, args = {}) { if(this.busy || this.dirty)return;this.busy=true;this.error="";
			try{this.installDraft(await call(API+method,{name:this.draft.name,modified:this.draft.modified,...args}));}
			catch(error){this.error=this.message(error,"Unable to complete this action.");}finally{this.busy=false;} },
		recount(){if(this.draft.can_recount && this.recountReason.trim() && window.confirm("Preserve this count and start a new count sheet for the same items?"))return this.action(this.isSerial?"start_serial_recount":this.isBatch?"start_batch_recount":"start_recount",{reason:this.recountReason.trim()});},
		abandon(){if(this.draft.can_abandon && this.recountReason.trim() && window.confirm("Close this count without posting stock or creating a replacement? The original evidence will be preserved."))return this.action(this.isSerial?"abandon_serial_count":this.isBatch?"abandon_batch_count":"abandon_saved_count",{reason:this.recountReason.trim()});},
		approve(){if(this.missingReasonCount){this.error="Enter a reason for every stock difference before approving.";return;}if(window.confirm("Approve this saved count and preserve its evidence?"))return this.action(this.isSerial?"approve_serial_count":this.isBatch?"approve_batch_count":"approve_count");},
		async preview(){if(this.busy||this.dirty)return;this.busy=true;this.error="";try{this.draft.valuation=await call(API+(this.isSerial?"preview_serial_valuation":this.isBatch?"preview_batch_valuation":"preview_valuation"),{name:this.draft.name});}catch(error){this.error=this.message(error,"Unable to review the valuation.");}finally{this.busy=false;}},
		async prepare(){if(this.busy||this.dirty||!window.confirm("Prepare a native stock reconciliation draft from these approved differences?"))return;this.busy=true;this.error="";try{await call("retailedge.stock_count_reconciliation.create_reconciliation_draft",{stock_count:this.draft.name});this.installDraft(await call(API+(this.isSerial?"get_serial_count":this.isBatch?"get_batch_count":"get_count"),{name:this.draft.name}));}catch(error){this.error=this.message(error,"Unable to prepare reconciliation.");}finally{this.busy=false;}},
		async uploadEvidence(){
			if(this.busy||this.dirty||!this.canEdit)return;const name=this.draft.name,modified=this.draft.modified;
			try{await this.ensureFileUploader();new frappe.ui.FileUploader({doctype:"RetailEdge Stock Count",docname:name,fieldname:"evidence",allow_multiple:false,make_attachments_public:false,on_success:async file=>{if(this.draft?.name!==name||this.dirty)return;await this.action("attach_evidence",{modified,file_url:file.file_url});}});}
			catch(error){this.error=this.message(error,"Unable to open the count sheet uploader.");}
		},
		allowLeave(){return !this.busy&&(!this.dirty||window.confirm("Discard unsaved changes to this count?"));},
		beforeUnload(event){if(this.dirty||this.scanning){event.preventDefault();event.returnValue="";}},
		returnToRegister(){if(!this.allowLeave())return;this.draft=null;this.saved="";this.error="";return this.loadRegister(this.register.page||1);},
		advancedCount(){if(this.canUseNativeDesk&&this.allowLeave())frappe.set_route("Form","RetailEdge Stock Count",this.draft.name);},
		advancedReconciliation(){if(this.canUseNativeDesk&&this.draft.reconciliation?.name&&this.allowLeave())frappe.set_route("Form","Stock Reconciliation",this.draft.reconciliation.name);},
		navigate(route){if(!this.allowLeave())return;const item=this.menuItems.flatMap(group=>group.items||[]).find(candidate=>candidate.route===route);if(!item)return;if(item.target_type==="Page"){if(item.target==="stock-count")this.returnToRegister();else frappe.set_route(item.target);}else if(this.canUseNativeDesk&&item.target_type==="DocType")frappe.set_route("List",item.target);else if(this.canUseNativeDesk&&item.target_type==="Report")frappe.set_route("query-report",item.target);},
	},
};
</script>
<style scoped>
.count-page { display:grid;gap:16px;padding:16px; }
.count-card,.count-item { display:grid;gap:12px;padding:16px;background:var(--edge-surface);border:1px solid var(--edge-border);border-radius:10px; }
.count-actions,.count-buttons { display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap; }
.count-buttons { justify-content:flex-start; }
.count-items { display:grid;gap:12px; }
.count-item-grid { display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;align-items:center; }
.count-sheet { display:grid;gap:12px; }
.count-capture { display:grid;gap:8px; }
.count-sheet-scroll { overflow-x:auto; }
.count-entry-table { min-width:920px; }
.count-entry-table th,.count-entry-table td { vertical-align:middle; }
.count-entry-table td:nth-child(4) { min-width:120px; }
.count-entry-table td:nth-child(7) { min-width:200px; }
.count-reason { display:grid;gap:6px;min-width:0; }
/* Long explanations must remain fully readable in narrow count-sheet cells. */
.count-reason :deep(.edge-dropdown__trigger),
.count-reason :deep(.edge-dropdown__option) { height:auto;min-height:2.5rem;white-space:normal;text-align:start; }
.count-reason :deep(.edge-dropdown__value),
.count-reason :deep(.edge-dropdown__option-label) { white-space:normal;overflow-wrap:anywhere;text-overflow:clip;min-width:0; }
/* The shared dropdown menu needs to be in flow in the scrolling count sheet,
   otherwise the last rows can clip the options. Keep shared theme/controls. */
.count-entry-table .count-reason :deep(.edge-dropdown__menu) { position:static; }
.count-code { display:block; }
.count-error { color:var(--edge-danger); }
small { color:var(--edge-text-muted); }
h2,h3,p { margin:0; }
</style>
