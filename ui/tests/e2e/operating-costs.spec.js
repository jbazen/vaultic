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
    anthropic: { configured: true, this_month: 4.5, last_month: 3.25, fetched_at: null },
    plaid: { active_items: 2, per_item_price: null },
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
    await mockCosts(page, [row(1, {})], { anthropic: { configured: false, this_month: null, last_month: null, fetched_at: null } });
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
});
