/** Shared mock API setup for E2E tests */

/**
 * A JWT-shaped token the app can decode. exp defaults to far in the future, so
 * the client counts it as signed in and never tries a refresh.
 */
export function fakeJwt(tag, exp = 4102444800) {
  const payload = btoa(JSON.stringify({ sub: "testuser", exp, tag }));
  return `e30.${payload}.sig`;
}

export async function mockAllAPIs(page) {
  // ── Catch-all: intercept any /api/ request that isn't explicitly mocked ──
  // Returns an empty JSON response to prevent ECONNREFUSED crashes when
  // navigating to pages whose specific API endpoints aren't mocked below.
  await page.route("**/api/**", r => {
    r.fulfill({ json: {} });
  });

  // ── Plaid Link's CDN script ──
  // The Dashboard and Settings mount Plaid Link, which loads its script from
  // cdn.plaid.com. Serve an empty script so no test depends on the internet or
  // on what Plaid's real script does in a test browser (#162).
  await page.route("https://cdn.plaid.com/**", r =>
    r.fulfill({ contentType: "application/javascript", body: "" }));

  // ── Auth ──
  await page.route("**/api/auth/login", r =>
    r.fulfill({ json: { token: "test-jwt-token" } }));
  await page.route("**/api/auth/me", r =>
    r.fulfill({ json: { username: "testuser", two_fa_enabled: 0 } }));
  await page.route("**/api/auth/users", r =>
    r.fulfill({ json: [{ username: "testuser" }] }));
  await page.route("**/api/auth/security-log*", r =>
    r.fulfill({ json: { lines: [] } }));

  // ── Net worth ──
  await page.route("**/api/net-worth/latest", r =>
    r.fulfill({ json: { total: 250000, liquid: 50000, invested: 150000, real_estate: 100000, vehicles: 20000, liabilities: 70000, crypto: 0, other_assets: 0, snapped_at: "2026-03-14" } }));
  await page.route("**/api/net-worth/history*", r =>
    r.fulfill({ json: [] }));

  // ── Accounts (sub-routes first, then base) ──
  await page.route("**/api/accounts/institutions/order*", r =>
    r.fulfill({ json: { names: [] } }));
  await page.route("**/api/accounts/portfolio/performance*", r =>
    r.fulfill({ json: [] }));
  await page.route("**/api/accounts", r =>
    r.fulfill({ json: [{ id: 1, name: "Chase Checking", display_name: null, mask: "1234", type: "depository", subtype: "checking", institution_name: "Chase", current: 5000, available: 4900 }] }));

  // ── Linked accounts (#181): no links unless a test adds them ──
  await page.route("**/api/linked-accounts/summary", r =>
    r.fulfill({ json: { groups: [] } }));

  // ── Other data endpoints ──
  await page.route("**/api/manual", r =>
    r.fulfill({ json: [{ id: 1, name: "Primary Home", category: "home_value", value: 450000, entered_at: "2026-03-01" }] }));
  await page.route("**/api/plaid/items", r =>
    r.fulfill({ json: [] }));
  await page.route("**/api/market/rates*", r =>
    r.fulfill({ json: { rates: [] } }));

  // ── Operating costs (#183): an empty panel unless a test adds rows ──
  await page.route("**/api/operating-costs", r =>
    r.fulfill({ json: { rows: [], total_monthly: 0, unknown_count: 0, upcoming: [],
      anthropic: { configured: true, this_month: null, last_month: null, projected: null, spike: false, stale: false, fetched_at: null },
      plaid: { items: 0, per_item_price: null } } }));
}

/**
 * Sign in without registering any mocks. Call mockAllAPIs() first, then add
 * test-specific overrides, then loginOnly(): the last route registered wins, so
 * loginMocked() (which registers the base mocks itself) would hide overrides.
 */
export async function loginOnly(page, path = "/") {
  await page.goto(path);
  await page.getByPlaceholder(/username/i).fill("testuser");
  await page.getByPlaceholder(/password/i).fill("testpassword");
  await page.getByRole("button", { name: /sign in|login|log in/i }).click();
  await page.waitForSelector("text=Net Worth", { timeout: 8000 });
}

export async function loginMocked(page) {
  await mockAllAPIs(page);
  await loginOnly(page);
}
