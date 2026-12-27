const fs=require('node:fs'),assert=require('node:assert/strict'),vm=require('node:vm'),path=require('node:path');
const file=process.argv[2]||path.resolve(__dirname,'../retailedge/public/js/professional_purchasing.bundle.js');
const source=fs.readFileSync(file,'utf8').replace(/^import .*;$/gm,'').replace(/^export .*;$/gm,'');
const apps=[],events=[],roots=[],listeners=new Set();
const makeNode=()=>({className:'',querySelectorAll:()=>[],appendChild(n){roots.push(n)},remove(){this.removed=true},addEventListener(){},removeEventListener(){}});
const target=makeNode();
const window={
 EdgeSuiteUI:{createEdgeApp(component){const app={component,mount(el){this.el=el},unmount(){this.unmounted=true}};apps.push(app);return app;}},
 requestAnimationFrame(){},addEventListener(name){listeners.add(name)},removeEventListener(name){listeners.delete(name)},dispatchEvent(e){events.push(e)}
};
const ctx={window,document:{createElement:()=>makeNode()},frappe:{session:{user:'qa'}},MutationObserver:class{observe(){}disconnect(){}},CustomEvent:class{constructor(type,options){this.type=type;this.detail=options.detail}},
 ProfessionalPurchasing:'purchasing',ProfessionalRfqPreviewOverlay:'rfqPreview',ProfessionalRfqHistoryOverlay:'rfqCapture',ProfessionalSupplierQuotationPurchaseOrderOverlay:'supplierToPO',ProfessionalPurchaseOrderSubmitOverlay:'poSubmit',installProfessionalPurchaseReturnOwnership:()=>()=>{},__:x=>x};
vm.runInNewContext(source,ctx);
window.retailedgeProfessionalPurchasingTarget={action:'rfq-capture',source_name:'RFQ-TEST',user:'qa'};
const root=window.mountRetailEdgeProfessionalPurchasing(target);
assert.equal(apps.length,5);
assert.equal(root._retailedgeRfqHistoryApp.component,'rfqCapture');
assert.equal(events[0].type,'retailedge-open-professional-rfq-history');
assert.equal(events[0].detail.request_for_quotation,'RFQ-TEST');
assert.equal(events[0].detail.capture,true);
window.retailedgeProfessionalPurchasingTarget={action:'new-purchase-order',user:'qa'};
assert.equal(window.retailedgeConsumeProfessionalPurchasingTarget(),false);
assert.equal(window.retailedgeProfessionalPurchasingTarget.action,'new-purchase-order');
window.retailedgeProfessionalPurchasingTarget={action:'rfq-capture',source_name:'RFQ-OTHER',user:'different'};
assert.equal(window.retailedgeConsumeProfessionalPurchasingTarget(),true);
assert.equal(events.length,1);
window.retailedgeProfessionalPurchasingTarget={action:'supplier-quotation-purchase-order',source_name:'SQ-TEST',user:'qa'};
assert.equal(window.retailedgeConsumeProfessionalPurchasingTarget(),true);
assert.equal(events[1].type,'retailedge-open-supplier-quotation-purchase-order');
root.unmount();
assert.ok(apps.every(a=>a.unmounted));assert.ok(roots.every(n=>n.removed));assert.equal(listeners.size,0);
console.log('BC4G_PURCHASING_MOUNT_HANDOFF_TEARDOWN_PASS: 14 checks');
