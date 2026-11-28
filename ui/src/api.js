// ── Token storage ─────────────────────────────────────────────────────────────
// Access tokens and refresh tokens are both stored in localStorage.
// localStorage survives browser close/reopen, so the user stays signed in
// across sessions until expiry or logout.

const getToken        = () => localStorage.getItem("vaultic_token");
const setToken        = (t) => localStorage.setItem("vaultic_token", t);
const clearToken      = () => localStorage.removeItem("vaultic_token");

const getRefreshToken  = () => localStorage.getItem("vaultic_refresh_token");
const setRefreshToken  = (t) => localStorage.setItem("vaultic_refresh_token", t);
const clearRefreshToken = () => localStorage.removeItem("vaultic_refresh_token");

// ── JWT expiry helper ─────────────────────────────────────────────────────────

/** Decode the JWT expiry claim (no signature verification — timing only). */
function getTokenExpiry(token) {
  try {
    const payload = JSON.parse(atob(token.split(".")[1]));
    return (payload.exp || 0) * 1000; // exp is seconds → ms
  } catch {
    return 0;
  }
}

// ── Silent refresh ────────────────────────────────────────────────────────────

// Guard: prevents concurrent refresh calls if multiple requests fire simultaneously
let _refreshing = null;

/**
 * Swap the refresh token for a new access + refresh token pair.
 * Resolves "ok", "invalid" (a 401: the refresh token is dead, so sign out) or
 * "retry" (a 429, a 5xx, a network error: keep the tokens, issue #168).
 */
async function refreshAccessToken(refreshToken) {
  let res;
  try {
    res = await fetch("/api/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
  } catch {
    return "retry";
  }
  if (res.status === 401) {
    // Another tab already rotated this refresh token and stored the new pair:
    // the 401 is for the old one, so keep the new tokens.
    if (getRefreshToken() !== refreshToken) return "ok";
    clearToken();
    clearRefreshToken();
    window.dispatchEvent(new Event("auth:logout"));
    return "invalid";
  }
  if (!res.ok) return "retry";
  try {
    const data = await res.json();
    if (typeof data.token !== "string" || typeof data.refresh_token !== "string") return "retry";
    setToken(data.token);
    setRefreshToken(data.refresh_token);
    return "ok";
  } catch {
    return "retry";
  }
}

/**
 * If the access token is expired or within 2 minutes of expiry, and a refresh
 * token is available, silently swap in a fresh access token before the request.
 * Uses a shared promise (_refreshing) so concurrent calls don't double-refresh.
 *
 * Only a 401 from /refresh signs the device out. When the refresh fails for
 * another reason and the access token has already expired, the request is
 * failed here instead of being sent with the expired token, whose 401 would
 * sign the device out (issue #168). The next request tries the refresh again.
 */
async function ensureFreshToken() {
  const token        = getToken();
  const refreshToken = getRefreshToken();
  if (!refreshToken) return; // Web session — no silent refresh

  // If no access token at all, or it expires within 2 minutes, refresh now
  const TWO_MIN = 2 * 60 * 1000;
  const needsRefresh = !token || (getTokenExpiry(token) - Date.now() < TWO_MIN);
  if (!needsRefresh) return;

  if (!_refreshing) {
    _refreshing = refreshAccessToken(refreshToken).finally(() => { _refreshing = null; });
  }
  const outcome = await _refreshing;
  if (outcome !== "retry") return;
  const current = getToken();
  if (!current || getTokenExpiry(current) <= Date.now()) {
    throw new Error("Couldn't renew your session. Try again in a moment.");
  }
}

// ── Core fetch wrapper ────────────────────────────────────────────────────────

// Set while a password change is in flight (issue #132). The server ends every
// session issued so far, this tab's token included, before it answers with
// replacement tokens; requests sent meanwhile would get a 401 and sign the
// user out. Resolves (never rejects) once the new tokens are stored.
let _passwordChange = null;

async function apiFetch(path, options = {}) {
  // Hold new requests until a password change has stored its new tokens.
  if (_passwordChange) await _passwordChange;
  return sendRequest(path, options);
}

// canRetry=false: no stale-token retry (a retry itself, or the password change).
async function sendRequest(path, options, canRetry = true) {
  // Silently refresh the access token if it's expired and we have a refresh token
  await ensureFreshToken();

  const token = getToken();
  const headers = { "Content-Type": "application/json", ...options.headers };
  if (token) headers["Authorization"] = `Bearer ${token}`;

  // Timeout: abort after 30s (or caller-supplied value). Without this, fetch
  // hangs indefinitely on slow mobile networks, piling up pending requests that
  // block React from processing navigation events.
  const timeout = options.timeout || 30000;
  const controller = new AbortController();
  if (options.signal) {
    // If caller supplied their own signal (e.g. page-unmount abort), forward it
    options.signal.addEventListener("abort", () => controller.abort());
  }
  const timer = setTimeout(() => controller.abort(), timeout);

  let res;
  try {
    res = await fetch(path, { ...options, headers, signal: controller.signal, cache: "no-store" });
  } finally {
    clearTimeout(timer);
  }

  // Only a 401 carrying WWW-Authenticate is a genuine Vaultic auth failure
  // (set by get_current_user). Other 401s — a bad third-party session cookie,
  // a wrong current-password — must surface as normal errors instead of
  // wiping the session and forcing a re-login with 2FA. See issue #65.
  if (res.status === 401 && res.headers.get("WWW-Authenticate")) {
    // Sent with a token a password change has just replaced (another tab or a
    // request already in flight): retry once with the new token instead.
    if (canRetry) {
      if (_passwordChange) await _passwordChange;
      const current = getToken();
      if (current && current !== token) return sendRequest(path, options, false);
    }
    clearToken();
    clearRefreshToken();
    window.dispatchEvent(new Event("auth:logout"));
    throw new Error("Session expired");
  }

  if (!res.ok) {
    const detail = await res.json().then(d => d.detail).catch(() => res.statusText);
    const err = new Error(formatDetail(detail) || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }

  return res;
}

// FastAPI sends a string detail for HTTPException and a list of {msg, ...} for a 422.
function formatDetail(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map(d => d?.msg ?? String(d)).join("; ");
  return null;
}

// ── Auth functions ────────────────────────────────────────────────────────────

/**
 * The message to show for a failed login or 2FA response (issue #157): the
 * server's detail (e.g. the lockout's "Try again in 15 minutes"), or a
 * fallback when there is none. A 429 without JSON is nginx's own per-minute
 * limit, which clears within a minute.
 */
async function authErrorMessage(res, fallback) {
  const detail = await res.json().then(d => d.detail).catch(() => null);
  if (typeof detail === "string" && detail) return detail;
  if (res.status === 429) return "Too many attempts. Wait a minute and try again.";
  if (fallback && res.status === 401) return fallback;
  return `Sign-in failed (${res.status}). Try again in a moment.`;
}

/** POST a sign-in step; a request that never reaches the server gets a plain message. */
async function postAuth(path, body) {
  try {
    return await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("Can't reach the server. Check your connection and try again.");
  }
}

/**
 * Log in with username + password.
 * rememberMe=true issues a refresh token (mobile "keep me signed in").
 * rememberMe=false issues a 30-day web access token only.
 */
export async function login(username, password, rememberMe = false) {
  const res = await postAuth("/api/auth/login", { username, password, remember_me: rememberMe });
  if (!res.ok) {
    throw new Error(res.status === 401 ? "Invalid credentials" : await authErrorMessage(res));
  }
  const data = await res.json();
  if (data.requires_2fa) return { requires_2fa: true, pending_token: data.pending_token };
  setToken(data.token);
  if (data.refresh_token) setRefreshToken(data.refresh_token);
  return { requires_2fa: false };
}

/**
 * Complete 2FA verification.
 * rememberMe must match what was passed at the login step.
 */
export async function verify2FA(pendingToken, code, rememberMe = false) {
  const res = await postAuth("/api/auth/verify-2fa",
    { pending_token: pendingToken, code, remember_me: rememberMe });
  if (!res.ok) throw new Error(await authErrorMessage(res, "Invalid or expired code"));
  const data = await res.json();
  setToken(data.token);
  if (data.refresh_token) setRefreshToken(data.refresh_token);
}

export async function logout() {
  // Refresh first if it's due, so the refresh token sent below is the current
  // one: refreshing inside apiFetch would rotate it after it was read here,
  // and the server would revoke a token that is already dead.
  try {
    await ensureFreshToken();
  } catch {
    // Refresh failed: log out with what we have
  }
  const refreshToken = getRefreshToken();
  try {
    // Send refresh token so the server revokes it immediately — prevents the
    // 90-day window from surviving a logout on mobile.
    await apiFetch("/api/auth/logout", {
      method: "POST",
      body: refreshToken ? JSON.stringify({ refresh_token: refreshToken }) : undefined,
    });
  } catch {
    // If server is unreachable, still clear locally
  }
  clearToken();
  clearRefreshToken();
  window.dispatchEvent(new Event("auth:logout"));
}

/** Revoke all refresh tokens for the current user (signs out all mobile devices). */
export async function revokeAllSessions() {
  const res = await apiFetch("/api/auth/revoke-all-sessions", { method: "POST" });
  return res.json();
}

/**
 * True if the user has a valid (or refreshable) session.
 * - If access token is present and not expired → true
 * - If access token is expired but refresh token exists → true (ensureFreshToken
 *   will swap it in transparently on the next API call)
 * - Otherwise → false (show login screen)
 */
export function isAuthed() {
  const token = getToken();
  if (token && getTokenExpiry(token) > Date.now()) return true;
  return !!getRefreshToken(); // mobile: still authenticated, will refresh on next request
}

// --- Net worth ---
export async function getNetWorthLatest() {
  const res = await apiFetch("/api/net-worth/latest");
  return res.json();
}

export async function getNetWorthHistory(days = 365) {
  const res = await apiFetch(`/api/net-worth/history?days=${days}`);
  return res.json();
}

// --- Accounts ---
export async function getAccounts() {
  const res = await apiFetch("/api/accounts");
  return res.json();
}

export async function getInstitutionOrder(page) {
  const res = await apiFetch(`/api/accounts/institutions/order?page=${encodeURIComponent(page)}`);
  return res.json();
}

export async function reorderInstitutions(page, names) {
  const res = await apiFetch("/api/accounts/institutions/reorder", {
    method: "PATCH",
    body: JSON.stringify({ page, names }),
  });
  return res.json();
}

export async function getBalanceHistory(accountId, days = 365) {
  const res = await apiFetch(`/api/accounts/${accountId}/balances?days=${days}`);
  return res.json();
}

export async function getPortfolioPerformance(days = 365) {
  const res = await apiFetch(`/api/accounts/portfolio/performance?days=${days}`);
  return res.json();
}

export async function getTransactions(accountId, limit = 50, offset = 0) {
  const res = await apiFetch(`/api/accounts/${accountId}/transactions?limit=${limit}&offset=${offset}`);
  return res.json();
}

// --- Plaid ---
export async function createLinkToken() {
  const res = await apiFetch("/api/plaid/link-token", { method: "POST" });
  return res.json();
}

// Update-mode link token: repairs an existing item whose login expired
// (ITEM_LOGIN_REQUIRED) without creating a duplicate institution.
export async function createUpdateLinkToken(itemId) {
  const res = await apiFetch("/api/plaid/link-token/update", {
    method: "POST",
    body: JSON.stringify({ item_id: itemId }),
  });
  return res.json();
}

export async function exchangeToken(public_token, institution_id, institution_name) {
  const res = await apiFetch("/api/plaid/exchange", {
    method: "POST",
    body: JSON.stringify({ public_token, institution_id, institution_name }),
  });
  return res.json();
}

export async function triggerSync() {
  const res = await apiFetch("/api/plaid/sync", { method: "POST" });
  return res.json();
}

// Reset Plaid cursors and re-fetch all transactions with corrected refund signs.
// Uses 5-minute timeout — full resync pulls thousands of transactions across all items.
export async function forceResync() {
  const res = await apiFetch("/api/plaid/resync", { method: "POST", timeout: 300000 });
  return res.json();
}

export async function getPlaidItems() {
  const res = await apiFetch("/api/plaid/items");
  return res.json();
}

export async function removePlaidItem(itemId) {
  const res = await apiFetch(`/api/plaid/items/${itemId}`, { method: "DELETE" });
  return res.json();
}

// --- Account rename ---
export async function renameAccount(accountId, displayName) {
  const res = await apiFetch(`/api/accounts/${accountId}/rename`, {
    method: "PATCH",
    body: JSON.stringify({ display_name: displayName }),
  });
  return res.json();
}

// --- Account notes ---
// Saves a user-written description for any Plaid or Coinbase account.
// Empty string clears the note (stored as NULL server-side).
export async function updateAccountNotes(accountId, notes) {
  const res = await apiFetch(`/api/accounts/${accountId}/notes`, {
    method: "PATCH",
    body: JSON.stringify({ notes }),
  });
  return res.json();
}

// --- Manual entry rename ---
// Updates the display name of a PDF-imported manual entry.
// Optionally updates notes too — only pass notes when you want to change it;
// omitting notes preserves whatever is already stored.
export async function renameManualEntry(entryId, name, notes) {
  const body = { name };
  if (notes !== undefined) body.notes = notes;
  const res = await apiFetch(`/api/manual/${entryId}/rename`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
  return res.json();
}

// --- User management ---
export async function getUsers() {
  const res = await apiFetch("/api/auth/users");
  return res.json();
}

export async function createUser(username, password) {
  const res = await apiFetch("/api/auth/users", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  return res.json();
}

export async function deleteUser(username) {
  const res = await apiFetch(`/api/auth/users/${username}`, { method: "DELETE" });
  return res.json();
}

/**
 * Change the password. The server signs out every session issued so far,
 * this one included, and returns replacement tokens for this device (#132).
 * remember_me asks for the same session type this device already has.
 * Other requests wait until the new tokens are stored (see _passwordChange).
 */
export async function changePassword(current_password, new_password) {
  let done;
  const gate = new Promise(resolve => { done = resolve; });
  _passwordChange = gate;
  try {
    const res = await sendRequest("/api/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password, remember_me: !!getRefreshToken() }),
    }, false);
    const data = await res.json();
    if (data.token) {
      setToken(data.token);
      if (data.refresh_token) setRefreshToken(data.refresh_token);
      else clearRefreshToken();
    }
    return data;
  } finally {
    if (_passwordChange === gate) _passwordChange = null;
    done();
  }
}

// --- 2FA (TOTP) ---
export async function totpSetup() {
  // Returns SVG string of QR code
  const res = await apiFetch("/api/auth/2fa/setup", { method: "POST" });
  return res.text(); // SVG markup
}

export async function totpConfirm(code) {
  const res = await apiFetch("/api/auth/2fa/confirm", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
  return res.json();
}

export async function disable2FA(password) {
  const res = await apiFetch("/api/auth/2fa/disable", {
    method: "POST",
    body: JSON.stringify({ password }),
  });
  return res.json();
}

export async function getMe() {
  const res = await apiFetch("/api/auth/me");
  return res.json();
}

export async function getSecurityLog(lines = 500) {
  const res = await apiFetch(`/api/auth/security-log?lines=${lines}`);
  return res.json();
}

// --- PDF ingestion ---
export async function ingestPDF(file) {
  const token = getToken();
  const form = new FormData();
  form.append("file", file);
  const res = await fetch("/api/pdf/ingest", {
    method: "POST",
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: form,
  });
  if (res.status === 401) { clearToken(); window.dispatchEvent(new Event("auth:logout")); throw new Error("Session expired"); }
  if (!res.ok) { const e = await res.json(); throw new Error(e.detail || "PDF parse failed"); }
  return res.json();
}

export async function saveParsedPDF(entries) {
  const res = await apiFetch("/api/pdf/save", {
    method: "POST",
    body: JSON.stringify({ entries }),
  });
  return res.json();
}

// --- Crypto ---
export async function syncCoinbase() {
  const res = await apiFetch("/api/crypto/sync", { method: "POST" });
  return res.json();
}

// --- Plaid investment data ---
// Fetches current holdings snapshot for one investment account, joined with security
// metadata (name, ticker, type) and computed gain/loss fields.
export async function getAccountHoldings(accountId) {
  const res = await apiFetch(`/api/accounts/${accountId}/holdings`);
  return res.json(); // { holdings: [...], totals: [{ iso_currency_code, unofficial_currency_code, total_value }] }
}

// Fetches buy/sell/dividend/transfer history for one investment account.
// Paginated: default 100 rows, use offset for next pages.
export async function getAccountInvestmentTransactions(accountId, limit = 100, offset = 0) {
  const res = await apiFetch(`/api/accounts/${accountId}/investment-transactions?limit=${limit}&offset=${offset}`);
  return res.json();
}

// --- Manual entries ---
export async function getManualEntries() {
  const res = await apiFetch("/api/manual");
  return res.json();
}

export async function addManualEntry(entry) {
  const res = await apiFetch("/api/manual", {
    method: "POST",
    body: JSON.stringify(entry),
  });
  return res.json();
}

export async function deleteManualEntry(id) {
  const res = await apiFetch(`/api/manual/${id}`, { method: "DELETE" });
  return res.json();
}

// --- Operating costs (#183) ---
export async function getOperatingCosts() {
  const res = await apiFetch("/api/operating-costs");
  return res.json();
}

export async function addOperatingCost(cost) {
  const res = await apiFetch("/api/operating-costs", {
    method: "POST",
    body: JSON.stringify(cost),
  });
  return res.json();
}

export async function updateOperatingCost(id, cost) {
  const res = await apiFetch(`/api/operating-costs/${id}`, {
    method: "PATCH",
    body: JSON.stringify(cost),
  });
  return res.json();
}

export async function deleteOperatingCost(id) {
  const res = await apiFetch(`/api/operating-costs/${id}`, { method: "DELETE" });
  return res.json();
}

// Fetches balance history for a PDF-imported manual entry from manual_entry_snapshots.
// Returns [{snapped_at, current}] in ascending date order — same shape as
// getBalanceHistory() so BalanceChart renders both Plaid and PDF accounts identically.
export async function getManualEntryHistory(entryId, days = 1825) {
  const res = await apiFetch(`/api/manual/${entryId}/history?days=${days}`);
  return res.json();
}

// Toggles whether a manual entry is excluded from the net worth total.
// Useful when a PDF import creates both an "Overall Portfolio" summary entry
// and individual per-account entries — exclude the summary to avoid double-counting.
export async function toggleExcludeFromNetWorth(id) {
  const res = await apiFetch(`/api/manual/${id}/exclude`, { method: "PATCH" });
  return res.json(); // { exclude_from_net_worth: 0 | 1 }
}

// ── Web Push / PWA ────────────────────────────────────────────────────────────

/** Fetch the server's VAPID public key (no auth required). */
export async function getPushVapidKey() {
  const res = await fetch("/api/push/vapid-public-key");
  if (!res.ok) throw new Error("Push not configured on server");
  const data = await res.json();
  return data.publicKey;
}

/**
 * Convert a base64url string to a Uint8Array.
 * Required to pass the VAPID public key as applicationServerKey to
 * PushManager.subscribe(), which expects a BufferSource, not a string.
 */
export function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64  = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw     = atob(base64);
  return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
}

/**
 * Subscribe this browser to Web Push and register the subscription with
 * the Vaultic server. Returns the PushSubscription object on success.
 *
 * Flow:
 *   1. Fetch VAPID public key from server
 *   2. Request notification permission from the user
 *   3. Call PushManager.subscribe() with the VAPID key
 *   4. POST the subscription to /api/push/subscribe
 */
export async function subscribePush() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    throw new Error("Push notifications are not supported in this browser");
  }

  const vapidKey = await getPushVapidKey();
  const reg      = await navigator.serviceWorker.ready;

  const subscription = await reg.pushManager.subscribe({
    userVisibleOnly:      true,
    applicationServerKey: urlBase64ToUint8Array(vapidKey),
  });

  const json = subscription.toJSON();
  const res  = await apiFetch("/api/push/subscribe", {
    method: "POST",
    body: JSON.stringify({
      endpoint: json.endpoint,
      p256dh:   json.keys.p256dh,
      auth:     json.keys.auth,
    }),
  });
  await res.json();

  return subscription;
}

/** Unsubscribe from Web Push and notify the server to deactivate the record. */
export async function unsubscribePush() {
  if (!("serviceWorker" in navigator)) return;

  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.getSubscription();
  if (!sub) return;

  const endpoint = sub.endpoint;
  await sub.unsubscribe();

  await apiFetch("/api/push/unsubscribe", {
    method: "POST",
    body: JSON.stringify({ endpoint }),
  });
}

/** Return the current PushSubscription, or null if not subscribed. */
export async function getPushSubscription() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) return null;
  const reg = await navigator.serviceWorker.ready;
  return reg.pushManager.getSubscription();
}

/** Fire a test push notification to all active subscriptions. */
export async function sendTestPush() {
  const res = await apiFetch("/api/push/test", { method: "POST" });
  return res.json();
}

// ── Market Rates ──────────────────────────────────────────────────────────────
export async function getMarketRates() {
  const res = await apiFetch("/api/market/rates");
  return res.json(); // { rates: [{label, value, source}], cached }
}

// ── Ticker Feed ──────────────────────────────────────────────────────────────
export async function getFeedSummary() {
  const res = await apiFetch("/api/feed/summary");
  return res.json();
}
export async function refreshFeedQuotes() {
  const res = await apiFetch("/api/feed/quotes/refresh", { method: "POST" });
  return res.json();
}
export async function refreshFeedNews() {
  const res = await apiFetch("/api/feed/news/refresh", { method: "POST" });
  return res.json();
}


// ── Investor360 (Parker Financial) ──────────────────────────────────────────
export async function i360Sync(sessionCookie) {
  const res = await apiFetch("/api/investor360/sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_cookie: sessionCookie }),
    timeout: 60000,  // 60s — sync calls 7 endpoints
  });
  return res.json();
}
export async function i360Status() {
  const res = await apiFetch("/api/investor360/status");
  return res.json();
}
export async function i360Holdings() {
  const res = await apiFetch("/api/investor360/holdings");
  return res.json();
}
export async function i360AccountHoldings(accountId) {
  const res = await apiFetch(`/api/investor360/holdings/${accountId}`);
  return res.json();
}
// Pass accountId for per-account data; omit for portfolio-wide.
export async function i360Performance(accountId) {
  const q = accountId != null ? `?account_id=${accountId}` : "";
  const res = await apiFetch(`/api/investor360/performance${q}`);
  return res.json();
}
export async function i360AssetAllocation(accountId) {
  const q = accountId != null ? `?account_id=${accountId}` : "";
  const res = await apiFetch(`/api/investor360/asset-allocation${q}`);
  return res.json();
}
export async function i360BalanceHistory() {
  const res = await apiFetch("/api/investor360/balance-history");
  return res.json();
}
export async function i360ActivitySummary(accountId) {
  const q = accountId != null ? `?account_id=${accountId}` : "";
  const res = await apiFetch(`/api/investor360/activity-summary${q}`);
  return res.json();
}
export async function i360MarketSummary() {
  const res = await apiFetch("/api/investor360/market-summary");
  return res.json();
}
export async function i360SyncLog(limit = 20) {
  const res = await apiFetch(`/api/investor360/sync-log?limit=${limit}`);
  return res.json();
}

// ── Linked accounts (#181): LPL accounts joined to their Parker history ──────
export async function getLinkedSummary() {
  const res = await apiFetch("/api/linked-accounts/summary");
  return res.json();
}
export async function getAccountAllocation(accountId) {
  const res = await apiFetch(`/api/linked-accounts/allocation/${accountId}`);
  return res.json();
}
export async function setAccountLinkActive(linkId, active) {
  const res = await apiFetch(`/api/linked-accounts/${linkId}`, {
    method: "PATCH",
    body: JSON.stringify({ active }),
  });
  return res.json();
}


// ── Insperity 401K ──────────────────────────────────────────────────────────
export async function insperitySync(curlCommand) {
  const res = await apiFetch("/api/insperity/sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ curl_command: curlCommand }),
    timeout: 60000,
  });
  return res.json();
}
export async function insperityStatus() {
  const res = await apiFetch("/api/insperity/status");
  return res.json();
}
export async function insperityHoldings() {
  const res = await apiFetch("/api/insperity/holdings");
  return res.json();
}
export async function insperityPerformance() {
  const res = await apiFetch("/api/insperity/performance");
  return res.json();
}
export async function insperityContributions() {
  const res = await apiFetch("/api/insperity/contributions");
  return res.json();
}
export async function insperityActivity() {
  const res = await apiFetch("/api/insperity/activity");
  return res.json();
}
export async function insperityTransactions() {
  const res = await apiFetch("/api/insperity/transactions");
  return res.json();
}
export async function insperityAllocations() {
  const res = await apiFetch("/api/insperity/allocations");
  return res.json();
}
export async function insperityPrices() {
  const res = await apiFetch("/api/insperity/prices");
  return res.json();
}
export async function insperitySyncLog(limit = 20) {
  const res = await apiFetch(`/api/insperity/sync-log?limit=${limit}`);
  return res.json();
}

// --- Voya 401k full-data tabs ---
export async function voyaHoldings() {
  const res = await apiFetch("/api/voya/holdings");
  return res.json();
}
export async function voyaTransactions(limit = 100) {
  const res = await apiFetch(`/api/voya/transactions?limit=${limit}`);
  return res.json();
}
export async function voyaPerformance() {
  const res = await apiFetch("/api/voya/performance");
  return res.json();
}
export async function voyaAllocations() {
  const res = await apiFetch("/api/voya/allocations");
  return res.json();
}
export async function voyaFundPerformance() {
  const res = await apiFetch("/api/voya/fund-performance");
  return res.json();
}
export async function voyaContributions() {
  const res = await apiFetch("/api/voya/contributions");
  return res.json();
}
