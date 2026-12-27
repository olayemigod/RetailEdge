const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const src = fs.readFileSync(path.join(__dirname, "../retailedge/public/js/retailedge_shell_context.js"), "utf8");
const cleanup = src.slice(src.indexOf("\tfunction cleanup(shell) {"), src.indexOf("\tfunction clearRetailEdgeContextCaches() {"));
const ensure = src.slice(src.indexOf("\tfunction ensureShell(shell) {"), src.indexOf("\tfunction apply() {"));
assert.ok(cleanup && ensure);
function node() {
    return {
        children: [], dataset: {}, attributes: new Map(), isConnected: true,
        setAttribute(k, v) { this.attributes.set(k, v); if (k === "data-retailedge-legacy-branch-host") this.dataset.retailedgeLegacyBranchHost = v; },
        appendChild(child) { this.children.push(child); child.parent = this; return child; },
        remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); this.isConnected = false; },
        querySelector(selector) { return this.children.find(n => selector.includes("data-edge-working-branch-host") ? n.attributes.has("data-edge-working-branch-host") : n.dataset.retailedgeLegacyBranchHost === "1"); },
    };
}
const current = {active_branch: "", branch_options: [], can_switch_branch: true};
const mounts = new Map();
let mountsCreated = 0;
const ctx = {
    document: {createElement: node}, mounts, HOST_CLASS: "legacy",
    ensureRetailEdgeBrand() {}, identity: () => current,
    normalizeBranches: values => values || [],
    createBranchPopover(shell, host, state, branches, signature) {
        mountsCreated++;
        const button = node();
        host.appendChild(button);
        return {host, signature, teardown: () => button.remove()};
    },
};
vm.runInNewContext(cleanup + ensure + "globalThis.ensure=ensureShell;", ctx);
const top = node();
const chip = node(); top.appendChild(chip);
const vueHost = node(); vueHost.setAttribute("data-edge-working-branch-host", "retailedge"); top.appendChild(vueHost);
const shell = {isConnected: true, querySelector: () => top};
ctx.ensure(shell);
assert.equal(mountsCreated, 0);
assert.equal(top.children.length, 2);
current.branch_options = ["HQ"];
ctx.ensure(shell);
assert.equal(mountsCreated, 1);
assert.equal(mounts.get(shell).host, vueHost);
assert.equal(vueHost.children.length, 1);
current.branch_options = [];
ctx.ensure(shell);
assert.equal(mounts.has(shell), false);
assert.equal(vueHost.children.length, 0);
assert.equal(vueHost.isConnected, true);
assert.equal(chip.isConnected, true);
current.branch_options = ["HQ"];
ctx.ensure(shell);
assert.equal(mounts.get(shell).host, vueHost);
const legacyTop = node();
const original = node(); legacyTop.appendChild(original);
const legacyShell = {isConnected: true, querySelector: () => legacyTop};
ctx.ensure(legacyShell);
const legacyHost = mounts.get(legacyShell).host;
assert.equal(legacyHost.dataset.retailedgeLegacyBranchHost, "1");
current.branch_options = [];
ctx.ensure(legacyShell);
assert.equal(legacyHost.isConnected, false);
assert.equal(mounts.has(legacyShell), false);
assert.deepEqual(legacyTop.children, [original]);
console.log("BC5_NO_ELIGIBLE_BRANCH_DOM_PASS");
