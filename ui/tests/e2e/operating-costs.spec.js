import { test, expect } from "@playwright/test";
import { loginOnly, mockAllAPIs } from "./helpers.js";

const row = (id, over) => ({
  id, service: "Svc", project: "Proj", category: "api", amount: 10, display_amount: 10,
  cycle: "monthly", start_date: "2026-01-01", end_date: null, renewal_date: null,
  source: "manual", notes: null, monthly_amount: 10, status: "active", ...over,
});

function summary(rows, over = {}) {
  const total = rows.filter(r => r.status === "active").reduce((s, r) => s + r.monthly_amount, 0);
  return {
    rows, total_monthly: total, unknown_count: rows.filter(r => r.status === "unknown").length,
    upcoming: [],
    anthropic: { configured: true, this_month: 4.5, last_month: 3.25, projected: 5, spike: false, stale: false, fetched_at: "2026-11-27T05:30:00+00:00" },
    plaid: { items: 2, per_item_price: null },
    ...over,
  };
}

// A stateful mock of the API: POST and PATCH change the rows the next GET returns.
async function mockCosts(page, rows, over) {
  const requests = [];
  await page.route("**/api/operating-costs", async r => {
    const req = r.request();
    if (req.method() === "POST") {
      const body = req.postDataJSON();
      requests.push({ method: "POST", body });
      rows.push(row(99, { ...body, display_amount: body.amount, monthly_amount: body.amount,
        status: body.amount == null ? "unknown" : "active" }));
      return r.fulfill({ json: { ok: true, id: 99 } });
    }
    return r.fulfill({ json: summary(rows, over) });
  });
  await page.route("**/api/operating-costs/*", async r => {
    const req = r.request();
    const id = Number(req.url().split("/").pop());
    const idx = rows.findIndex(x => x.id === id);
    if (req.method() === "PATCH") {
      const body = req.postDataJSON();
      requests.push({ method: "PATCH", id, body });
      rows[idx] = { ...rows[idx], ...body, display_amount: body.amount, monthly_amount: body.amount,
        status: body.amount == null ? "unknown" : "active" };
    } else {
      requests.push({ method: "DELETE", id });
      rows.splice(idx, 1);
    }
    return r.fulfill({ json: { ok: true, id } });
  });
  return requests;
}

test.describe("Operating costs panel", () => {
  test("shows the total, the unknown count, upcoming items and the breakdown", async ({ page }) => {
    await mockAllAPIs(page);
    const rows = [
      row(1, { service: "Lightsail", project: "crypto-alpha", category: "hosting", amount: 12, display_amount: 12, monthly_amount: 12 }),
      row(2, { service: "Claude plan", project: "All projects", category: "subscription", amount: null, display_amount: null, monthly_amount: null, status: "unknown" }),
      row(3, { service: "Helius", project: "crypto-alpha", amount: 49, display_amount: 49, monthly_amount: 49, end_date: "2026-12-07" }),
    ];
    await mockCosts(page, rows, { upcoming: [{ id: 3, service: "Helius", project: "crypto-alpha", date: "2026-12-07", kind: "ends" }] });
    await loginOnly(page);

    const panel = page.locator("#operating-costs");
    await expect(panel.getByTestId("oc-total")).toHaveText("$61.00");
    await expect(panel.getByText("1 item needs your amount")).toBeVisible();
    await expect(panel.getByText("Upcoming in the next 30 days")).toBeVisible();
    await expect(panel.getByText("ends 2026-12-07")).toBeVisible();
    await expect(panel.getByRole("row", { name: /Claude plan/ }).getByText("Needs amount")).toBeVisible();
    await expect(panel.getByRole("row", { name: /Lightsail/ })).toContainText("Entered by hand");
  });

  test("warns when the Anthropic admin key is missing", async ({ page }) => {
    await mockAllAPIs(page);
    await mockCosts(page, [row(1, {})], { anthropic: { configured: false, this_month: null, last_month: null, projected: null, spike: false, stale: false, fetched_at: null } });
    await loginOnly(page);
    await expect(page.locator("#operating-costs").getByRole("status")).toContainText("ANTHROPIC_ADMIN_API_KEY");
  });

  test("adds a cost through the modal", async ({ page }) => {
    await mockAllAPIs(page);
    const requests = await mockCosts(page, []);
    await loginOnly(page);

    const panel = page.locator("#operating-costs");
    await panel.getByRole("button", { name: "+ Add cost" }).click();
    const dialog = page.getByRole("dialog", { name: "Add cost" });
    await dialog.getByLabel("Service").fill("Domain X");
    await dialog.getByLabel("Project").fill("Side project");
    await dialog.getByLabel("Category").selectOption("domain");
    await dialog.getByLabel("Billing cycle").selectOption("yearly");
    await dialog.getByLabel(/^Amount/).fill("24");
    await dialog.getByRole("button", { name: "Save" }).click();

    await expect(dialog).toHaveCount(0);
    await expect(panel.getByRole("row", { name: /Domain X/ })).toBeVisible();
    expect(requests[0].body).toMatchObject({ service: "Domain X", project: "Side project", category: "domain", cycle: "yearly", amount: 24 });
  });

  test("edits a cost and fills in a missing amount", async ({ page }) => {
    await mockAllAPIs(page);
    const rows = [row(2, { service: "Claude plan", project: "All projects", category: "subscription", amount: null, display_amount: null, monthly_amount: null, status: "unknown" })];
    const requests = await mockCosts(page, rows);
    await loginOnly(page);

    const panel = page.locator("#operating-costs");
    await panel.getByRole("button", { name: "Edit Claude plan" }).click();
    const dialog = page.getByRole("dialog", { name: "Edit cost" });
    await dialog.getByLabel(/^Amount/).fill("20");
    await dialog.getByRole("button", { name: "Save" }).click();

    await expect(panel.getByTestId("oc-total")).toHaveText("$20.00");
    await expect(panel.getByText("Needs amount")).toHaveCount(0);
    expect(requests[0]).toMatchObject({ method: "PATCH", id: 2, body: { amount: 20 } });
  });

  test("delete asks for confirmation first", async ({ page }) => {
    await mockAllAPIs(page);
    const requests = await mockCosts(page, [row(1, { service: "Old thing" })]);
    await loginOnly(page);

    const panel = page.locator("#operating-costs");
    await panel.getByRole("button", { name: "Delete Old thing" }).click();
    expect(requests).toHaveLength(0);
    await panel.getByRole("button", { name: "Confirm delete Old thing" }).click();
    await expect(panel.getByRole("row", { name: /Old thing/ })).toHaveCount(0);
    expect(requests[0]).toMatchObject({ method: "DELETE", id: 1 });
  });

  test("shows nothing when the server answers 403 (not the owner)", async ({ page }) => {
    await mockAllAPIs(page);
    await page.route("**/api/operating-costs", r =>
      r.fulfill({ status: 403, json: { detail: "Admin access required" } }));
    await loginOnly(page);
    await expect(page.locator("#operating-costs")).toHaveCount(0);
    await expect(page.getByText("Monthly operating costs")).toHaveCount(0);
    await expect(page.getByText("Admin access required")).toHaveCount(0);
  });

  test("warns when the Anthropic feed has gone stale and shows when it was last pulled", async ({ page }) => {
    await mockAllAPIs(page);
    const anthropic = { configured: true, this_month: null, last_month: 9, projected: null, spike: false, stale: true, fetched_at: "2026-11-20T05:30:00+00:00" };
    await mockCosts(page, [row(1, { service: "Anthropic API", source: "auto_anthropic", cycle: "usage" })], { anthropic });
    await loginOnly(page);
    const panel = page.locator("#operating-costs");
    await expect(panel.getByRole("status")).toContainText("last pulled 2026-11-20");
    await expect(panel.getByRole("row", { name: /Anthropic API/ })).toContainText("Last pulled 2026-11-20");
  });

  test("flags a projected spike with text, not only color", async ({ page }) => {
    await mockAllAPIs(page);
    const anthropic = { configured: true, this_month: 15, last_month: 20, projected: 30, spike: true, stale: false, fetched_at: "2026-11-27T05:30:00+00:00" };
    await mockCosts(page, [row(1, { service: "Anthropic API", source: "auto_anthropic", cycle: "usage" })], { anthropic });
    await loginOnly(page);
    const line = page.locator("#operating-costs").getByRole("row", { name: /Anthropic API/ });
    await expect(line).toContainText("Spike: on pace for 50% more than last month");
    await expect(line).toContainText("Last month $20.00");
  });

  test("usage rows show last month vs this month, or no history yet", async ({ page }) => {
    await mockAllAPIs(page);
    await mockCosts(page, [
      row(1, { service: "With history", cycle: "usage", usage_this_month: 3, usage_last_month: 2 }),
      row(2, { service: "Fresh usage", cycle: "usage", usage_this_month: null, usage_last_month: null }),
    ]);
    await loginOnly(page);
    const panel = page.locator("#operating-costs");
    await expect(panel.getByRole("row", { name: /With history/ })).toContainText("Last month $2.00 · this month $3.00");
    await expect(panel.getByRole("row", { name: /Fresh usage/ })).toContainText("No history yet");
  });

  test("a usage amount not updated this month is marked as last month's figure", async ({ page }) => {
    await mockAllAPIs(page);
    await mockCosts(page, [
      row(1, { service: "Old figure", cycle: "usage", usage_this_month: null, usage_last_month: 2, figure_month: "2026-10" }),
    ]);
    await loginOnly(page);
    const line = page.locator("#operating-costs").getByRole("row", { name: /Old figure/ });
    await expect(line).toContainText("Last month's figure: enter this month's amount");
    await expect(page.getByTestId("oc-total")).toHaveText("$10.00");
  });

  test("upcoming lists a start date and a yearly renewal rolls forward", async ({ page }) => {
    await mockAllAPIs(page);
    await mockCosts(page, [row(1, { service: "Domain", cycle: "yearly", renewal_date: "2025-12-05", next_renewal: "2026-12-05" })], {
      upcoming: [{ id: 2, service: "New plan", project: "Proj", date: "2026-12-10", kind: "starts" }],
    });
    await loginOnly(page);
    const panel = page.locator("#operating-costs");
    await expect(panel.getByText("starts 2026-12-10")).toBeVisible();
    await expect(panel.getByRole("row", { name: /Domain/ })).toContainText("Renews 2026-12-05");
  });

  test("clearing Starts leaves it out of the edit request", async ({ page }) => {
    await mockAllAPIs(page);
    const requests = await mockCosts(page, [row(1, { service: "Edit me" })]);
    await loginOnly(page);
    const panel = page.locator("#operating-costs");
    await panel.getByRole("button", { name: "Edit Edit me" }).click();
    const dialog = page.getByRole("dialog", { name: "Edit cost" });
    await dialog.getByLabel("Starts").fill("");
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog).toHaveCount(0);
    expect(requests[0].method).toBe("PATCH");
    expect(requests[0].body).not.toHaveProperty("start_date");
  });

  test("a 422 shows readable messages, not [object Object]", async ({ page }) => {
    await mockAllAPIs(page);
    await mockCosts(page, []);
    await page.route("**/api/operating-costs", async r => {
      if (r.request().method() === "POST") {
        return r.fulfill({ status: 422, json: { detail: [{ msg: "Input should be 'monthly'", loc: ["body", "cycle"] }] } });
      }
      return r.fallback();
    });
    await loginOnly(page);
    await page.locator("#operating-costs").getByRole("button", { name: "+ Add cost" }).click();
    const dialog = page.getByRole("dialog", { name: "Add cost" });
    await dialog.getByLabel("Service").fill("X");
    await dialog.getByLabel("Project").fill("Y");
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Input should be 'monthly'");
  });
});
