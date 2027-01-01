const { test, expect } = require("@playwright/test");

const BASE_URL =
  process.env.RETAILEDGE_BASE_URL || "http://retail-browser.localhost:8000";
const PASSWORD =
  process.env.RETAILEDGE_BROWSER_PASSWORD || "RetailEdgeBrowser1!";

const USERS = {
  sales: "browser-sales@example.com",
  manager: "browser-manager@example.com",
  branchManager: "browser-branch-manager@example.com",
  cashier: "browser-cashier@example.com",
  accounts: "browser-accounts@example.com",
  stock: "browser-stock@example.com",
  purchasing: "browser-purchasing@example.com",
  auditor: "browser-auditor@example.com",
  noAccess: "browser-no-access@example.com",
  native: "browser-native@example.com",
};

async function login(context, user) {
  const response = await context.request.post(`${BASE_URL}/api/method/login`, {
    form: { usr: user, pwd: PASSWORD },
  });
  expect(response.ok(), `login failed for ${user}`).toBeTruthy();
  const payload = await response.json();
  // Frappe returns "No App" after a successful login when a System User has
  // deliberately been given no module access. That is the expected no-access fixture.
  expect(String(payload.message || "")).toMatch(/Logged In|No App/i);
}

async function routeDiagnostic(page, route) {
  const body = (
    await page
      .locator("body")
      .innerText()
      .catch(() => "")
  ).slice(0, 4000);
  console.error(
    `ROUTE_DIAGNOSTIC route=/app/${route} url=${page.url()} body=${JSON.stringify(
      body
    )}`
  );
}

async function openProductPage(page, route, title, menuLabel) {
  const runtimeErrors = [];
  const pageErrorHandler = (error) =>
    runtimeErrors.push(`pageerror: ${error.message}`);
  const responseHandler = (response) => {
    const type = response.request().resourceType();
    if (["script", "stylesheet"].includes(type) && response.status() >= 400) {
      runtimeErrors.push(`${response.status()} ${type}: ${response.url()}`);
    }
  };
  page.on("pageerror", pageErrorHandler);
  page.on("response", responseHandler);

  try {
    await page.goto(`${BASE_URL}/app/${route}`, {
      waitUntil: "domcontentloaded",
      timeout: 30_000,
    });
    await page
      .waitForFunction(() => Boolean(window.frappe), null, { timeout: 20_000 })
      .catch(() => {});

    try {
      await page
        .getByRole("heading", { name: title, exact: true })
        .first()
        .waitFor({
          state: "visible",
          timeout: 20_000,
        });
    } catch (error) {
      await routeDiagnostic(page, route);
      throw error;
    }

    if (menuLabel) {
      const productSidebar = page
        .locator(".edge-app-shell .edge-sidebar")
        .first();
      await expect(productSidebar).toBeAttached({ timeout: 15_000 });
      await expect(
        productSidebar.getByText(menuLabel, { exact: true }).first()
      ).toBeAttached({
        timeout: 15_000,
      });
    }
    await page.waitForTimeout(500);
    expect(runtimeErrors, `runtime/asset errors on /app/${route}`).toEqual([]);
  } finally {
    page.off("pageerror", pageErrorHandler);
    page.off("response", responseHandler);
  }
}

async function newPersona(browser, user, options = {}) {
  const context = await browser.newContext({ baseURL: BASE_URL, ...options });
  await login(context, user);
  const page = await context.newPage();
  return { context, page };
}

test("canonical RetailEdge manager reaches Business Hub and Action Centre", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  try {
    await openProductPage(
      page,
      "retailedge-business-hub",
      "Business Hub",
      "Home"
    );
    await openProductPage(
      page,
      "action-center",
      "Action Centre",
      "Operations Review"
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge manager reaches consolidated Shift Reconciliation with specialist workflows preserved", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  try {
    await openProductPage(
      page,
      "pos-closing-variance",
      "Shift Reconciliation",
      "Operations Review"
    );

    const sidebar = page.locator(".edge-app-shell .edge-sidebar").first();
    await expect(
      sidebar.getByText("Daily Sales Audit", { exact: true }).first()
    ).toBeAttached();
    await expect(
      sidebar.getByText("Cashier Expense Review", { exact: true }).first()
    ).toBeAttached();
    await expect(
      sidebar.getByText("Cash Shift Verification", { exact: true })
    ).toHaveCount(0);
    await expect(
      sidebar.getByText("Daily Sales Audit Register", { exact: true })
    ).toHaveCount(0);

    await expect(
      page.getByText("Date Range", { exact: true }).first()
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Open Sales Audit Review", exact: true })
    ).toBeVisible();
    const nextActionOrEmptyState = page
      .getByText("Next Action", { exact: true })
      .first()
      .or(
        page.getByText("No shift reconciliation found", { exact: true }).first()
      );
    await expect(nextActionOrEmptyState).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge branch manager reaches Shift Reconciliation", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.branchManager);
  try {
    await openProductPage(
      page,
      "pos-closing-variance",
      "Shift Reconciliation",
      "Operations Review"
    );
    await expect(
      page.getByText("Date Range", { exact: true }).first()
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("Branch Manager without native sales roles sees an actionable selling access explanation", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.branchManager);
  try {
    await openProductPage(page, "professional-selling", "Professional Selling");
    await expect(page.getByText("Selling documents unavailable", { exact: true })).toBeVisible();
    await expect(page.getByText(/review your selling permissions/i).first()).toBeVisible();
    await expect(page.locator(".selling-stage")).toHaveCount(0);
    await expect(page.locator(".selling-record-tab")).toHaveCount(0);
  } finally {
    await context.close().catch(() => {});
  }
});

test("Accounts User reaches Shift Reconciliation", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.accounts);
  try {
    await openProductPage(
      page,
      "pos-closing-variance",
      "Shift Reconciliation",
      "Operations Review"
    );
    await expect(
      page.getByRole("button", { name: "Open Sales Audit Review", exact: true })
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge cashier cannot open Shift Reconciliation", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.cashier);
  try {
    await page.goto(`${BASE_URL}/app/pos-closing-variance`, {
      waitUntil: "domcontentloaded",
      timeout: 30_000,
    });
    await page.waitForTimeout(1_000);
    const body = await page.locator("body").innerText();
    const titleVisible = await page
      .getByRole("heading", { name: "Shift Reconciliation", exact: true })
      .first()
      .isVisible()
      .catch(() => false);
    expect(titleVisible).toBeFalsy();
    expect(body).toMatch(
      /not permitted|permission|access denied|not allowed|do not have access/i
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge manager sees one fuzzy Period on remaining control surfaces", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  try {
    await openProductPage(
      page,
      "business-control-center",
      "Business Control Centre"
    );
    await expect(
      page.getByText("Period", { exact: true }).first()
    ).toBeVisible();
    await expect(page.getByText("From Date", { exact: true })).toHaveCount(0);
    await expect(page.getByText("To Date", { exact: true })).toHaveCount(0);

    await openProductPage(
      page,
      "stock-accounting-integrity",
      "Stock & Accounting Integrity"
    );
    await expect(
      page.getByText("Period", { exact: true }).first()
    ).toBeVisible();
    await expect(page.getByText("From Date", { exact: true })).toHaveCount(0);
    await expect(page.getByText("As On Date", { exact: true })).toHaveCount(0);
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge manager reaches Reports Centre and can search the permitted catalogue", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  try {
    await openProductPage(page, "reports-centre", "Reports Centre", "Reports");
    const search = page.getByRole("searchbox", { name: "Find a report" });
    await expect(search).toBeVisible();
    await search.fill("cash");
    const catalogue = page.locator(".reports-centre");
    await expect(
      catalogue.getByText("Cash Movement", { exact: true }).first()
    ).toBeVisible();
    await expect(
      catalogue.getByText("Cash Commitments", { exact: true }).first()
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge cashier Reports Centre does not expose Native Desk financial reports", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.cashier);
  try {
    await openProductPage(page, "reports-centre", "Reports Centre", "Reports");
    const catalogue = page.locator(".reports-centre");
    await expect(catalogue.getByText("Financial", { exact: true })).toHaveCount(
      0
    );
    await expect(
      catalogue.getByText("Expense Register", { exact: true }).first()
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge manager reaches Payment & Settlement Analysis from governed reporting", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  try {
    await openProductPage(
      page,
      "payment-settlement-analysis",
      "Payment & Settlement Analysis",
      "Reports"
    );
    await expect(
      page.getByText("Payment Methods", { exact: true }).first()
    ).toBeVisible();
    await expect(
      page.getByText("Analysis View", { exact: true }).first()
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("Accounts User reaches Purchase Analysis with governed presets", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.accounts);
  try {
    await openProductPage(
      page,
      "purchase-analysis",
      "Purchase Analysis",
      "Reports"
    );
    await expect(
      page.getByText("Purchase Trend", { exact: true }).first()
    ).toBeVisible();
    await expect(
      page.getByText("Group By", { exact: true }).first()
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("Purchase User reaches Supplier Performance with evidence-backed measures", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.purchasing);
  try {
    await openProductPage(
      page,
      "supplier-performance",
      "Supplier Performance",
      "Reports"
    );
    await expect(
      page.getByText("Current Outstanding", { exact: true }).first()
    ).toBeVisible();
    await expect(
      page.getByText("Payables Basis", { exact: true }).first()
    ).toBeVisible();
    await expect(page.getByText(/Current outstanding ·/).first()).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("Accounts User reaches Expense Analysis with governed presets", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.accounts);
  try {
    await openProductPage(
      page,
      "expense-analysis",
      "Expense Analysis",
      "Reports"
    );
    await expect(
      page.getByText("Expense Trend", { exact: true }).first()
    ).toBeVisible();
    await expect(
      page.getByText("Group By", { exact: true }).first()
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge cashier cannot open Payment & Settlement Analysis", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.cashier);
  try {
    await page.goto(`${BASE_URL}/app/payment-settlement-analysis`, {
      waitUntil: "domcontentloaded",
      timeout: 30_000,
    });
    await page.waitForTimeout(1_000);
    const body = await page.locator("body").innerText();
    const titleVisible = await page
      .getByRole("heading", {
        name: "Payment & Settlement Analysis",
        exact: true,
      })
      .first()
      .isVisible()
      .catch(() => false);
    expect(titleVisible).toBeFalsy();
    expect(body).toMatch(
      /not permitted|permission|access denied|not allowed|do not have access/i
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("canonical RetailEdge cashier reaches My Work but not banking control pages", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.cashier);
  try {
    // The cashier home is now My Work; Business Hub may redirect to it.
    // Test the authorized operational landing route, not the old home title.
    await openProductPage(
      page,
      "cashier-my-work",
      "My Work",
      "Home"
    );

    // The role-exact cashier has no generic Payment Entry read authority.
    // Verify the intended operational register, not merely its Page header.
    const depositShortcut = page.getByRole("button", { name: "Cash Deposits", exact: true });
    await expect(depositShortcut).toBeVisible({ timeout: 20_000 });
    const depositResponse = page.waitForResponse(
      response => response.url().includes("retailedge.cash_deposit_register.list_cash_deposits"),
      { timeout: 30_000 }
    );
    await depositShortcut.click();
    const depositResult = await depositResponse;
    expect(depositResult.ok()).toBeTruthy();
    const depositPayload = (await depositResult.json()).message;
    expect(depositPayload.native_review).toBe(false);
    expect(Array.isArray(depositPayload.rows)).toBeTruthy();
    await expect(page.getByRole("heading", { name: "Cash Deposit Register", exact: true })).toBeVisible();
    await expect(page.getByText("Submitted deposits", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Review", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Advanced", exact: true })).toHaveCount(0);

    await page.goto(`${BASE_URL}/app/banking-readiness`, {
      waitUntil: "domcontentloaded",
      timeout: 30_000,
    });
    await page.waitForTimeout(1_000);
    const body = await page.locator("body").innerText();
    const titleVisible = await page
      .getByText("Banking Setup & Readiness", { exact: true })
      .first()
      .isVisible()
      .catch(() => false);
    expect(titleVisible).toBeFalsy();
    expect(body).toMatch(
      /not permitted|permission|access denied|not allowed|do not have access/i
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("Accounts User reaches Action Centre and both banking EdgeSuite pages with reconciliation sidebar", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.accounts);
  try {
    await openProductPage(
      page,
      "retailedge-business-hub",
      "Business Hub",
      "Home"
    );
    await openProductPage(
      page,
      "action-center",
      "Action Centre",
      "Operations Review"
    );
    await openProductPage(
      page,
      "banking-readiness",
      "Banking Setup & Readiness",
      "Banking & Reconciliation"
    );
    await openProductPage(
      page,
      "bank-matching-reconciliation",
      "Bank Matching & Reconciliation",
      "Banking & Reconciliation"
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("Stock User reaches Business Hub and Stock Position", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.stock);
  try {
    await openProductPage(
      page,
      "retailedge-business-hub",
      "Business Hub",
      "Home"
    );
    await openProductPage(page, "stock-position", "Stock Position", "Stock");
  } finally {
    await context.close().catch(() => {});
  }
});

test("Business Hub remains usable at narrow mobile width", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager, {
    viewport: { width: 390, height: 844 },
  });
  try {
    await openProductPage(
      page,
      "retailedge-business-hub",
      "Business Hub",
      "Home"
    );
    const overflow = await page.evaluate(() =>
      Math.max(
        0,
        document.documentElement.scrollWidth -
          document.documentElement.clientWidth
      )
    );
    expect(overflow).toBeLessThanOrEqual(4);
  } finally {
    await context.close().catch(() => {});
  }
});

test("RetailEdge auditor reaches governed reports but not operational Business Hub", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.auditor);
  try {
    await openProductPage(page, "reports-centre", "Reports Centre", "Reports");
    await page.goto(BASE_URL + "/app/retailedge-business-hub", {
      waitUntil: "domcontentloaded",
      timeout: 30_000,
    });
    await page.waitForTimeout(1_000);
    const body = await page.locator("body").innerText();
    await expect(
      page.getByRole("heading", { name: "Business Hub", exact: true })
    ).toHaveCount(0);
    expect(body).toMatch(
      /not permitted|permission|access denied|not allowed|do not have access/i
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("user without RetailEdge access is denied Page and direct context API access", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.noAccess);
  try {
    const response = await context.request.get(
      BASE_URL +
        "/api/method/retailedge.navigation_consolidation.get_retailedge_business_hub_context"
    );
    expect(response.status()).toBe(403);
    await page.goto(BASE_URL + "/app/reports-centre", {
      waitUntil: "domcontentloaded",
      timeout: 30_000,
    });
    await page.waitForTimeout(1_000);
    const body = await page.locator("body").innerText();
    await expect(
      page.getByRole("heading", { name: "Reports Centre", exact: true })
    ).toHaveCount(0);
    expect(body).toMatch(
      /not permitted|permission|access denied|not allowed|do not have access/i
    );
  } finally {
    await context.close().catch(() => {});
  }
});

test("System Manager sees the Back to Desk advanced action", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.native);
  try {
    await openProductPage(
      page,
      "retailedge-business-hub",
      "Business Hub",
      "Home"
    );
    await expect(
      page.getByRole("link", {
        name: "Back to Desk — Advanced ERPNext",
        exact: true,
      })
    ).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("Vue runtime contract: Business Hub renders a styled EdgeSuite shell, not raw custom elements", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.manager, {
    viewport: { width: 1280, height: 800 },
  });
  const vueErrors = [];
  page.on("pageerror", (error) => {
    if (/refs|failed to resolve component/i.test(error.message))
      vueErrors.push(error.message);
  });
  try {
    await openProductPage(
      page,
      "retailedge-business-hub",
      "Business Hub",
      "Home"
    );
    await expect(
      page.locator("edgeappshell, edgepagelayout, edgepageheader")
    ).toHaveCount(0);
    const sidebar = page.locator(".edge-app-shell .edge-sidebar").first();
    await expect(sidebar).toBeVisible();
    const width = await sidebar.evaluate(
      (el) => el.getBoundingClientRect().width
    );
    expect(
      width,
      "Styled sidebar must have bounded desktop width"
    ).toBeGreaterThan(60);
    expect(width, "Unstyled full-width fallback must fail").toBeLessThan(420);
    // Validate the real Business Hub component tree. Vue's private
    // _instance property is not a stable production-build contract.
    const hubAppRoot = page.locator(".retailedge-business-hub-app-root");
    await expect(hubAppRoot.locator(".edge-app-shell")).toBeVisible();
    await expect(hubAppRoot.locator(".edge-sidebar")).toBeVisible();
    expect(vueErrors).toEqual([]);
  } finally {
    await context.close().catch(() => {});
  }
});

test("Vue runtime contract: Professional Selling preserves nested template refs", async ({
  browser,
}) => {
  const { context, page } = await newPersona(browser, USERS.sales, {
    viewport: { width: 1280, height: 800 },
  });
  const vueErrors = [];
  page.on("pageerror", (error) => {
    if (/refs|failed to resolve component/i.test(error.message))
      vueErrors.push(error.message);
  });
  try {
    await openProductPage(page, "professional-selling", "Professional Selling");
    await expect(
      page.locator(".retailedge-professional-selling-root .edge-app-shell")
    ).toBeVisible();
    await expect(
      page.locator("edgeappshell, edgepagelayout, edgepageheader")
    ).toHaveCount(0);
    await expect(page.locator(".professional-selling-load-error")).toHaveCount(
      0
    );
    // Exercise the parent-to-child $refs.sellingRecords.selectDocument()
    // path through its public UI behaviour, not private Vue internals.
    const recordStages = page.locator(".selling-stage").filter({
      has: page.getByRole("button", { name: "View records", exact: true }),
    });
    await expect(page.locator(".selling-records-panel")).toBeVisible();
    const count = await recordStages.count();
    expect(
      count,
      "Need two readable document types to prove tab switching"
    ).toBeGreaterThan(1);
    const targetStage = recordStages.nth(1);
    const documentLabel = (await targetStage.locator("h3").innerText()).trim();
    const tab = page.locator(".selling-records-panel").getByRole("tab", {
      name: documentLabel,
      exact: true,
    });
    await expect(tab).toBeVisible();
    await expect(tab).toHaveAttribute("aria-selected", "false");
    await targetStage
      .getByRole("button", { name: "View records", exact: true })
      .click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
    expect(vueErrors).toEqual([]);
  } finally {
    await context.close().catch(() => {});
  }
});


test("Stock Count register uses the existing inventory menu and a date-only count sheet", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  try {
    await openProductPage(page, "stock-count", "Stock Count Register", "Stock Count");
    await expect(page.getByRole("button", { name: "New Stock Count", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Batch Counts", exact: true })).toHaveCount(0);
    const denied = await context.request.get(`${BASE_URL}/api/method/retailedge.stock_count_workspace.get_register?basis=Batch`);
    expect(denied.ok()).toBeFalsy();
    expect(await denied.text()).toMatch(/PermissionError|permission|access/i);
    await page.getByRole("button", { name: "New Stock Count", exact: true }).click();
    await expect(page.getByRole("heading", { name: "New Stock Count", exact: true })).toBeVisible();
    await expect(page.getByLabel("As at Date", { exact: true })).toHaveAttribute("type", "date");
    await expect(page.locator(".count-page input[type='datetime-local'], .count-page input[type='time']")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Save Draft", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Approve Count", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Back to Register", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Stock Count Register", exact: true })).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});

test("unauthorized user cannot access Stock Count register directly", async ({ browser }) => {
  const { context } = await newPersona(browser, USERS.noAccess);
  try {
    const response = await context.request.get(`${BASE_URL}/api/method/retailedge.stock_count_workspace.get_register`);
    expect(response.ok()).toBeFalsy();
    expect(await response.text()).toMatch(/PermissionError|permission|access/i);
  } finally {
    await context.close().catch(() => {});
  }
});


// Simulate only the gated browser contract; the native integration test
// verifies the real Administrator-only endpoints and persisted evidence.
test("batch count presentation preserves lot rows and immutable recount history without approval actions", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  const batch = {
    name: "SC-QA-BATCH", count_basis: "Batch", docstatus: 0, count_status: "Counting",
    action_status: "Counting", company: "Example Company", branch: "Example Branch",
    warehouse: "Example Warehouse", as_at_date: "2026-12-26", modified: "saved",
    can_edit: true, can_approve: false, can_recount: true, can_abandon: true,
    can_prepare_reconciliation: false, items_counted: 2, variance_items: 2, notes: "",
    items: [
      { item_code: "LOT-QA", item_name: "Batch QA Item", batch_no: "LOT-A", stock_uom: "Nos", counted: 1, system_qty: 4, physical_qty: 3, variance_qty: -1 },
      { item_code: "LOT-QA", item_name: "Batch QA Item", batch_no: "LOT-B", stock_uom: "Nos", counted: 1, system_qty: 2, physical_qty: 3, variance_qty: 1 },
    ],
    quantity_differences: [{ stock_uom: "Nos", shortage_qty: 1, excess_qty: 1 }],
  };
  const replacement = {
    ...batch, name: "SC-QA-REPLACEMENT", is_recount: true, items_counted: 0, variance_items: 0,
    items: batch.items.map(row => ({ ...row, counted: 0, physical_qty: 0, variance_qty: 0 })),
    quantity_differences: [],
  };
  const closed = {
    ...batch, action_status: "Recounted", can_edit: false, can_recount: false, can_abandon: false,
    recount: { status: "Recounted", reason: "Repeat physical count", requested_by: "Administrator", replacement_count: replacement.name },
  };
  let recounted = false;
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_context*", async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      json.message.can_view_batch = true;
      json.message.can_capture_batch = true;
      await route.fulfill({ response, json });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*", async (route) => {
      const request = route.request();
      const isBatch = (request.postData() || "").includes("Batch") || request.url().includes("basis=Batch");
      await route.fulfill({ json: { message: { rows: isBatch ? (recounted ? [closed, replacement] : [batch]) : [], page: 1, has_next: false, has_previous: false } } });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_batch_count*", (route) => {
      const request = route.request();
      const isReplacement = (request.postData() || "").includes(replacement.name) || request.url().includes(replacement.name);
      return route.fulfill({ json: { message: isReplacement ? replacement : recounted ? closed : batch } });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.start_batch_recount*", (route) => {
      recounted = true;
      return route.fulfill({ json: { message: replacement } });
    });
    await openProductPage(page, "stock-count", "Stock Count Register", "Stock Count");
    await page.getByRole("button", { name: "Batch Counts", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Batch Count Register", exact: true })).toBeVisible();
    await expect(page.getByText("Batches Counted", { exact: true })).toBeVisible();
    await page.getByText(batch.name, { exact: true }).click();
    await expect(page.getByRole("heading", { name: batch.name, exact: true })).toBeVisible();
    await expect(page.getByText("LOT-A", { exact: true })).toBeVisible();
    await expect(page.getByText("LOT-B", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Save Draft", exact: true })).toBeVisible();
    for (const label of ["Remove", "Approve Count", "Review Valuation", "Prepare Reconciliation"]) {
      await expect(page.getByRole("button", { name: label, exact: true })).toHaveCount(0);
    }
    const start = page.getByRole("button", { name: "Start Recount", exact: true });
    await expect(start).toBeDisabled();
    await expect(page.getByRole("button", { name: "Abandon Count", exact: true })).toBeDisabled();
    await page.locator(".count-card").filter({ has: page.getByRole("heading", { name: "Recount or abandon", exact: true }) }).locator("textarea").fill("Repeat physical count");
    await expect(start).toBeEnabled();
    page.once("dialog", dialog => dialog.accept());
    await start.click();
    await expect(page.getByRole("heading", { name: replacement.name, exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Back to Register", exact: true }).click();
    await page.getByText(batch.name, { exact: true }).click();
    await expect(page.getByRole("heading", { name: batch.name, exact: true })).toBeVisible();
    await expect(page.getByText("Recount reason: Repeat physical count", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Save Draft", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Start Recount", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Open Replacement Count", exact: true }).click();
    await expect(page.getByRole("heading", { name: replacement.name, exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Back to Register", exact: true }).click();
    await page.getByRole("button", { name: "Item Counts", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Stock Count Register", exact: true })).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});


// Presentation contract only; the native integration fixture exercises actual read permissions.
test("batch count read-only persona can open evidence without creating or editing counts", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  const count = {
    name: "SC-QA-READ-ONLY", count_basis: "Batch", docstatus: 0, count_status: "Counting",
    action_status: "Counting", company: "Example Company", branch: "Example Branch",
    warehouse: "Example Warehouse", as_at_date: "2026-12-26", modified: "saved",
    can_edit: false, can_approve: false, can_recount: false, can_abandon: false,
    can_prepare_reconciliation: false, items_counted: 1, variance_items: 1,
    items: [{ item_code: "LOT-READ", item_name: "Batch Evidence Item", batch_no: "LOT-READ-A", stock_uom: "Nos", counted: 1, system_qty: 4, physical_qty: 3, variance_qty: -1 }],
  };
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_context*", async route => {
      const response = await route.fetch();
      const json = await response.json();
      Object.assign(json.message, { can_view_batch: true, can_capture_batch: false, can_create: true });
      await route.fulfill({ response, json });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*", route => {
      const request = route.request();
      const batch = (request.postData() || "").includes("Batch") || request.url().includes("basis=Batch");
      return route.fulfill({ json: { message: { rows: batch ? [count] : [], page: 1, has_next: false, has_previous: false } } });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_batch_count*", route => route.fulfill({ json: { message: count } }));
    await openProductPage(page, "stock-count", "Stock Count Register", "Stock Count");
    await expect(page.getByRole("button", { name: "New Stock Count", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Batch Counts", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Batch Count Register", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "New Batch Count", exact: true })).toHaveCount(0);
    await page.getByText(count.name, { exact: true }).click();
    await expect(page.getByText("LOT-READ-A", { exact: true })).toBeVisible();
    await expect(page.getByText(/This batch count is read-only/)).toBeVisible();
    for (const label of ["Save Draft", "Start Recount", "Abandon Count", "Approve Count", "Review Valuation", "Prepare Reconciliation"]) {
      await expect(page.getByRole("button", { name: label, exact: true })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Back to Register", exact: true }).click();
    await page.getByRole("button", { name: "Item Counts", exact: true }).click();
    await expect(page.getByRole("button", { name: "New Stock Count", exact: true })).toBeVisible();
  } finally {
    await context.close().catch(() => {});
  }
});


// Simulated qualified review contract; native fixture exercises actual ERPNext
// valuation, independent submit, selected-lot draft and posting denial.
test("batch review displays separate costs and uses batch approval and native draft actions", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  const valuation = { currency: "NGN", cost_available: true, shortage_value: 100, excess_value: 160, net_variance_value: 60 };
  const count = {
    name: "SC-QA-REVIEW", count_basis: "Batch", docstatus: 0, count_status: "Ready for Review",
    action_status: "Ready for Review", company: "Example Company", branch: "Example Branch",
    warehouse: "Example Warehouse", as_at_date: "2026-12-26", modified: "saved",
    can_edit: false, can_approve: true, can_recount: false, can_abandon: false,
    can_prepare_reconciliation: false, items_counted: 2, variance_items: 2,
    items: [
      { item_code: "LOT-COST", item_name: "Costed Item", batch_no: "LOT-COST-A", stock_uom: "Nos", counted: 1, system_qty: 4, physical_qty: 3, variance_qty: -1, reason: "Damaged stock" },
      { item_code: "LOT-COST", item_name: "Costed Item", batch_no: "LOT-COST-B", stock_uom: "Nos", counted: 1, system_qty: 2, physical_qty: 3, variance_qty: 1, reason: "Found stock" },
    ],
  };
  const approved = { ...count, docstatus: 1, count_status: "Awaiting Reconciliation", action_status: "Awaiting Reconciliation",
    can_approve: false, can_prepare_reconciliation: true, approved_by: "Reviewer", valuation };
  const prepared = { ...approved, action_status: "Reconciliation Draft", can_prepare_reconciliation: false,
    reconciliation: { name: "SR-QA-BATCH", status: "Reconciliation Draft", docstatus: 0 } };
  let current = count;
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_context*", async route => {
      const response = await route.fetch();
      const json = await response.json();
      Object.assign(json.message, { can_view_batch: true, can_capture_batch: false, show_batch_costs: true });
      await route.fulfill({ response, json });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*", route => {
      const req = route.request();
      const batch = (req.postData() || "").includes("Batch") || req.url().includes("basis=Batch");
      return route.fulfill({ json: { message: { rows: batch ? [current] : [], page: 1, has_next: false, has_previous: false } } });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_batch_count*", route => route.fulfill({ json: { message: current } }));
    await page.route("**/api/method/retailedge.stock_count_workspace.preview_batch_valuation*", route => route.fulfill({ json: { message: valuation } }));
    await page.route("**/api/method/retailedge.stock_count_workspace.approve_batch_count*", route => {
      current = approved;
      return route.fulfill({ json: { message: current } });
    });
    await page.route("**/api/method/retailedge.stock_count_reconciliation.create_reconciliation_draft*", route => {
      current = prepared;
      return route.fulfill({ json: { message: { name: "SR-QA-BATCH", docstatus: 0 } } });
    });
    await openProductPage(page, "stock-count", "Stock Count Register", "Stock Count");
    await page.getByRole("button", { name: "Batch Counts", exact: true }).click();
    await page.getByText(count.name, { exact: true }).click();
    await page.getByRole("button", { name: "Review Valuation", exact: true }).click();
    await expect(page.getByText("Shortage value", { exact: true })).toBeVisible();
    await expect(page.getByText("Excess value", { exact: true })).toBeVisible();
    await expect(page.getByText("Net variance value", { exact: true })).toBeVisible();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "Approve Count", exact: true }).click();
    await expect(page.getByText(/Approved by Reviewer/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Approve Count", exact: true })).toHaveCount(0);
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "Prepare Reconciliation", exact: true }).click();
    await expect(page.getByText("This adjustment is awaiting stock posting authorization.", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Prepare Reconciliation", exact: true })).toHaveCount(0);
  } finally {
    await context.close().catch(() => {});
  }
});


test("serial counts retain exact identity and require an explicit presence choice", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  let sheet = {
    name: "SC-QA-SERIAL", count_basis: "Serial", docstatus: 0, count_status: "Counting", action_status: "Counting",
    company: "Example Company", branch: "Example Branch", warehouse: "Example Warehouse",
    as_at_date: "2026-12-26", modified: "saved", can_edit: true, native_editable: false,
    can_approve: false, can_recount: false, can_abandon: false, can_prepare_reconciliation: false,
    items_counted: 0, variance_items: 0, items: [
      {item_code:"TRACKED", item_name:"Tracked item", serial_no:"SER-1", batch_no:"LOT-1", stock_uom:"Nos", counted:0, system_qty:1, physical_qty:0, variance_qty:0},
      {item_code:"TRACKED", item_name:"Tracked item", serial_no:"SER-2", batch_no:"LOT-1", stock_uom:"Nos", counted:0, system_qty:1, physical_qty:0, variance_qty:0},
    ],
  };
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_context*", async route => {
      const response = await route.fetch();
      const json = await response.json();
      Object.assign(json.message, { can_view_serial:true, can_capture_serial:true, can_create:true });
      await route.fulfill({ response, json });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*", route => {
      const req = route.request();
      const serial = (req.postData() || "").includes("Serial") || req.url().includes("basis=Serial");
      return route.fulfill({ json: { message: { rows:serial?[sheet]:[], page:1, has_next:false, has_previous:false } } });
    });
    await page.route("**/api/method/retailedge.stock_count_workspace.get_serial_count*", route => route.fulfill({json:{message:sheet}}));
    let saved;
    await page.route("**/api/method/retailedge.stock_count_workspace.save_serial_count*", async route => {
      const payload = new URLSearchParams(route.request().postData() || "");
      let values = payload.get("values");
      if (!values) values = route.request().postDataJSON().values;
      const parsed = typeof values === "string" ? JSON.parse(values) : values;
      saved = parsed.items;
      sheet = {...sheet, items_counted:2, variance_items:1, items:sheet.items.map((row,i)=>({...row,...saved[i]}))};
      await route.fulfill({json:{message:sheet}});
    });
    await openProductPage(page, "stock-count", "Stock Count Register", "Stock Count");
    await page.getByRole("button",{name:"Serial Counts",exact:true}).click();
    await expect(page.getByRole("heading",{name:"Serial Count Register",exact:true})).toBeVisible();
    await page.getByText(sheet.name,{exact:true}).click();
    const first = page.locator(".count-item").filter({has:page.getByText("SER-1",{exact:true})});
    const second = page.locator(".count-item").filter({has:page.getByText("SER-2",{exact:true})});
    await expect(first.getByText("Not counted",{exact:true})).toBeVisible();
    await first.getByRole("button",{name:"Present",exact:true}).click();
    await second.getByRole("button",{name:"Missing",exact:true}).click();
    await expect(first.getByRole("button",{name:"Present",exact:true})).toHaveAttribute("aria-pressed","true");
    await expect(second.getByRole("button",{name:"Missing",exact:true})).toHaveAttribute("aria-pressed","true");
    await second.getByRole("button",{name:"Reason for difference: TRACKED / LOT-1 / SER-2",exact:true}).click();
    await page.getByRole("option",{name:"Missing stock",exact:true}).click();
    await page.getByRole("button",{name:"Save Draft",exact:true}).click();
    await expect.poll(()=>saved).toEqual([
      expect.objectContaining({serial_no:"SER-1",batch_no:"LOT-1",counted:1,physical_qty:1}),
      expect.objectContaining({serial_no:"SER-2",batch_no:"LOT-1",counted:1,physical_qty:0,reason:"Missing stock"}),
    ]);
    for(const label of ["Remove","Approve Count","Review Valuation","Prepare Reconciliation"])
      await expect(page.getByRole("button",{name:label,exact:true})).toHaveCount(0);
    await page.getByRole("button",{name:"Back to Register",exact:true}).click();
    await page.getByRole("button",{name:"Item Counts",exact:true}).click();
    await expect(page.getByRole("heading",{name:"Stock Count Register",exact:true})).toBeVisible();
  } finally {
    await context.close().catch(()=>{});
  }
});

// The real native integration test covers the scoped loader. This mocked
// browser contract exercises the full 500-row payload without posting stock.
test("ordinary 500-row stock sheet preserves keyboard progression and explicit zero", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  const items = Array.from({length:500}, (_,i)=>({
    item_code:"COUNT-" + String(i+1).padStart(3,"0"), item_name:"Item " + (i+1),
    stock_uom:"Nos", counted:0, system_qty:5, physical_qty:0, variance_qty:0,
  }));
  let sheet = {
    name:"SC-QA-HIGH-VOLUME",count_basis:"Item",docstatus:0,count_status:"Counting",action_status:"Counting",
    company:"Example Company",branch:"Example Branch",warehouse:"Example Warehouse",as_at_date:"2026-12-26",
    modified:"saved",can_edit:true,can_approve:false,items_counted:0,variance_items:0,items,
  };
  let saved;
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*", route =>
      route.fulfill({json:{message:{rows:[sheet],page:1,has_next:false,has_previous:false}}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.get_count*", route =>
      route.fulfill({json:{message:sheet}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.save_count*", async route => {
      let values = new URLSearchParams(route.request().postData() || "").get("values");
      if(!values) values=route.request().postDataJSON().values;
      saved=(typeof values==="string" ? JSON.parse(values) : values).items;
      sheet={...sheet,items_counted:saved.filter(row=>row.counted).length,
        items:items.map((row,i)=>({...row,...saved[i]}))};
      await route.fulfill({json:{message:sheet}});
    });
    await openProductPage(page,"stock-count","Stock Count Register","Stock Count");
    await page.getByText(sheet.name,{exact:true}).click();
    const quantity = code => page.getByRole("spinbutton",{name:"Physical quantity: COUNT-"+code,exact:true});
    await expect(quantity("001")).toHaveValue("");
    await quantity("001").fill("0");
    await quantity("001").press("Enter");
    await expect(quantity("002")).toBeFocused();
    await expect(quantity("002")).toHaveValue("");
    await quantity("002").fill("5");
    const reason = code => page.getByRole("button",{name:"Reason for difference: COUNT-"+code,exact:true});
    const custom = code => page.getByRole("textbox",{name:"Custom reason: COUNT-"+code,exact:true});
    await expect(reason("002")).toHaveCount(0);
    await expect(reason("001")).toHaveText(/Select reason/);
    await reason("001").press("Enter");
    await reason("001").press("Home");
    await reason("001").press("Enter");
    await expect(reason("001")).toHaveText(/Counting error/);
    await quantity("050").fill("8");
    await reason("050").click();
    await page.getByRole("option",{name:"Other / Custom reason",exact:true}).click();
    await expect(custom("050")).toHaveValue("");
    await custom("050").fill("Found during shelf inspection");
    await quantity("050").press("Enter");
    await expect(quantity("051")).toBeFocused();
    await quantity("051").fill("4");
    await reason("051").click();
    await page.getByRole("option",{name:"Other / Custom reason",exact:true}).click();
    await expect(custom("051")).toHaveValue("");
    await expect(page.getByText(/1 difference needs a reason before approval/)).toBeVisible();
    await expect(page.getByText(/500 selected · 4 counted · 496 pending/)).toBeVisible();
    await page.getByRole("button",{name:"Save Draft",exact:true}).click();
    await expect.poll(()=>saved?.length).toBe(500);
    expect(saved[0]).toMatchObject({item_code:"COUNT-001",counted:1,reason:"Counting error"});
    expect(saved[1]).toMatchObject({item_code:"COUNT-002",reason:""});
    expect(saved[49]).toMatchObject({item_code:"COUNT-050",reason:"Found during shelf inspection"});
    expect(saved[50]).toMatchObject({item_code:"COUNT-051",reason:""});
    expect(Number(saved[0].physical_qty)).toBe(0);
    expect(saved[2]).toMatchObject({item_code:"COUNT-003",counted:0,physical_qty:0});
    expect(saved[50]).toMatchObject({item_code:"COUNT-051",counted:1});
    expect(Number(saved[50].physical_qty)).toBe(4);
    await expect(quantity("051")).toHaveValue("4");
    await page.getByRole("button",{name:"Previous items",exact:true}).click();
    await expect(quantity("001")).toHaveValue("0");
    await expect(quantity("003")).toHaveValue("");
    await expect(reason("001")).toHaveText(/Counting error/);
    await expect(custom("050")).toHaveValue("Found during shelf inspection");
    await page.getByRole("button",{name:"Back to Register",exact:true}).click();
    await page.getByText(sheet.name,{exact:true}).click();
    await expect(quantity("001")).toHaveValue("0");
    await expect(quantity("003")).toHaveValue("");
    await expect(reason("001")).toHaveText(/Counting error/);
    await expect(custom("050")).toHaveValue("Found during shelf inspection");
    await reason("001").click();
    await page.getByRole("option",{name:"Clear reason",exact:true}).click();
    await expect(reason("001")).toHaveText(/Select reason/);
    await reason("001").click();
    await page.getByRole("option",{name:"Counting error",exact:true}).click();
    // Simulate a submitted count returned by the governed endpoint; reason
    // controls must disappear while the approved evidence remains readable.
    sheet={...sheet,docstatus:1,can_edit:false,action_status:"Reconciled"};
    await page.getByRole("button",{name:"Back to Register",exact:true}).click();
    await page.getByText(sheet.name,{exact:true}).click();
    await expect(page.getByText("Counting error",{exact:true})).toBeVisible();
    await expect(reason("001")).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Save Draft",exact:true})).toHaveCount(0);
  } finally {
    await context.close().catch(()=>{});
  }
});

test("ordinary saved count can add an uncounted item and read complete difference reasons", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  let sheet = {
    name:"SC-QA-APPEND",count_basis:"Item",docstatus:0,count_status:"Ready for Review",action_status:"Ready for Review",
    company:"Example Company",branch:"Example Branch",warehouse:"Example Warehouse",as_at_date:"2026-12-26",
    modified:"saved",can_edit:true,can_approve:true,items_counted:1,variance_items:1,
    items:[{item_code:"COUNT-OLD",item_name:"Original item",stock_uom:"Nos",counted:1,system_qty:5,physical_qty:4,
      variance_qty:-1,reason:"Damaged stock"}],
  };
  let submitted;
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*", route =>
      route.fulfill({json:{message:{rows:[sheet],page:1,has_next:false,has_previous:false}}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.get_count*", route =>
      route.fulfill({json:{message:sheet}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.search_options*", route =>
      route.fulfill({json:{message:[{value:"COUNT-NEW",label:"Additional item",description:"Nos"}]}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.save_count*", async route => {
      let values = new URLSearchParams(route.request().postData() || "").get("values");
      if(!values) values=route.request().postDataJSON().values;
      submitted=(typeof values==="string" ? JSON.parse(values) : values).items;
      sheet={...sheet,modified:"expanded",count_status:"Counting",action_status:"Counting",can_approve:false,
        items:submitted.map(row=>row.item_code==="COUNT-OLD" ? {...sheet.items[0],...row} :
          {...row,item_name:"Additional item",stock_uom:"Nos",system_qty:7,variance_qty:0})};
      await route.fulfill({json:{message:sheet}});
    });
    await openProductPage(page,"stock-count","Stock Count Register","Stock Count");
    await page.getByText(sheet.name,{exact:true}).click();
    const reason=page.getByRole("button",{name:"Reason for difference: COUNT-OLD",exact:true});
    await reason.click();
    const option=page.getByRole("option",{name:"Unrecorded sale or stock issue",exact:true});
    await expect(option).toBeVisible();
    const fullLabel = element => {
      const style = getComputedStyle(element);
      return style.whiteSpace === "normal" && element.scrollWidth <= element.clientWidth + 1;
    };
    expect(await option.locator(".edge-dropdown__option-label").evaluate(fullLabel)).toBe(true);
    await option.click();
    await expect(reason).toHaveText(/Unrecorded sale or stock issue/);
    expect(await reason.locator(".edge-dropdown__value").evaluate(fullLabel)).toBe(true);

    const addItem=page.getByRole("combobox",{name:"Add item",exact:true});
    await expect(addItem).toBeEnabled();
    await expect(page.getByRole("button",{name:"Remove COUNT-OLD",exact:true})).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Load Warehouse Items",exact:true})).toHaveCount(0);
    await addItem.fill("Additional item");
    await page.getByRole("option",{name:/Additional item/}).click();
    const quantity=code=>page.getByRole("spinbutton",{name:"Physical quantity: "+code,exact:true});
    await expect(quantity("COUNT-NEW")).toBeDisabled();
    await expect(page.getByRole("button",{name:"Approve Count",exact:true})).toBeDisabled();
    await page.getByRole("button",{name:"Save Draft",exact:true}).click();
    await expect.poll(()=>submitted?.length).toBe(2);
    expect(submitted[0]).toMatchObject({item_code:"COUNT-OLD",counted:1,reason:"Unrecorded sale or stock issue"});
    expect(Number(submitted[0].physical_qty)).toBe(4);
    expect(submitted[1]).toMatchObject({item_code:"COUNT-NEW",counted:0,physical_qty:0});
    await expect(quantity("COUNT-NEW")).toBeEnabled();
    await expect(quantity("COUNT-NEW")).toHaveValue("");
    await expect(quantity("COUNT-OLD")).toHaveValue("4");
    await expect(page.getByText("2 selected · 1 counted · 1 pending · 1 with differences",{exact:true})).toBeVisible();
    await page.getByRole("button",{name:"Back to Register",exact:true}).click();
    sheet={...sheet,is_recount:true};
    await page.getByText(sheet.name,{exact:true}).click();
    await expect(addItem).toHaveCount(0);
    await page.getByRole("button",{name:"Back to Register",exact:true}).click();
    sheet={...sheet,is_recount:false,can_edit:false,docstatus:1};
    await page.getByText(sheet.name,{exact:true}).click();
    await expect(addItem).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Save Draft",exact:true})).toHaveCount(0);
  } finally {
    await context.close().catch(()=>{});
  }
});

test("stock count spreadsheet preview and barcode scan update only the editable draft", async ({browser})=>{
  const {context,page}=await newPersona(browser,USERS.manager);
  let sheet={name:"SC-CAPTURE-QA",count_basis:"Item",docstatus:0,count_status:"Counting",action_status:"Counting",
    company:"Example Company",branch:"Example Branch",warehouse:"Example Warehouse",as_at_date:"2026-12-26",
    modified:"saved",can_edit:true,can_approve:false,items_counted:0,variance_items:0,items:[
      {item_code:"CAP-1",item_name:"Widget",stock_uom:"Nos",counted:0,physical_qty:0,system_qty:5},
      {item_code:"CAP-2",item_name:"Gadget",stock_uom:"Nos",counted:0,physical_qty:0,system_qty:2},
    ]};
  let saves=0;
  try {
    await page.route("**/api/method/retailedge.stock_count_workspace.get_register*",route=>
      route.fulfill({json:{message:{rows:[sheet],page:1}}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.get_count*",route=>
      route.fulfill({json:{message:sheet}}));
    await page.route("**/api/method/retailedge.stock_count_capture.resolve_barcode*",route=>
      route.fulfill({json:{message:{item_code:"CAP-2",stock_uom:"Nos",scan_uom:"Box",increment:12}}}));
    await page.route("**/api/method/retailedge.stock_count_workspace.save_count*",route=>{
      saves++;
      const raw=new URLSearchParams(route.request().postData()||"").get("values")||route.request().postDataJSON().values;
      const values=typeof raw==="string"?JSON.parse(raw):raw;
      sheet={...sheet,items:sheet.items.map((row,i)=>({...row,...values.items[i]})),items_counted:2};
      return route.fulfill({json:{message:sheet}});
    });
    await openProductPage(page,"stock-count","Stock Count Register","Stock Count");
    await page.getByText(sheet.name,{exact:true}).click();
    const first=page.getByRole("spinbutton",{name:"Physical quantity: CAP-1",exact:true});
    const second=page.getByRole("spinbutton",{name:"Physical quantity: CAP-2",exact:true});
    await expect(first).toHaveValue("");
    await page.evaluate(()=>{window.frappe.ui.FileUploader=function(options){window.__stockImport=options;};});
    await page.getByRole("button",{name:"Import Excel / CSV",exact:true}).click();
    await page.waitForFunction(()=>!!window.__stockImport);
    await page.evaluate(()=>{
      window.__stockImport.on_success(null,{message:{name:"SC-CAPTURE-QA",modified:"saved",rows:[
        {item_code:"CAP-1",item_name:"Widget",stock_uom:"Nos",physical_qty:0,previous_qty:null,reason:"No stock"},
      ]}});
    });
    await expect(page.getByRole("heading",{name:"Review imported quantities",exact:true})).toBeVisible();
    await expect(first).toHaveValue("");
    await page.getByRole("button",{name:"Apply Quantities",exact:true}).click();
    await expect(first).toHaveValue("0");
    await expect(page.getByRole("textbox",{name:"Custom reason: CAP-1",exact:true})).toHaveValue("No stock");
    await expect(second).toHaveValue("");
    await page.getByRole("button",{name:"Barcode action"}).click();
    await page.getByRole("option",{name:"Add scanned unit to count",exact:true}).click();
    const barcode=page.getByLabel("Item barcode",{exact:true});
    await barcode.fill("0123456789");
    await barcode.press("Enter");
    await expect(second).toHaveValue("12");
    await barcode.fill("0123456789");
    await barcode.press("Enter");
    await expect(second).toHaveValue("24");
    expect(saves).toBe(0);
    await page.getByRole("button",{name:"Save Draft",exact:true}).click();
    await expect.poll(()=>saves).toBe(1);
    expect(sheet.items[0].reason).toBe("No stock");
    await expect(page.getByRole("textbox",{name:"Custom reason: CAP-1",exact:true})).toHaveValue("No stock");
    await expect(first).toHaveValue("0");
    await expect(second).toHaveValue("24");
  }finally{await context.close().catch(()=>{});}
});


// The real integration test persists and audits the setting and submits the
// linked native reconciliation. This browser test verifies the UI contract
// without changing the browser fixture site's stock-posting configuration.
test("system manager can change stock count posting in Inventory Controls", async ({browser}) => {
  const { context, page } = await newPersona(browser, USERS.native);
  const fieldname = "enable_stock_count_reconciliation_posting";
  const api = "**/api/method/retailedge.retailedge.page.retail_settings.retail_settings.";
  let model, savedPayload, locked = false;
  const getField = groups => groups.flatMap(group => group.sections).flatMap(section => section.fields)
    .find(field => field.fieldname === fieldname);
  try {
    await page.route(api + "get_settings_context*", async route => {
      const response = await route.fetch();
      const json = await response.json();
      if (!model) {
        expect(json.message.can_write).toBe(true);
        const target = getField(json.message.groups);
        expect(target).toBeTruthy();
        model = json.message;
        Object.assign(target, {value:0,read_only:false});
      }
      if (locked) Object.assign(getField(model.groups), {value:1,read_only:true,description:"Posting is locked by the site administrator."});
      await route.fulfill({response,json:{message:model}});
    });
    await page.route(api + "save_settings*", async route => {
      const raw = new URLSearchParams(route.request().postData() || "");
      let values = raw.get("values"), modified = raw.get("modified");
      if (!values) ({values,modified} = route.request().postDataJSON());
      savedPayload = {values:typeof values === "string" ? JSON.parse(values) : values,modified};
      getField(model.groups).value = 1;
      model.modified = "saved-revision";
      await route.fulfill({json:{message:{...model,saved:true}}});
    });
    await openProductPage(page,"retail-settings","Settings");
    await page.getByRole("button",{name:/Inventory Controls/}).click();
    const checkbox = page.getByRole("checkbox",{name:"Enable Stock Count Reconciliation Posting",exact:true});
    await expect(checkbox).not.toBeChecked();
    const initialRevision = model.modified;
    await checkbox.check();
    await page.getByRole("button",{name:"Save Changes",exact:true}).click();
    await expect.poll(()=>savedPayload?.values?.[fieldname]).toBe(1);
    expect(savedPayload.modified).toBe(initialRevision);
    await expect(checkbox).toBeChecked();
    await expect(page.getByRole("button",{name:"Save Changes",exact:true})).toBeDisabled();
    locked = true;
    await page.getByRole("button",{name:"Refresh",exact:true}).click();
    await expect(checkbox).toBeDisabled();
    await expect(checkbox).toBeChecked();
    await expect(page.getByText("Posting is locked by the site administrator.",{exact:true})).toBeVisible();
  } finally {
    await context.close().catch(()=>{});
  }
});

test("Planning workspace separates applied assumptions and supports a 500-item coverage view", async ({ browser }) => {
  const { context, page } = await newPersona(browser, USERS.manager);
  const inventory = Array.from({ length: 6000 }, (_, i) => ({
    item_code: "PLAN-" + String(Math.floor(i / 12)).padStart(3, "0"),
    item_name: "Planning Product " + Math.floor(i / 12),
    stock_uom: "Nos",
    period_start: "2027-" + String(i % 12 + 1).padStart(2, "0") + "-01",
    forecast_demand_qty: 2,
    planned_demand_qty: 2,
    cumulative_planned_demand_qty: (i % 12 + 1) * 2,
    current_projected_qty: 10,
    coverage_shortfall_qty: Math.max(0, (i % 12 + 1) * 2 - 10),
    coverage_risk: i % 12 > 4,
  }));
  let applied;
  try {
    // Exercise the real mounted shared components using a representative
    // response, without creating thousands of stock or accounting documents.
    await page.route("**/api/method/retailedge.planning_intelligence.get_planning_intelligence*", async (route) => {
      let filters = new URLSearchParams(route.request().postData() || "").get("filters");
      if (!filters) filters = route.request().postDataJSON().filters;
      applied = typeof filters === "string" ? JSON.parse(filters) : filters;
      await route.fulfill({ json: { message: {
        scope: { company: applied.company, branch: applied.branch || "", as_of_date: applied.as_of_date,
          history_months: Number(applied.history_months), forecast_months: Number(applied.forecast_months) },
        assumptions: {
          sales_adjustment_percent: Number(applied.sales_adjustment_percent),
          expense_adjustment_percent: Number(applied.expense_adjustment_percent),
          cash_adjustment_percent: Number(applied.cash_adjustment_percent),
          inventory_safety_percent: Number(applied.inventory_safety_percent),
        },
        company_currency: "NGN",
        rows: [
          { period_start: "2026-12-01", domain: "Cash Movement", row_type: "Actual", actual: -1370000 },
          { period_start: "2027-01-01", domain: "Sales", row_type: "Forecast / Plan", forecast: 100, plan: 150, variance: 50 },
        ],
        summary: [{ key: "expense_plan", label: "Expense Plan", datatype: "Currency", value: null, available: false }],
        domains: {
          inventory: { available: true, rows: inventory, metadata: { lookback_days: 180 } },
          budget: { available: false, reason: "No submitted budget matches the selected period." },
        },
      } } });
    });
    await openProductPage(page, "forecasting-planning", "Forecasting & Planning");
    const planning = page.locator(".planning-page");
    await expect(planning.getByText("1–50 of 6000 item-month records", { exact: true })).toBeVisible();
    const monthly = planning.getByRole("region", { name: "Monthly planning table" });
    await expect(monthly.getByText("Historical actuals", { exact: true })).toBeVisible();
    await expect(monthly.getByText("Forecast and plan", { exact: true })).toBeVisible();
    await expect(monthly.getByText("Jan 2027", { exact: true })).toBeVisible();
    await expect(monthly.locator("td.num").first()).toHaveCSS("white-space", "nowrap");
    await expect(monthly.locator("thead th").first()).toHaveCSS("position", "sticky");
    await expect(planning.locator(".metric-card").filter({hasText: "Expense Plan"})).toContainText("Unavailable");
    await expect(planning.getByText("Budget comparison unavailable", { exact: true })).toBeVisible();
    const area = planning.locator(".monthly-filter .edge-dropdown__trigger");
    await area.click();
    await page.getByRole("option", {name: "Sales", exact: true}).click();
    await expect(monthly.getByText("Cash Movement", {exact: true})).toHaveCount(0);
    await expect(monthly.getByText("Sales", {exact: true})).toBeVisible();
    await expect(planning.getByText("Downloads include all areas in the applied plan.", {exact: true})).toBeVisible();
    await area.click();
    await page.getByRole("option", {name: "All areas", exact: true}).click();
    await expect(monthly.getByText("Cash Movement", {exact: true})).toBeVisible();
    await expect(planning.locator("#edge-doc-as_of_date")).toHaveAttribute("type", "date");
    await planning.locator("#edge-doc-sales_adjustment_percent").fill("25");
    await expect(planning.getByText(/Changes have not been applied/)).toBeVisible();
    expect(Number(applied.sales_adjustment_percent)).toBe(0);
    await planning.getByRole("button", { name: "Apply Plan", exact: true }).click();
    await expect.poll(() => Number(applied.sales_adjustment_percent)).toBe(25);
    await expect(planning.getByText(/Changes have not been applied/)).toHaveCount(0);
    // The wide ten-column table must not expand the whole page beyond the clipped shell.
    await expect.poll(() => planning.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    const next = planning.getByRole("button", { name: "Next", exact: true });
    await next.scrollIntoViewIfNeeded();
    await expect(next).toBeInViewport();
    await next.click();
    await expect(planning.getByText("51–100 of 6000 item-month records", { exact: true })).toBeVisible();
    await planning.getByRole("combobox", { name: "Find item", exact: true }).fill("Planning Product 499");
    await page.getByRole("option", { name: /Planning Product 499/ }).first().click();
    await expect(planning.getByText("1–12 of 12 item-month records", { exact: true })).toBeVisible();
    await expect(planning.getByText("PLAN-499", { exact: true }).first()).toBeVisible();
    await expect(planning.getByText("Nos", { exact: true }).first()).toBeVisible();

    // The shared table switches to a card-like layout on narrow screens;
    // the outer page and paging controls must remain within the viewport.
    await page.setViewportSize({ width: 390, height: 844 });
    await expect.poll(() => planning.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    const previous = planning.getByRole("button", { name: "Previous", exact: true });
    await previous.scrollIntoViewIfNeeded();
    await expect(previous).toBeInViewport();
    await expect(previous).toBeDisabled();
    await expect(next).toBeDisabled();
  } finally {
    await context.close().catch(() => {});
  }
});
