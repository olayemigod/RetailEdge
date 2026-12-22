// Local browser component acceptance using the actual installed EdgeSuite runtime.
// The API fixtures contain synthetic invoices; backend scope is tested separately.
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "..");
const bench = process.env.FRAPPE_BENCH || path.resolve(root, "..");
const frappeNode = path.join(bench, "apps/frappe/node_modules");
const { build } = require(path.join(frappeNode, "esbuild"));
const vue = require(path.join(frappeNode, "esbuild-plugin-vue3"));
const { chromium } = require(path.join(
  bench,
  "apps/pos_next/node_modules/playwright"
));
const runtimeRoot = path.join(bench, "sites/assets/edgesuite_ui/dist");
async function addStyles(page) {
  const desk = path.join(bench, "sites/assets/frappe/dist/css");
  await page.addStyleTag({
    path: path.join(
      desk,
      fs.readdirSync(desk).find((n) => /^desk\.bundle\..+\.css$/.test(n))
    ),
  });
  const hookSource = fs
    .readFileSync(
      path.join(bench, "apps/edgesuite_ui/edgesuite_ui/hooks.py"),
      "utf8"
    )
    .split("app_include_css = [")[1]
    .split("]")[0];
  for (const [, name] of hookSource.matchAll(/"([^"]+\.css)"/g)) {
    const cssPath = name.startsWith("/assets/")
      ? path.join(bench, "sites", name)
      : path.join(
          runtimeRoot,
          "css",
          fs
            .readdirSync(path.join(runtimeRoot, "css"))
            .find(
              (file) =>
                file.startsWith(name.replace(".css", ".")) &&
                file.endsWith(".css")
            )
        );
    if (fs.existsSync(cssPath)) await page.addStyleTag({ path: cssPath });
  }
}

const output = path.join(root, "docs/evidence/invoice-payment-visibility");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "invoice-payment-browser-"));
const entry = path.join(tmp, "entry.js");
const componentRoot = path.join(root, "retailedge/public/js");
fs.writeFileSync(
  entry,
  `
import Cashier from ${JSON.stringify(
    path.join(componentRoot, "cashier_my_work/CashierMyWork.vue")
  )};
import Records from ${JSON.stringify(
    path.join(
      componentRoot,
      "professional_selling/ProfessionalSellingRecords.vue"
    )
  )};
import Review from ${JSON.stringify(
    path.join(
      componentRoot,
      "professional_selling/StandardSalesInvoiceCompletionDialog.vue"
    )
  )};
import Customer360 from ${JSON.stringify(
    path.join(componentRoot, "customer_360/Customer360.vue")
  )};
import SalesDashboard from ${JSON.stringify(
    path.join(componentRoot, "sales_dashboard/SalesDashboard.vue")
  )};
window.paymentSurfaceComponents = {Customer360, SalesDashboard};
window.testMount = (kind) => {
 if (window.fixtureApp) window.fixtureApp.unmount();
 const Vue = EdgeSuiteUI.Vue;
 const props = {documents:[{key:"sales-invoice",label:"Sales Invoice",available:true,can_read:true},{key:"quotation",label:"Quotation",available:true,can_read:true}],canUseNativeDesk:false};
 const component = kind === "cashier" ? Cashier : {render() {return Vue.h(Records,{...props,onAction:()=>{this.review=true}})},data(){return {review:false}},};
 const review = {render(){return Vue.h(Review,{open:true,document:{name:"INV-001",doctype:"Sales Invoice"},showNextActions:true})}};
 window.fixtureApp = EdgeSuiteUI.createEdgeApp(kind === "review" ? review : component);
 window.fixtureApp.mount("#app");
};
`
);
const fixture = {
  payment_status: "Partly paid",
  payment_methods: "Bank Transfer, Cash",
  payment_breakdown: [
    { mode_of_payment: "Bank Transfer", amount: 3000, money_amount: 3000 },
    { mode_of_payment: "Cash", amount: 2000, money_amount: 2000 },
  ],
  net_payment_amount: 5000,
  net_money_amount: 5000,
  settled_company_amount: 5000,
  outstanding_amount: 5000,
  outstanding_company_amount: 5000,
  outstanding_currency: "NGN",
  company_currency: "NGN",
  invoice_currency: "NGN",
};
const invoice = {
  name: "INV-001",
  doctype: "Sales Invoice",
  customer: "Demo Customer",
  posting_date: "2026-12-20",
  currency: "NGN",
  grand_total: 10000,
  net_total: 10000,
  taxes: 0,
  docstatus: 1,
  is_return: false,
  return_against: "",
  items: [
    {
      item_code: "DEMO-ITEM",
      item_name: "Demo item",
      qty: 2,
      uom: "Carton",
      stock_qty: 24,
      stock_uom: "Nos",
      rate: 5000,
      amount: 10000,
    },
  ],
  payment_summary: fixture,
  can_edit: false,
  can_submit: false,
};
(async () => {
  await build({
    entryPoints: [entry],
    bundle: true,
    format: "iife",
    outfile: path.join(tmp, "app.js"),
    plugins: [
      {
        name: "shared-vue",
        setup(build) {
          build.onResolve({ filter: /^vue$/ }, () => ({
            path: path.join(
              bench,
              "apps/edgesuite_ui/edgesuite_ui/public/js/edgeui/vue-bridge.js"
            ),
          }));
        },
      },
      vue(),
    ],
    nodePaths: [frappeNode],
    logLevel: "warning",
  });
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.CHROMIUM_EXECUTABLE || "/usr/bin/google-chrome",
    args: ["--no-sandbox"],
  });
  try {
    for (const [label, viewport] of [
      ["desktop", { width: 1440, height: 1000 }],
      ["mobile", { width: 390, height: 844 }],
    ]) {
      const page = await browser.newPage({ viewport, deviceScaleFactor: 1 });
      await page.setContent(
        '<html data-theme="light"><head><style>html,body,#app {width:100%;margin:0;min-height:100vh;} #app {display:block;}</style></head><body><div id="app"></div></body></html>'
      );

      await page.evaluate(
        ({ invoice, fixture }) => {
          window.__ = (value) => value;
          window.frappe = {
            boot: {
              user: { name: "cashier@example.test" },
              sysdefaults: { currency: "NGN" },
            },
            session: { user: "cashier@example.test" },
            user_roles: ["RetailEdgeCashier"],
            datetime: { get_today: () => "2026-12-20" },
            dom: {
              set_style: (s) => {
                const style = document.createElement("style");
                style.textContent = s;
                document.head.append(style);
              },
            },
            call(options) {
              let message = {};
              if (options.method.endsWith("get_my_cashier_activity"))
                message = {
                  date: "2026-12-20",
                  today: "2026-12-20",
                  company: "Demo Retail",
                  branch: "Main",
                  currency: "NGN",
                  user: "Demo Cashier",
                  is_today: false,
                  summary: {
                    gross_sales: 10000,
                    payments_total: 5000,
                    outstanding_total: 5000,
                    outstanding_count: 1,
                    sales_count: 1,
                    transaction_count: 1,
                    net_sales: 10000,
                  },
                  payment_breakdown: fixture.payment_breakdown,
                  recent_activity: [
                    {
                      reference: "INV-001",
                      doctype: "Sales Invoice",
                      type: "Sale",
                      customer: "Demo Customer",
                      posting_time: "10:30",
                      total: 10000,
                      paid_amount: 5000,
                      outstanding_amount: 5000,
                      status: "Partly Paid",
                      ...fixture,
                    },
                  ],
                };
              else if (
                options.method.endsWith("get_retailedge_business_hub_context")
              )
                message = {
                  navigation_groups: [
                    {
                      label: "My Work",
                      items: [
                        {
                          label: "My Work",
                          target_type: "Page",
                          target: "cashier-my-work",
                        },
                        {
                          label: "Make a Sale",
                          target_type: "Page",
                          target: "make-sale",
                        },
                      ],
                    },
                  ],
                  context: {
                    company: "Demo Retail",
                    branch: "Main",
                    user_name: "Demo Cashier",
                  },
                };
              else if (options.method.endsWith("get_my_invoice_details"))
                message = invoice;
              else if (options.method.endsWith("get_professional_selling_list"))
                message = {
                  rows: [
                    {
                      ...invoice,
                      ...fixture,
                      status: "Partly Paid",
                      actions: [{ value: "view", label: "View Invoice" }],
                    },
                  ],
                  has_more: false,
                  date_field: "posting_date",
                  party_field: "customer",
                };
              else if (
                options.method.endsWith(
                  "get_standard_sales_invoice_completion_preview"
                )
              )
                message = invoice;
              const response = { message };
              options.callback?.(response);
              return Promise.resolve(response);
            },
          };
        },
        { invoice, fixture }
      );
      const runtime = fs
        .readdirSync(path.join(runtimeRoot, "js"))
        .find((n) => /^edgesuite_ui\.bundle\..+\.js$/.test(n));
      await addStyles(page);
      await page.addScriptTag({ path: path.join(runtimeRoot, "js", runtime) });
      const appCss = path.join(tmp, "app.css");
      if (fs.existsSync(appCss)) await page.addStyleTag({ path: appCss });
      await page.addScriptTag({ path: path.join(tmp, "app.js") });
      await page.evaluate(() => window.testMount("cashier"));
      await page
        .getByRole("button", { name: "INV-001", exact: true })
        .waitFor();
      assert(
        await page.getByText("Bank Transfer, Cash", { exact: true }).isVisible()
      );
      await page
        .getByRole("button", { name: "INV-001", exact: true })
        .scrollIntoViewIfNeeded();
      await page.screenshot({
        path: path.join(output, `cashier-activity-${label}.png`),
        fullPage: false,
      });
      await page.getByRole("button", { name: "INV-001", exact: true }).click();
      await page.getByText("Invoice Details", { exact: true }).waitFor();
      await page.getByText("Payments & Settlement", { exact: true }).waitFor();
      assert(
        await page
          .locator(".invoice-details-table td")
          .filter({ hasText: "Demo item" })
          .isVisible()
      );
      await page.getByText("24 Nos in stock units", { exact: true }).waitFor();
      await page
        .getByText("Payments & Settlement", { exact: true })
        .scrollIntoViewIfNeeded();
      await page.screenshot({
        path: path.join(output, `cashier-invoice-${label}.png`),
        fullPage: false,
      });
      await page
        .getByRole("button", { name: "Close", exact: true })
        .last()
        .click();
      await page
        .getByText("Invoice Details", { exact: true })
        .waitFor({ state: "hidden" });
      await page.evaluate(() => window.testMount("records"));
      await page.getByText("Payment Methods", { exact: true }).waitFor();
      assert(
        await page.getByText("Bank Transfer, Cash", { exact: true }).isVisible()
      );
      await page.screenshot({
        path: path.join(output, `professional-selling-records-${label}.png`),
        fullPage: false,
      });
      await page.getByRole("tab", { name: "Quotation", exact: true }).click();
      await page
        .getByText("Payment Methods", { exact: true })
        .waitFor({ state: "hidden" });
      await page.evaluate(() => window.testMount("review"));
      await page.getByText("Payments & Settlement", { exact: true }).waitFor();
      await page.getByText("(24 Nos in stock units)", { exact: true }).waitFor();
      assert(
        await page
          .getByRole("button", { name: "Print", exact: true })
          .isVisible()
      );
      await page.screenshot({
        path: path.join(output, `professional-selling-view-${label}.png`),
        fullPage: false,
      });
      await page.close();
    }
    console.log(
      "Desktop/mobile cashier read-only detail and Professional Selling view component acceptance PASS"
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
