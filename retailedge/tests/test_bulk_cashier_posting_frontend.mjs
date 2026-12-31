import fs from "node:fs";
import assert from "node:assert/strict";
import vm from "node:vm";
const raw=fs.readFileSync(new URL("../public/js/expense_review/BulkCashierPostingDialog.vue", import.meta.url),"utf8");
const src=raw.match(/<script>([\s\S]*?)<\/script>/)[1].replace("export default {","globalThis.component = {");
let calls=[],resultByName={},confirmFn=null;
const box={window:{EdgeSuiteUI:{components:{EdgeModal:{}}},retailedge:{userErrorMessage:(e,f)=>f}},frappe:{
 format:(n)=>String(n),confirm:(m,fn)=>{confirmFn=fn},
 call:({method,args,callback,error})=>{
  calls.push([method,args]);
  if(method.endsWith("preview_bulk_cashier_expense_posting")){
   callback({message:{preview_token:"token",eligible_count:2,rows:[{name:"a",state:"Eligible",amount:100},{name:"b",state:"Eligible",amount:200},{name:"c",state:"Blocked",amount:300}]}});
  } else if(method.endsWith("confirm_bulk_cashier_expense_posting")){callback({message:{execution_token:"exec",count:args.selected_names.length}});} else {assert.equal(args.execution_token,"exec");const r=resultByName[args.expense_name];if(r?.error) error(r.error);else callback({message:r});}
 }
},__:s=>s,console};
vm.createContext(box);vm.runInContext(src,box);
const comp=box.component;
function instance(){const x={...comp.data(),open:true,scope:{company:"Demo",branch:"HQ",from_date:"2026-12-01",to_date:"2026-12-31"},$emit:()=>{}};for(const [k,fn] of Object.entries(comp.methods))x[k]=fn.bind(x);for(const [k,fn] of Object.entries(comp.computed))Object.defineProperty(x,k,{get:fn.bind(x)});return x;}
const x=instance();await x.loadPreview();assert.equal(x.selected.length,0);x.selectEligible();assert.deepEqual(Array.from(x.selected),["a","b"]);assert.equal(x.selectedAmount,300);
x.selected=["a"];resultByName.a={posted:true,expense_name:"a",posting_reference:"JE-1"};x.confirmPosting();assert.equal(calls.length,1);await confirmFn();assert.equal(calls.length,3);assert.equal(x.outcomes.a.state,"Posted");assert.equal(x.outcomes.b,undefined);
const y=instance();await y.loadPreview();y.selectEligible();resultByName.a={error:{status:0}};resultByName.b={posted:true,expense_name:"b"};const before=calls.length;await y.runPosting([...y.selected],"token");assert.equal(calls.length,before+2);assert.equal(y.outcomes.a.state,"Outcome unknown");assert.equal(y.outcomes.b,undefined);
const z=instance();await z.loadPreview();z.selectEligible();resultByName.a={error:{status:417}};const start=calls.length;await z.runPosting([...z.selected],"token");assert.equal(calls.length,start+3);assert.equal(z.outcomes.a.state,"Needs review");assert.equal(z.outcomes.b.state,"Posted");
console.log("BULK_FRONTEND_SELECTION_CONFIRM_SEQUENTIAL_AND_UNKNOWN_STOP_PASS");
