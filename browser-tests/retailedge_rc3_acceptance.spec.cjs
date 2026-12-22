const { test, expect } = require("@playwright/test");

const BASE_URL = process.env.RETAILEDGE_BASE_URL || "http://retail-browser.localhost:8000";
const PASSWORD = process.env.RETAILEDGE_BROWSER_PASSWORD;
const COMPANY = "RetailEdge Upgrade CI";
const LAGOS = "RetailEdge RC3 Lagos";
const IKEJA = "RetailEdge RC3 Ikeja";

if (!PASSWORD) {
	throw new Error("RETAILEDGE_BROWSER_PASSWORD is required for RC3 acceptance.");
}

const USERS = {
	manager: "browser-manager@example.com",
	branchManager: "browser-branch-manager@example.com",
	cashier: "browser-cashier@example.com",
	accounts: "browser-accounts@example.com",
	stock: "browser-stock@example.com",
	stockManager: "browser-stock-manager@example.com",
	purchasing: "browser-purchasing@example.com",
	sales: "browser-sales@example.com",
	oneBranch: "browser-one-branch@example.com",
	multiBranch: "browser-multi-branch@example.com",
	zeroBranch: "browser-zero-branch@example.com",
	nativeAdvanced: "browser-native@example.com",
};

async function login(context, user) {
	const response = await context.request.post(`${BASE_URL}/api/method/login`, {
		form: { usr: user, pwd: PASSWORD },
	});
	expect(response.ok(), `login failed for ${user}`).toBeTruthy();
}

async function newPersona(browser, user, options = {}) {
	const context = await browser.newContext({ baseURL: BASE_URL, ...options });
	await login(context, user);
	const page = await context.newPage();
	return { context, page };
}

async function openProductPage(page, route, title) {
	const runtimeErrors = [];
	const pageErrorHandler = (error) => runtimeErrors.push(`pageerror: ${error.message}`);
	const responseHandler = (response) => {
		const type = response.request().resourceType();
		if (["script", "stylesheet"].includes(type) && response.status() >= 400) {
			runtimeErrors.push(`${response.status()} ${type}: ${response.url()}`);
		}
	};
	page.on("pageerror", pageErrorHandler);
	page.on("response", responseHandler);
	try {
		await page.goto(`${BASE_URL}/app/${route}`, { waitUntil: "domcontentloaded", timeout: 30_000 });
		await page.getByRole("heading", { name: title, exact: true }).first().waitFor({ state: "visible", timeout: 25_000 });
		await page.waitForTimeout(300);
		await expect(page.locator(".modal:visible")).toHaveCount(0);
		expect(runtimeErrors, `runtime/asset errors on /app/${route}`).toEqual([]);
	} finally {
		page.off("pageerror", pageErrorHandler);
		page.off("response", responseHandler);
	}
}

async function setAppearance(page, user, appearance) {
	await page.evaluate(
		({ storageUser, storageAppearance }) => {
			localStorage.setItem(
				`edgeui:theme:v1:${storageUser}`,
				JSON.stringify({
					palette: "edge-blue",
					appearance: storageAppearance,
					autoLightStart: "06:00",
					autoDarkStart: "18:00",
				})
			);
		},
		{ storageUser: user, storageAppearance: appearance }
	);
}

async function assertResolvedAppearance(page, appearance) {
	await expect
		.poll(() => page.evaluate(() => document.documentElement.dataset.edgeAppearance || ""))
		.toBe(appearance);
}

async function apiGet(context, method, params = {}) {
	const query = new URLSearchParams(params).toString();
	const response = await context.request.get(
		`${BASE_URL}/api/method/${method}${query ? `?${query}` : ""}`
	);
	const text = await response.text();
	let payload = {};
	try {
		payload = JSON.parse(text);
	} catch (_error) {
		// Keep the raw payload for diagnostics below.
	}
	return { response, payload, text };
}

test("RC3 searchable Create is permission-derived, focused and Escape-safe", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await page.getByRole("button", { name: "+ Create", exact: true }).click();

		const search = page.getByRole("searchbox", { name: "Search permitted Create entries" });
		await expect(search).toBeVisible();
		await expect(search).toBeFocused();

		const items = page.locator(".create-picker-item");
		const permittedCount = await items.count();
		expect(permittedCount).toBeGreaterThan(0);
		await expect(page.locator(".guided-create-search-count")).toContainText("permitted");

		const firstPermittedText = (await items.first().innerText()).trim().toLowerCase();
		const queryToken = firstPermittedText.split(/\s+/).find((token) => token.length >= 4) || firstPermittedText.slice(0, 3);
		expect(queryToken.length).toBeGreaterThan(0);
		await search.fill(queryToken);
		const visibleItems = page.locator(".create-picker-item:visible");
		const visibleCount = await visibleItems.count();
		expect(visibleCount).toBeGreaterThan(0);
		for (let index = 0; index < visibleCount; index += 1) {
			expect((await visibleItems.nth(index).innerText()).toLowerCase()).toContain(queryToken);
		}

		await search.fill("definitely-no-such-create-entry");
		await expect(page.locator(".guided-create-search-empty")).toBeVisible();
		expect(await page.locator(".create-picker-item:visible").count()).toBe(0);

		await search.fill(queryToken);
		await search.press("Escape");
		await expect(search).toHaveValue("");
		await expect(search).toBeVisible();
		expect(await page.locator(".create-picker-item:not([hidden])").count()).toBe(permittedCount);
	} finally {
		await context.close();
	}
});

test("RC3 persistent Global Create is available outside Business Hub and reuses the guided picker", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "cash-movement", "Cash Movement");

		const host = page.locator("#edge-product-menu-host");
		const trigger = host.locator("#edge-product-menu-trigger");
		const globalCreate = host.locator("#edge-product-global-action");

		await expect(host).toBeVisible();
		await expect(trigger).toBeVisible();
		await expect(globalCreate).toHaveCount(1);
		await expect(globalCreate).toBeVisible();
		await expect(globalCreate).toHaveAttribute("aria-label", "Create");
		await expect(globalCreate).toHaveAttribute("title", "Create");

		const sharesTopbarHost = await page.evaluate(() => {
			const triggerNode = document.getElementById("edge-product-menu-trigger");
			const actionNode = document.getElementById("edge-product-global-action");
			return Boolean(
				triggerNode
				&& actionNode
				&& triggerNode.parentElement
				&& triggerNode.parentElement === actionNode.parentElement
			);
		});
		expect(sharesTopbarHost).toBeTruthy();

		const routeBeforeCreate = await page.evaluate(() => {
			const route = window.frappe?.get_route?.();
			return Array.isArray(route) ? route.filter(Boolean).join("/") : String(route || "");
		});
		expect(routeBeforeCreate).toBe("cash-movement");

		await globalCreate.click();
		await expect(page.locator("#retailedge-global-create-host")).toHaveCount(1);
		await expect
			.poll(() => page.evaluate(() => {
				const route = window.frappe?.get_route?.();
				return Array.isArray(route) ? route.filter(Boolean).join("/") : String(route || "");
			}))
			.toBe("cash-movement");

		const search = page.getByRole("searchbox", { name: "Search permitted Create entries" });
		await expect(search).toBeVisible();
		await expect(search).toBeFocused();
		expect(await page.locator(".create-picker-item").count()).toBeGreaterThan(0);
	} finally {
		await context.close();
	}
});

test("RC3 waffle opens the permission-aware EdgeSuite product menu", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const trigger = page.locator([
			'[aria-controls="edge-product-menu-dropdown"]',
			"#edge-product-menu-trigger",
			".edge-product-menu__trigger",
			".edge-topbar__launcher",
			".edge-topbar__waffle",
			"[data-edge-product-menu-trigger]",
		].join(", ")).first();
		await expect(trigger).toBeVisible();
		await trigger.click();
		await expect(page.locator("#edge-product-menu-dropdown:not([hidden])")).toBeVisible();
	} finally {
		await context.close();
	}
});

test("RC3 Ctrl+K belongs to the permission-aware EdgeSuite product menu", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await page.keyboard.press("Control+K");
		const search = page.locator("#edge-product-menu-dropdown:not([hidden]) .edge-product-menu__search");
		await expect(search).toBeVisible();
		await expect(search).toBeFocused();
	} finally {
		await context.close();
	}
});

test("RC3 Ctrl+S is consumed by the EdgeSuite save safety guard on non-form Pages", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const beforeUrl = page.url();
		await page.evaluate(() => {
			window.__retailedgeRc3CtrlSLeak = false;
			window.addEventListener(
				"keydown",
				(event) => {
					if (event.ctrlKey && String(event.key || "").toLowerCase() === "s") {
						window.__retailedgeRc3CtrlSLeak = true;
					}
				},
				true
			);
		});
		await page.keyboard.press("Control+S");
		await page.waitForTimeout(150);
		expect(await page.evaluate(() => window.__retailedgeRc3CtrlSLeak)).toBeFalsy();
		expect(page.url()).toBe(beforeUrl);
	} finally {
		await context.close();
	}
});

test("RC3 owner/manager reaches the product Home and Action Centre", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await openProductPage(page, "action-center", "Action Centre");
	} finally {
		await context.close();
	}
});

test("RC3 PR56 Business Hub renders the eight actionable business indices", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await expect(page.getByRole("heading", { name: "Business indices", exact: true })).toBeVisible();

		const cards = page.locator(".home-intelligence-card");
		await expect(cards).toHaveCount(8);
		for (const label of [
			"Sales",
			"Cash",
			"Stock",
			"Expenses",
			"Receivables",
			"Payables",
			"Branch Performance",
			"Banking",
		]) {
			await expect(cards.getByRole("heading", { name: label, exact: true })).toHaveCount(1);
		}
	} finally {
		await context.close();
	}
});

test("RC3 Business Hub visual order, bounded cards and Sales Mix state remain stable", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const cards = page.locator(".hub-chart-card");
		await expect(cards).toHaveCount(6);
		expect(await cards.evaluateAll((nodes) => nodes.map((node) => node.dataset.chartKey))).toEqual([
			"sales_trend",
			"sales_mix",
			"expense_mix",
			"exposure",
			"stock_health",
			"cash_flow",
		]);
		await expect(cards.first()).toHaveClass(/hub-chart-card--wide/);
		await expect(cards.last()).toHaveClass(/hub-chart-card--wide/);
		await expect(page.locator(".hub-chart-card--scrollable")).toHaveCount(5);
		await expect(cards.last()).toHaveClass(/hub-chart-card--scrollable/);

		const salesMix = page.locator('[data-chart-key="sales_mix"]');
		const switcher = salesMix.locator(".hub-chart-card__view-switcher").first();
		if (await switcher.count()) {
			await expect(switcher).toBeVisible();
			const switcherTrigger = switcher.locator("button, [role='button'], [role='combobox']").first();
			await expect(switcherTrigger).toBeVisible();
			await switcherTrigger.click();
			for (const label of ["Branch", "Category", "Brand"]) {
				await expect(page.getByRole("option", { name: label, exact: true })).toHaveCount(1);
			}
			await page.getByRole("option", { name: "Brand", exact: true }).click();
			await expect(salesMix.getByRole("heading", { name: "Sales by Brand", exact: true })).toBeVisible();
		} else {
			const unavailableState = salesMix.locator(".hub-chart-card__state");
			await expect(unavailableState).toContainText("Unavailable");
			await expect(unavailableState).toContainText(/permission|permitted/i);
		}
	} finally {
		await context.close();
	}
});

test("RC3 repeated Business Hub drill replaces cached destination filters", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");

		const openExpenseWithHandoff = async (fromDate, toDate) => {
			await page.evaluate(
				({ fromDateValue, toDateValue }) => {
					const target = "expense-register";
					const filters = {
						from_date: fromDateValue,
						to_date: toDateValue,
						view_mode: "consolidated",
						include_unposted_cashier_expenses: 0,
					};
					if (typeof window.retailedgeSetBusinessHubRouteHandoff !== "function") {
						throw new Error("Business Hub route handoff helper is unavailable.");
					}
					window.retailedgeSetBusinessHubRouteHandoff(`/app/${target}`, filters);
					frappe.set_route(target);
				},
				{ fromDateValue: fromDate, toDateValue: toDate }
			);
			await page.getByRole("heading", { name: "Expense Register", exact: true }).first().waitFor({
				state: "visible",
				timeout: 20_000,
			});
		};

		const expenseSmartDate = () =>
			page.locator(".edge-smart-date").filter({ hasText: "Date Range" }).first();

		await openExpenseWithHandoff("2026-09-01", "2026-09-05");
		await expect(expenseSmartDate()).toBeVisible();
		await expect(expenseSmartDate()).toContainText("01-09-2026");
		await expect(expenseSmartDate()).toContainText("05-09-2026");

		await page.goBack({ waitUntil: "domcontentloaded" }).catch(() => null);
		await page.getByRole("heading", { name: "Business Hub", exact: true }).first().waitFor({
			state: "visible",
			timeout: 20_000,
		});

		await openExpenseWithHandoff("2026-09-10", "2026-09-12");
		await expect(expenseSmartDate()).toContainText("10-09-2026");
		await expect(expenseSmartDate()).toContainText("12-09-2026");
		await expect(expenseSmartDate()).not.toContainText("01-09-2026");
		await expect(expenseSmartDate()).not.toContainText("05-09-2026");
	} finally {
		await context.close();
	}
});

test("RC3 PR56 Back and Forward navigation restore the EdgeSuite shell without refresh", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await expect(page.locator('.edge-app-shell[data-edge-product="RetailEdge"], .edge-app-shell[data-edge-product="retailedge"]').first()).toBeAttached();

		await page.evaluate(() => frappe.set_route("action-center"));
		await page.getByRole("heading", { name: "Action Centre", exact: true }).first().waitFor({
			state: "visible",
			timeout: 20_000,
		});

		await page.goBack({ waitUntil: "domcontentloaded" }).catch(() => null);
		await page.getByRole("heading", { name: "Business Hub", exact: true }).first().waitFor({
			state: "visible",
			timeout: 20_000,
		});
		await expect(page.locator(".edge-app-shell .edge-sidebar").first()).toBeAttached();
		await expect(page.locator(".home-intelligence-card")).toHaveCount(8);
		await expect
			.poll(() =>
				page.locator(".home-intelligence-grid").evaluate((node) => getComputedStyle(node).display)
			)
			.toBe("grid");
		const attentionItems = page.locator(".home-attention-item");
		if (await attentionItems.count()) {
			await expect
				.poll(() => attentionItems.first().evaluate((node) => getComputedStyle(node).display))
				.toBe("flex");
		} else {
			await expect(page.getByText("Nothing needs attention", { exact: true })).toBeVisible();
		}

		await page.goForward({ waitUntil: "domcontentloaded" }).catch(() => null);
		await page.getByRole("heading", { name: "Action Centre", exact: true }).first().waitFor({
			state: "visible",
			timeout: 20_000,
		});
		await expect(page.locator(".edge-app-shell .edge-sidebar").first()).toBeAttached();
	} finally {
		await context.close();
	}
});

test("RC3 PR56 multi-Branch persona receives the shared working-Branch switcher", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.multiBranch);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const switcher = page.locator('[aria-label="Working branch"]');
		await expect(switcher).toBeVisible();
		await expect(switcher).toContainText(LAGOS);
		const trigger = switcher.locator("button").first();
		await expect(trigger).toBeVisible();
		await expect(trigger).toBeEnabled();
	} finally {
		await context.close();
	}
});

test("RC3 restricted Branch Manager reaches Home, Action Centre and Banking workspace", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.branchManager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await openProductPage(page, "action-center", "Action Centre");
		await openProductPage(page, "banking-readiness", "Banking Setup & Readiness");
		await openProductPage(page, "bank-matching-reconciliation", "Bank Matching & Reconciliation");
	} finally {
		await context.close();
	}
});

test("RC3 cashier remains in Home and cannot open Banking Readiness", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.cashier);
	try {
		await page.goto(`${BASE_URL}/app/retailedge-business-hub`, { waitUntil: "domcontentloaded", timeout: 30_000 });
		await expect(page).toHaveURL(/cashier-my-work/, { timeout: 20_000 });
		await expect(page.getByRole("heading", { name: "My Work", exact: true })).toBeVisible({ timeout: 20_000 });
		await page.goto(`${BASE_URL}/app/banking-readiness`, { waitUntil: "domcontentloaded", timeout: 30_000 });
		await page.waitForTimeout(1_000);
		const bankingTitleVisible = await page
			.getByText("Banking Setup & Readiness", { exact: true })
			.first()
			.isVisible()
			.catch(() => false);
		expect(bankingTitleVisible).toBeFalsy();
	} finally {
		await context.close();
	}
});

test("RC3 Accounts persona reaches Home, Action Centre and both banking Pages", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.accounts);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await openProductPage(page, "action-center", "Action Centre");
		await openProductPage(page, "banking-readiness", "Banking Setup & Readiness");
		await openProductPage(page, "bank-matching-reconciliation", "Bank Matching & Reconciliation");
	} finally {
		await context.close();
	}
});

test("RC3 Stock User reaches Transfer Stock and cannot see manager-only adjustment create", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.stock);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const transferAction = page.locator(".home-quick-action").filter({ hasText: "Transfer Stock" }).first();
		await expect(transferAction).toBeVisible();
		await transferAction.click();
		await expect(page).toHaveURL(/\/(?:app|desk)\/(?:retailedge\/)?transfer-stock(?:$|[?#])/);
		await page.getByRole("heading", { name: "Transfer Stock", exact: true }).first().waitFor({ state: "visible", timeout: 25_000 });
		await expect(page.getByRole("button", { name: /Advanced: ERPNext/i })).toHaveCount(0);

		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await page.getByRole("button", { name: "+ Create", exact: true }).click();
		await expect(page.locator(".create-picker-item").filter({ hasText: "Quick Transfer" }).first()).toBeVisible();
		await expect(page.locator(".create-picker-item").filter({ hasText: "Quick Adjustment" })).toHaveCount(0);
		await page.keyboard.press("Escape");
		await openProductPage(page, "stock-position", "Stock Position");
	} finally {
		await context.close();
	}
});

test("RC3 Stock Manager reaches Stock Adjustment and Quick Adjustment", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.stockManager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await page.getByRole("button", { name: "+ Create", exact: true }).click();
		await expect(page.locator(".create-picker-item").filter({ hasText: "Quick Adjustment" }).first()).toBeVisible();
		await page.keyboard.press("Escape");
		await openProductPage(page, "stock-adjustment", "Stock Adjustment");
		await expect(page.getByRole("heading", { name: "Stock Adjustment", exact: true }).first()).toBeVisible();
	} finally {
		await context.close();
	}
});

test("RC3 Purchasing persona reaches Purchase Operations, Direct Purchase and purchasing workspaces", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.purchasing);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const purchaseAction = page.locator(".home-quick-action").filter({ hasText: "Direct Purchase" }).first();
		await expect(purchaseAction).toBeVisible();
		await purchaseAction.click();
		await expect(page).toHaveURL(/\/(?:app|desk)\/(?:retailedge\/)?record-purchase(?:$|[?#])/);
		await page.getByRole("heading", { name: "Purchase Entry", exact: true }).first().waitFor({ state: "visible", timeout: 25_000 });
		await expect(page.getByRole("button", { name: /Advanced: ERPNext/i })).toHaveCount(0);

		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await page.getByRole("button", { name: "+ Create", exact: true }).click();
		await expect(page.locator(".create-picker-item").filter({ hasText: "Direct Purchase" }).first()).toBeVisible();
		await page.keyboard.press("Escape");

		await openProductPage(page, "professional-purchasing", "Professional Purchasing");
		await openProductPage(page, "supplier-payables", "Supplier Payables");
	} finally {
		await context.close();
	}
});

test("RC3 Sales persona reaches Make Sale, Quick Sale and selling workspaces", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.sales);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const saleAction = page.locator(".home-quick-action").filter({ hasText: "Make Sale" }).first();
		await expect(saleAction).toBeVisible();
		await saleAction.click();
		await expect(page).toHaveURL(/\/(?:app|desk)\/(?:retailedge\/)?make-sale(?:$|[?#])/);
		await page.getByRole("heading", { name: "Make Sale", exact: true }).first().waitFor({ state: "visible", timeout: 25_000 });
		await expect(page.getByRole("button", { name: /Advanced: ERPNext/i })).toHaveCount(0);

		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await page.getByRole("button", { name: "+ Create", exact: true }).click();
		await expect(page.locator(".create-picker-item").filter({ hasText: "Quick Sale" }).first()).toBeVisible();
		await page.keyboard.press("Escape");

		await openProductPage(page, "professional-selling", "Professional Selling");
		await openProductPage(page, "customer-receivables", "Customer Receivables");
	} finally {
		await context.close();
	}
});

test("RC3 one-Branch authority resolves exactly one permitted Branch", async ({ browser }) => {
	const { context } = await newPersona(browser, USERS.oneBranch);
	try {
		const allowed = await apiGet(context, "retailedge.operating_context.get_allowed_operating_contexts", {
			company: COMPANY,
		});
		expect(allowed.response.ok(), allowed.text).toBeTruthy();
		expect(allowed.payload.message.branches).toEqual([LAGOS]);
		const current = await apiGet(context, "retailedge.operating_context.get_operating_context", {
			company: COMPANY,
		});
		expect(current.response.ok(), current.text).toBeTruthy();
		expect(current.payload.message.branch).toBe(LAGOS);

		const transfer = await apiGet(context, "retailedge.guided_stock_transfer.get_simple_stock_transfer_context", {
			company: COMPANY,
		});
		expect(transfer.response.ok(), transfer.text).toBeTruthy();
		expect(transfer.payload.message.defaults.source_branch).toBe(LAGOS);
		expect(transfer.payload.message.defaults.target_branch).toBe(LAGOS);
	} finally {
		await context.close();
	}
});

test("RC3 multi-Branch authority requires explicit Branch choice for Stock Transfer", async ({ browser }) => {
	const { context } = await newPersona(browser, USERS.multiBranch);
	try {
		const allowed = await apiGet(context, "retailedge.operating_context.get_allowed_operating_contexts", {
			company: COMPANY,
		});
		expect(allowed.response.ok(), allowed.text).toBeTruthy();
		expect(new Set(allowed.payload.message.branches)).toEqual(new Set([IKEJA, LAGOS]));

		const transfer = await apiGet(context, "retailedge.guided_stock_transfer.get_simple_stock_transfer_context", {
			company: COMPANY,
		});
		expect(transfer.response.ok(), transfer.text).toBeTruthy();
		expect(transfer.payload.message.defaults.source_branch).toBe("");
		expect(transfer.payload.message.defaults.target_branch).toBe("");
	} finally {
		await context.close();
	}
});

test("RC3 restricted-zero history fails closed on a guided Stock Transfer", async ({ browser }) => {
	const { context } = await newPersona(browser, USERS.zeroBranch);
	try {
		const current = await apiGet(context, "retailedge.operating_context.get_operating_context", {
			company: COMPANY,
		});
		expect(current.response.ok(), current.text).toBeTruthy();
		expect(current.payload.message.branch).toBe("");
		expect(String(current.payload.message.source || "")).toMatch(/branch[_ ]assignment/i);

		const transfer = await apiGet(context, "retailedge.guided_stock_transfer.get_simple_stock_transfer_context", {
			company: COMPANY,
		});
		expect(transfer.response.ok()).toBeFalsy();
		expect(transfer.text).toMatch(/not active|PermissionError|not permitted/i);
	} finally {
		await context.close();
	}
});

test("RC3 advanced native persona retains authorised Setup fallback", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.nativeAdvanced);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await openProductPage(page, "retailedge-setup", "Setup");
	} finally {
		await context.close();
	}
});

test("RC3 representative core Pages render in supported light and dark appearance", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");

		await setAppearance(page, USERS.manager, "dark");
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await assertResolvedAppearance(page, "dark");
		await openProductPage(page, "action-center", "Action Centre");
		await assertResolvedAppearance(page, "dark");

		await setAppearance(page, USERS.manager, "light");
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		await assertResolvedAppearance(page, "light");
	} finally {
		await context.close();
	}
});

test("RC3 representative Home remains usable at narrow width", async ({ browser }) => {
	const { context, page } = await newPersona(browser, USERS.manager, {
		viewport: { width: 390, height: 844 },
	});
	try {
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const overflow = await page.evaluate(
			() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)
		);
		expect(overflow).toBeLessThanOrEqual(4);
	} finally {
		await context.close();
	}
});

test("RC3 payment analysis and invoice register reconcile actual split tender by mode", async ({ browser }) => {
	if (
		process.env.RETAILEDGE_CASHIER_POSTING_QA !== "ephemeral-ci-only"
		|| new URL(BASE_URL).hostname !== "retail-browser.localhost"
	) {
		test.skip(true, "Split tender fixture is restricted to the disposable CI site.");
	}
	const mode = "RetailEdge Browser Split Tender";
	const { context, page } = await newPersona(browser, USERS.manager);
	try {
		const metadata = await apiGet(context, "retailedge.payment_settlement_analysis.get_payment_settlement_context");
		expect(metadata.response.ok(), metadata.text).toBeTruthy();
		const defaults = metadata.payload.message.default_filters;
		const filters = {
			company: COMPANY, branch: LAGOS, from_date: defaults.from_date, to_date: defaults.to_date,
			mode_of_payment: mode, group_by: "Payment Document",
		};
		const report = await apiGet(context, "retailedge.payment_settlement_analysis.get_payment_settlement_analysis", {
			filters: JSON.stringify(filters),
		});
		expect(report.response.ok(), report.text).toBeTruthy();
		const rows = report.payload.message.rows;
		expect(rows).toHaveLength(1);
		expect(rows[0].group_key).toMatch(/^Sales Invoice:/);
		expect(Number(rows[0].invoice_tender_net)).toBeCloseTo(750, 2);
		expect(Number(rows[0].money_in)).toBeCloseTo(750, 2);
		expect(Number(rows[0].payment_entry_count)).toBe(0);
		const invoice = rows[0].group_key.slice("Sales Invoice:".length);

		const register = await apiGet(context, "retailedge.sales_reporting.get_sales_invoice_register", {
			filters: JSON.stringify(filters),
		});
		expect(register.response.ok(), register.text).toBeTruthy();
		expect(register.payload.message.rows).toHaveLength(1);
		const row = register.payload.message.rows[0];
		expect(row.invoice).toBe(invoice);
		expect(Number(row.grand_total)).toBeCloseTo(2500, 2);
		expect(Number(row.matching_payment_amount)).toBeCloseTo(750, 2);
		expect(row.payment_methods).toContain(mode);
		expect(row.payment_methods).toContain("RetailEdge Browser Cash Receipt");

		for (const [key, expected] of [
			["payment-settlement-analysis", rows],
			["sales-invoice-register", register.payload.message.rows],
		]) {
			const exported = await apiGet(context, "retailedge.reporting_actions.get_report_export_data", {
				report_key: key, filters: JSON.stringify(filters),
			});
			expect(exported.response.ok(), exported.text).toBeTruthy();
			expect(exported.payload.message.rows).toEqual(expected);
		}

		// The API checks use an explicit company, branch, period and tender. Do
		// not assume the manager's default working branch matches that scope.
		await openProductPage(page, "retailedge-business-hub", "Business Hub");
		const openTenderReport = async (target, title, reportFilters) => {
			await page.evaluate(({ target, reportFilters }) => {
				if (typeof window.retailedgeSetBusinessHubRouteHandoff !== "function") {
					throw new Error("Business Hub route handoff helper is unavailable.");
				}
				window.retailedgeSetBusinessHubRouteHandoff(`/app/${target}`, reportFilters);
				frappe.set_route(target);
			}, { target, reportFilters });
			await expect(page.getByRole("heading", { name: title, exact: true }).first())
				.toBeVisible({ timeout: 25_000 });
		};
		await openTenderReport("payment-settlement-analysis", "Payment & Settlement Analysis", {
			...filters, group_by: "Mode of Payment",
		});
		const modeRow = page.getByRole("row").filter({ hasText: mode });
		await expect(modeRow).toHaveCount(1, { timeout: 25_000 });
		await expect(modeRow).toContainText("750");
		await page.screenshot({ path: test.info().outputPath("payment-settlement-real-tender.png") });

		await openTenderReport("sales-invoice-register", "Sales Invoice Register", filters);
		const invoiceRow = page.getByRole("row").filter({ hasText: invoice });
		await expect(invoiceRow).toHaveCount(1, { timeout: 25_000 });
		await expect(invoiceRow).toContainText(mode);
		await expect(invoiceRow).toContainText("750");
		await page.screenshot({ path: test.info().outputPath("invoice-register-real-tender.png") });

		const denied = await newPersona(browser, USERS.cashier);
		try {
			const direct = await apiGet(denied.context, "retailedge.payment_settlement_analysis.get_payment_settlement_analysis", {
				filters: JSON.stringify(filters),
			});
			expect(direct.response.ok()).toBeFalsy();
		} finally {
			await denied.context.close();
		}
	} finally {
		await context.close();
	}
});
