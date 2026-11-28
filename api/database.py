"""SQLite database setup and connection management."""
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "vaultic.db"
DB_PATH.parent.mkdir(exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    is_active     INTEGER DEFAULT 1,
    created_at    DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id         INTEGER PRIMARY KEY,
    username   TEXT NOT NULL,
    ip         TEXT NOT NULL,
    success    INTEGER NOT NULL,
    attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plaid_items (
    id                INTEGER PRIMARY KEY,
    item_id           TEXT UNIQUE NOT NULL,
    institution_id    TEXT,
    institution_name  TEXT,
    access_token_enc  TEXT NOT NULL,
    cursor            TEXT,
    last_synced_at    DATETIME,
    created_at        DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS accounts (
    id               INTEGER PRIMARY KEY,
    plaid_account_id TEXT UNIQUE,
    plaid_item_id    INTEGER REFERENCES plaid_items(id),
    name             TEXT NOT NULL,
    display_name     TEXT,
    official_name    TEXT,
    mask             TEXT,
    type             TEXT NOT NULL,
    subtype          TEXT,
    institution_name TEXT,
    is_manual        INTEGER DEFAULT 0,
    is_active        INTEGER DEFAULT 1,
    created_at       DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS account_balances (
    id                INTEGER PRIMARY KEY,
    account_id        INTEGER NOT NULL REFERENCES accounts(id),
    current           REAL,
    available         REAL,
    limit_amount      REAL,
    iso_currency_code TEXT DEFAULT 'USD',
    snapped_at        DATE NOT NULL,
    created_at        DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(account_id, snapped_at)
);

CREATE TABLE IF NOT EXISTS transactions (
    id             INTEGER PRIMARY KEY,
    transaction_id TEXT UNIQUE NOT NULL,
    account_id     INTEGER NOT NULL REFERENCES accounts(id),
    amount         REAL NOT NULL,
    date           TEXT NOT NULL,
    name           TEXT,
    merchant_name  TEXT,
    category       TEXT,
    pending        INTEGER DEFAULT 0,
    created_at     DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS net_worth_snapshots (
    id           INTEGER PRIMARY KEY,
    snapped_at   DATE UNIQUE NOT NULL,
    total        REAL NOT NULL,
    liquid       REAL DEFAULT 0,
    invested     REAL DEFAULT 0,
    crypto       REAL DEFAULT 0,
    real_estate  REAL DEFAULT 0,
    vehicles     REAL DEFAULT 0,
    liabilities  REAL DEFAULT 0,
    other_assets REAL DEFAULT 0,
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS manual_entries (
    id                    INTEGER PRIMARY KEY,
    name                  TEXT NOT NULL,
    category              TEXT NOT NULL,
    value                 REAL NOT NULL,
    notes                 TEXT,
    summary_json          TEXT,
    entered_at            DATE NOT NULL,
    exclude_from_net_worth INTEGER DEFAULT 0,
    created_at            DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS manual_holdings (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    manual_entry_id   INTEGER NOT NULL REFERENCES manual_entries(id) ON DELETE CASCADE,
    name              TEXT NOT NULL,
    ticker            TEXT,
    asset_class       TEXT,
    shares            REAL,
    price             REAL,
    value             REAL,
    pct_assets        REAL,
    principal         REAL,
    gain_loss_dollars REAL,
    gain_loss_pct     REAL,
    notes             TEXT,
    created_at        DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plaid_securities (
    id                INTEGER PRIMARY KEY,
    security_id       TEXT UNIQUE NOT NULL,
    name              TEXT,
    ticker_symbol     TEXT,
    type              TEXT,
    close_price       REAL,
    close_price_as_of TEXT,
    iso_currency_code TEXT DEFAULT 'USD',
    cusip             TEXT,
    isin              TEXT,
    updated_at        DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plaid_holdings (
    id                       INTEGER PRIMARY KEY,
    account_id               INTEGER NOT NULL REFERENCES accounts(id),
    security_id              TEXT NOT NULL,
    institution_value        REAL,
    institution_price        REAL,
    institution_price_as_of  TEXT,
    quantity                 REAL,
    cost_basis               REAL,
    iso_currency_code        TEXT DEFAULT 'USD',
    snapped_at               DATE NOT NULL,
    created_at               DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(account_id, security_id, snapped_at)
);

CREATE TABLE IF NOT EXISTS plaid_investment_transactions (
    id                        INTEGER PRIMARY KEY,
    investment_transaction_id TEXT UNIQUE NOT NULL,
    account_id                INTEGER NOT NULL REFERENCES accounts(id),
    security_id               TEXT,
    date                      TEXT NOT NULL,
    name                      TEXT,
    quantity                  REAL,
    amount                    REAL,
    fees                      REAL,
    type                      TEXT,
    subtype                   TEXT,
    cancel_transaction_id     TEXT,
    iso_currency_code         TEXT DEFAULT 'USD',
    created_at                DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Monthly operating costs of the household's projects (#183), one shared list. amount NULL = unknown,
-- shown as "needs your amount". For source estimate_plaid the amount is the
-- per-connected-institution price.
CREATE TABLE IF NOT EXISTS operating_costs (
    id            INTEGER PRIMARY KEY,
    service       TEXT NOT NULL,
    project       TEXT NOT NULL,
    category      TEXT NOT NULL,
    amount        REAL,
    cycle         TEXT NOT NULL,
    start_date    TEXT NOT NULL,
    end_date      TEXT,
    renewal_date  TEXT,
    source        TEXT NOT NULL DEFAULT 'manual',
    notes         TEXT,
    created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- One row ('household') once the seed rows exist, so a deleted seed row never returns.
CREATE TABLE IF NOT EXISTS operating_costs_seeded (
    scope      TEXT PRIMARY KEY,
    seeded_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Anthropic cost feed: dollars spent per calendar month ('YYYY-MM').
CREATE TABLE IF NOT EXISTS operating_cost_usage (
    source      TEXT NOT NULL,
    month       TEXT NOT NULL,
    amount      REAL NOT NULL,
    fetched_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
    data_refreshed_at TEXT,   -- the API's own "data complete up to" time, when it gave one
    PRIMARY KEY (source, month)
);
"""

# Run these migrations on existing databases to add new columns
MIGRATIONS = [
    "ALTER TABLE accounts ADD COLUMN display_name TEXT",
    "ALTER TABLE accounts ADD COLUMN mask TEXT",
    "CREATE TABLE IF NOT EXISTS login_attempts (id INTEGER PRIMARY KEY, username TEXT NOT NULL, ip TEXT NOT NULL, success INTEGER NOT NULL, attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, is_active INTEGER DEFAULT 1, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
    "ALTER TABLE users ADD COLUMN two_fa_enabled INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN totp_secret TEXT",
    "ALTER TABLE users ADD COLUMN totp_pending_secret TEXT",
    "ALTER TABLE accounts ADD COLUMN source TEXT DEFAULT 'plaid'",
    "ALTER TABLE account_balances ADD COLUMN native_balance REAL",
    "ALTER TABLE account_balances ADD COLUMN unit_price REAL",
    "CREATE TABLE IF NOT EXISTS manual_holdings (id INTEGER PRIMARY KEY AUTOINCREMENT, manual_entry_id INTEGER NOT NULL REFERENCES manual_entries(id) ON DELETE CASCADE, name TEXT NOT NULL, ticker TEXT, asset_class TEXT, shares REAL, price REAL, value REAL, pct_assets REAL, principal REAL, gain_loss_dollars REAL, gain_loss_pct REAL, notes TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
    "ALTER TABLE manual_entries ADD COLUMN summary_json TEXT",
    "ALTER TABLE manual_entries ADD COLUMN exclude_from_net_worth INTEGER DEFAULT 0",
    """CREATE TABLE IF NOT EXISTS plaid_securities (
        id INTEGER PRIMARY KEY, security_id TEXT UNIQUE NOT NULL,
        name TEXT, ticker_symbol TEXT, type TEXT, close_price REAL,
        close_price_as_of TEXT, iso_currency_code TEXT DEFAULT 'USD',
        cusip TEXT, isin TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS plaid_holdings (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
        security_id TEXT NOT NULL, institution_value REAL, institution_price REAL,
        institution_price_as_of TEXT, quantity REAL, cost_basis REAL,
        iso_currency_code TEXT DEFAULT 'USD', snapped_at DATE NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(account_id, security_id, snapped_at))""",
    """CREATE TABLE IF NOT EXISTS plaid_investment_transactions (
        id INTEGER PRIMARY KEY, investment_transaction_id TEXT UNIQUE NOT NULL,
        account_id INTEGER NOT NULL REFERENCES accounts(id), security_id TEXT,
        date TEXT NOT NULL, name TEXT, quantity REAL, amount REAL, fees REAL,
        type TEXT, subtype TEXT, cancel_transaction_id TEXT,
        iso_currency_code TEXT DEFAULT 'USD',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP)""",
    # User-written description shown inline on Dashboard/Accounts pages (editable via pencil icon)
    "ALTER TABLE accounts ADD COLUMN notes TEXT",
    # Append-only balance history for PDF-imported manual entries — one row per (name, date).
    # Separate from manual_entries so re-imports don't destroy history used for performance charts.
    """CREATE TABLE IF NOT EXISTS manual_entry_snapshots (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        name      TEXT NOT NULL,
        category  TEXT NOT NULL,
        value     REAL NOT NULL,
        snapped_at DATE NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(name, snapped_at)
    )""",
    # ── Web Push subscriptions ─────────────────────────────────────────────────
    # Stores browser PushSubscription objects so the server can send encrypted
    # Web Push notifications (RFC 8291 / VAPID) to subscribed devices.
    # Soft-delete (is_active=0) rather than hard-delete so expired subscriptions
    # can be audited and don't re-appear if re-added with the same endpoint.
    """CREATE TABLE IF NOT EXISTS push_subscriptions (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        endpoint     TEXT NOT NULL UNIQUE,
        p256dh       TEXT NOT NULL,
        auth         TEXT NOT NULL,
        is_active    INTEGER DEFAULT 1,
        created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
    )""",
    # Store which user subscribed, so notifications go to that user's devices
    "ALTER TABLE push_subscriptions ADD COLUMN username TEXT",

    # manual_holdings_snapshots: append-only dated holdings snapshots.
    # Every PDF import writes one row per holding per statement date so we keep
    # full historical holdings data — what was held, at what price, cost basis,
    # gain/loss — for every month we have a statement for.
    # UNIQUE on (entry_name, snapped_at, holding_name) so re-importing the same
    # statement period overwrites rather than duplicates.
    """CREATE TABLE IF NOT EXISTS manual_holdings_snapshots (
        id                      INTEGER PRIMARY KEY AUTOINCREMENT,
        entry_name              TEXT NOT NULL,
        snapped_at              DATE NOT NULL,
        holding_name            TEXT NOT NULL,
        ticker                  TEXT,
        asset_class             TEXT,
        shares                  REAL,
        price                   REAL,
        value                   REAL,
        cost                    REAL,
        avg_unit_cost           REAL,
        gain_loss_dollars       REAL,
        gain_loss_pct           REAL,
        pct_assets              REAL,
        estimated_annual_income REAL,
        estimated_yield_pct     REAL,
        created_at              DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(entry_name, snapped_at, holding_name)
    )""",
    # Add new holding-level fields to manual_holdings (current-snapshot table)
    "ALTER TABLE manual_holdings ADD COLUMN avg_unit_cost REAL",
    "ALTER TABLE manual_holdings ADD COLUMN estimated_annual_income REAL",
    "ALTER TABLE manual_holdings ADD COLUMN estimated_yield_pct REAL",

    # account_number as a first-class indexed column on all manual account tables.
    # Stored normalized (uppercase, non-alphanumeric stripped) so B37-601959 == B37601959.
    # Used for matching across re-imports regardless of display name changes.
    "ALTER TABLE manual_entries ADD COLUMN account_number TEXT",
    "ALTER TABLE manual_entry_snapshots ADD COLUMN account_number TEXT",
    "ALTER TABLE manual_holdings_snapshots ADD COLUMN account_number TEXT",
    "CREATE INDEX IF NOT EXISTS idx_manual_entries_acct ON manual_entries(account_number)",
    "CREATE INDEX IF NOT EXISTS idx_manual_entry_snaps_acct ON manual_entry_snapshots(account_number)",
    "CREATE INDEX IF NOT EXISTS idx_manual_holdings_snaps_acct ON manual_holdings_snapshots(account_number)",

    # RBAC: admin flag for user management and security log access.
    # New users default to non-admin; the env-seeded user is created as admin (auth.py).
    "ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0",

    # ── Refresh tokens (mobile "keep me signed in") ─────────────────────────
    # Only the SHA-256 hash of the raw token is stored — never the raw value.
    # Rotation: each /auth/refresh call revokes the old row and inserts a new one.
    # Logout: sets revoked=1 so even a stolen copy becomes useless immediately.
    """CREATE TABLE IF NOT EXISTS refresh_tokens (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        token_hash TEXT NOT NULL UNIQUE,
        username   TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked    INTEGER DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )""",

    # Store Plaid's detailed personal finance category (e.g. "GENERAL_SERVICES_REFUNDS_AND_RETURNS")
    # so we can reliably detect refunds even when Plaid's amount sign is wrong.
    "ALTER TABLE transactions ADD COLUMN category_detail TEXT",
    # Additional Plaid fields for richer transaction data.
    # payment_channel: "online", "in store", or "other" — spending channel analysis
    "ALTER TABLE transactions ADD COLUMN payment_channel TEXT",
    # authorized_date: when the bank authorized the transaction (vs date = posted date)
    "ALTER TABLE transactions ADD COLUMN authorized_date TEXT",
    # original_description: raw bank description before Plaid's cleanup/normalization
    "ALTER TABLE transactions ADD COLUMN original_description TEXT",
    # merchant_entity_id: Plaid's normalized merchant identifier for cross-transaction linking
    "ALTER TABLE transactions ADD COLUMN merchant_entity_id TEXT",
    # check_number: check number from Plaid
    "ALTER TABLE transactions ADD COLUMN check_number TEXT",
    # logo_url: merchant logo for UI display
    "ALTER TABLE transactions ADD COLUMN logo_url TEXT",
    # website: merchant website URL
    "ALTER TABLE transactions ADD COLUMN website TEXT",
    # transaction_code: Plaid-specific code (e.g. for refunds, direct deposits)
    "ALTER TABLE transactions ADD COLUMN transaction_code TEXT",
    # Seed a "Manual Transactions" account for user-created transactions.
    # is_manual=1 flags it as non-Plaid; plaid_account_id='__manual__' satisfies UNIQUE.
    """INSERT OR IGNORE INTO accounts (plaid_account_id, name, type, subtype, is_manual)
       VALUES ('__manual__', 'Manual Transactions', 'other', 'manual', 1)""",
    # ── Ticker Feed ────────────────────────────────────────────────────────────
    # Cached price quotes for held tickers (crypto + equity/mutual funds).
    # UNIQUE(symbol) so INSERT OR REPLACE naturally refreshes stale rows.
    """CREATE TABLE IF NOT EXISTS ticker_quotes (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol      TEXT NOT NULL UNIQUE,
        asset_type  TEXT NOT NULL,
        price       REAL,
        change_pct  REAL,
        prev_close  REAL,
        market_cap  REAL,
        source      TEXT,
        fetched_at  DATETIME NOT NULL
    )""",
    # Cached news articles from Tavily, deduplicated by URL.
    """CREATE TABLE IF NOT EXISTS news_articles (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        title        TEXT NOT NULL,
        url          TEXT NOT NULL UNIQUE,
        source_name  TEXT,
        snippet      TEXT,
        relevance    TEXT,
        published_at TEXT,
        fetched_at   DATETIME NOT NULL
    )""",

    # ── Investor360 Integration (Parker Financial / Commonwealth / NFS) ────────
    # Sync audit log — one row per sync attempt
    """CREATE TABLE IF NOT EXISTS i360_sync_log (
        id                    INTEGER PRIMARY KEY,
        synced_at             DATETIME DEFAULT CURRENT_TIMESTAMP,
        status                TEXT NOT NULL,
        accounts_synced       INTEGER DEFAULT 0,
        holdings_count        INTEGER DEFAULT 0,
        total_portfolio_value REAL,
        duration_ms           INTEGER,
        error                 TEXT,
        api_versions          TEXT,
        schema_warnings       TEXT
    )""",
    # Maps I360 accounts to Vaultic accounts (source='investor360')
    """CREATE TABLE IF NOT EXISTS i360_account_map (
        id                       INTEGER PRIMARY KEY,
        account_id               INTEGER NOT NULL REFERENCES accounts(id),
        i360_account_id          INTEGER NOT NULL UNIQUE,
        account_number           TEXT NOT NULL,
        household_id             INTEGER NOT NULL,
        registration_type        TEXT,
        registration_group       TEXT,
        registration_description TEXT,
        business_line            TEXT,
        investment_objective     TEXT,
        open_date                TEXT,
        created_at               DATETIME DEFAULT CURRENT_TIMESTAMP
    )""",
    # Full holdings — every position per sync date (43 fields)
    """CREATE TABLE IF NOT EXISTS i360_holdings (
        id                              INTEGER PRIMARY KEY,
        account_id                      INTEGER NOT NULL REFERENCES accounts(id),
        snapped_at                      DATE NOT NULL,
        symbol                          TEXT,
        cusip                           TEXT,
        description                     TEXT NOT NULL,
        product_type                    TEXT,
        quantity                        REAL,
        price                           REAL,
        value_dollars                   REAL,
        accrued_interest                REAL DEFAULT 0,
        assets_percentage               REAL,
        asset_type                      TEXT,
        asset_sub_type                  TEXT,
        asset_category                  TEXT,
        primary_asset_class             TEXT,
        position_type                   TEXT,
        est_tax_cost_dollars            REAL,
        est_tax_cost_gain_loss_dollars  REAL,
        est_tax_cost_gain_loss_pct      REAL,
        est_unit_tax_cost               REAL,
        principal_dollars               REAL,
        principal_gain_loss_dollars     REAL,
        principal_gain_loss_pct         REAL,
        unit_principal_cost             REAL,
        previous_day_value              REAL,
        one_day_price_change_pct        REAL,
        one_day_value_change_dollars    REAL,
        one_day_value_change_pct        REAL,
        estimated_annual_income         REAL,
        current_yield_pct               REAL,
        dividend_instructions           TEXT,
        cap_gain_instructions           TEXT,
        initial_purchase_date           TEXT,
        is_core                         INTEGER DEFAULT 0,
        intraday                        INTEGER DEFAULT 1,
        i360_holding_id                 INTEGER,
        i360_product_id                 INTEGER,
        UNIQUE(account_id, snapped_at, i360_holding_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_i360_holdings_date ON i360_holdings(snapped_at)",
    "CREATE INDEX IF NOT EXISTS idx_i360_holdings_account ON i360_holdings(account_id)",
    # Per-account balance snapshots
    """CREATE TABLE IF NOT EXISTS i360_account_balances (
        id                    INTEGER PRIMARY KEY,
        account_id            INTEGER NOT NULL REFERENCES accounts(id),
        snapped_at            DATE NOT NULL,
        market_value          REAL,
        cash_value            REAL,
        todays_change         REAL,
        total_portfolio_value REAL,
        UNIQUE(account_id, snapped_at)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_i360_balances_date ON i360_account_balances(snapped_at)",
    # Monthly portfolio balance history (inception to present)
    """CREATE TABLE IF NOT EXISTS i360_balance_history (
        id              INTEGER PRIMARY KEY,
        balance_date    DATE NOT NULL UNIQUE,
        market_value    REAL NOT NULL,
        net_investment  REAL NOT NULL
    )""",
    # TWR performance returns with benchmarks
    """CREATE TABLE IF NOT EXISTS i360_performance (
        id               INTEGER PRIMARY KEY,
        snapped_at       DATE NOT NULL,
        time_period      TEXT NOT NULL,
        display_name     TEXT,
        portfolio_return REAL,
        benchmark_sp500  REAL,
        benchmark_bond   REAL,
        benchmark_tbill  REAL,
        account_id       INTEGER
    )""",
    # Asset allocation snapshots
    """CREATE TABLE IF NOT EXISTS i360_asset_allocation (
        id           INTEGER PRIMARY KEY,
        snapped_at   DATE NOT NULL,
        asset_name   TEXT NOT NULL,
        market_value REAL NOT NULL,
        account_id   INTEGER
    )""",
    # Period activity summary
    """CREATE TABLE IF NOT EXISTS i360_activity_summary (
        id                            INTEGER PRIMARY KEY,
        snapped_at                    DATE NOT NULL,
        start_date                    DATE NOT NULL,
        end_date                      DATE NOT NULL,
        beginning_balance             REAL,
        ending_balance                REAL,
        net_contributions_withdrawals REAL,
        positions_change_in_value     REAL,
        interest                      REAL,
        cap_gains                     REAL,
        management_fee                REAL,
        management_fees_paid          REAL,
        net_change                    REAL,
        total_gain_loss_after_fee     REAL,
        credits_12b1                  REAL,
        account_id                    INTEGER
    )""",
    # Market indices (DJI, NASDAQ, S&P500, Treasuries)
    """CREATE TABLE IF NOT EXISTS i360_market_summary (
        id                INTEGER PRIMARY KEY,
        snapped_at        DATETIME NOT NULL,
        symbol            TEXT NOT NULL,
        name              TEXT NOT NULL,
        last_trade_amount REAL,
        net_change        REAL,
        percent_change    REAL,
        UNIQUE(snapped_at, symbol)
    )""",
    # Canonical account identifier — populated per-source during account number migration
    "ALTER TABLE accounts ADD COLUMN account_number TEXT",
    "ALTER TABLE account_balances ADD COLUMN account_number TEXT",
    "ALTER TABLE transactions ADD COLUMN account_number TEXT",
    "ALTER TABLE plaid_holdings ADD COLUMN account_number TEXT",
    "ALTER TABLE plaid_investment_transactions ADD COLUMN account_number TEXT",
    "ALTER TABLE i360_holdings ADD COLUMN account_number TEXT",
    "ALTER TABLE i360_account_balances ADD COLUMN account_number TEXT",
    # Step 11: add unique indexes keyed on account_number so INSERT ON CONFLICT
    # can target account_number as the canonical correlation key. The older
    # (account_id, snapped_at) UNIQUE constraints stay in place — since
    # account_id and account_number are 1:1, both constraints fire in lockstep.
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_account_balances_acctnum_date "
    "ON account_balances(account_number, snapped_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_plaid_holdings_acctnum_sec_date "
    "ON plaid_holdings(account_number, security_id, snapped_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_i360_holdings_acctnum_date_hid "
    "ON i360_holdings(account_number, snapped_at, i360_holding_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_i360_balances_acctnum_date "
    "ON i360_account_balances(account_number, snapped_at)",
    # Per-account columns added via _migrate_i360_per_account_tables() below.
    # SQLite can't drop UNIQUE constraints from CREATE TABLE, so we recreate
    # the tables with account_id included in the UNIQUE constraint.
    # These indexes are created after table recreation (or on fresh DBs).
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_i360_perf_snap_period_acct "
    "ON i360_performance(snapped_at, time_period, COALESCE(account_id, 0))",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_i360_alloc_snap_name_acct "
    "ON i360_asset_allocation(snapped_at, asset_name, COALESCE(account_id, 0))",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_i360_activity_snap_start_acct "
    "ON i360_activity_summary(snapped_at, start_date, COALESCE(account_id, 0))",
    # ── Insperity 401K tables ────────────────────────────────────────────
    """CREATE TABLE IF NOT EXISTS insperity_sync_log (
        id              INTEGER PRIMARY KEY,
        synced_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
        status          TEXT NOT NULL,
        holdings_count  INTEGER DEFAULT 0,
        total_balance   REAL,
        duration_ms     INTEGER,
        error           TEXT,
        warnings        TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS insperity_holdings (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        fund        TEXT NOT NULL,
        balance     REAL,
        shares      REAL,
        price       REAL,
        ratio_pct   REAL,
        UNIQUE(snapped_at, fund)
    )""",
    """CREATE TABLE IF NOT EXISTS insperity_performance (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        period      TEXT NOT NULL,
        cumulative  REAL,
        annualized  REAL,
        UNIQUE(snapped_at, period)
    )""",
    """CREATE TABLE IF NOT EXISTS insperity_contributions (
        id                INTEGER PRIMARY KEY,
        snapped_at        DATE NOT NULL UNIQUE,
        pretax_pct        REAL,
        roth_pct          REAL,
        ytd_employee      REAL,
        ytd_employer      REAL,
        last_ee_amount    REAL,
        last_er_amount    REAL,
        last_ee_date      TEXT,
        last_er_date      TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS insperity_activity (
        id                 INTEGER PRIMARY KEY,
        snapped_at         DATE NOT NULL UNIQUE,
        beginning_balance  REAL,
        ending_balance     REAL,
        contributions      REAL,
        vested_balance     REAL
    )""",
    # Individual contribution/fee/rebalance transactions from activity page
    """CREATE TABLE IF NOT EXISTS insperity_transactions (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        txn_date    TEXT NOT NULL,
        description TEXT NOT NULL,
        code        TEXT,
        amount      REAL,
        shares      REAL,
        price       REAL,
        UNIQUE(snapped_at, txn_date, description, code, amount)
    )""",
    # Target contribution allocation percentages by fund
    """CREATE TABLE IF NOT EXISTS insperity_allocations (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        fund        TEXT NOT NULL,
        target_pct  REAL,
        asset_class TEXT,
        UNIQUE(snapped_at, fund)
    )""",
    """CREATE TABLE IF NOT EXISTS insperity_prices (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        fund        TEXT NOT NULL,
        asset_class TEXT,
        price       REAL,
        prior_price REAL,
        change_pct  REAL,
        UNIQUE(snapped_at, fund)
    )""",
    # Migration: add vested_balance to existing insperity_activity tables
    "ALTER TABLE insperity_activity ADD COLUMN vested_balance REAL",
    # ── Voya 401K tables (local cURL-paste sync, mirrors Insperity) ──────
    """CREATE TABLE IF NOT EXISTS voya_sync_log (
        id              INTEGER PRIMARY KEY,
        synced_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
        status          TEXT NOT NULL,
        account_count   INTEGER DEFAULT 0,
        total_balance   REAL,
        duration_ms     INTEGER,
        error           TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS voya_accounts (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        name        TEXT NOT NULL,
        plan_id     TEXT,
        balance     REAL,
        UNIQUE(snapped_at, name)
    )""",
    # Voya fund-level holdings snapshot — one row per (day, fund).
    """CREATE TABLE IF NOT EXISTS voya_holdings (
        id             INTEGER PRIMARY KEY,
        snapped_at     DATE NOT NULL,
        fund_name      TEXT NOT NULL,
        balance        REAL,
        units          REAL,
        unit_price     REAL,
        ytd_pct        REAL,
        pct_of_account REAL,
        UNIQUE(snapped_at, fund_name)
    )""",
    # Voya transaction/activity history. De-duped on the full value tuple because
    # Voya's feed returns each row twice (grouped + ungrouped overlap).
    """CREATE TABLE IF NOT EXISTS voya_transactions (
        id          INTEGER PRIMARY KEY,
        trade_date  DATE NOT NULL,
        activity    TEXT NOT NULL,
        fund_name   TEXT,
        fund_id     TEXT,
        amount      REAL,
        units       REAL,
        unit_price  REAL,
        UNIQUE(trade_date, activity, fund_id, amount, units, unit_price)
    )""",
    # Voya performance snapshot — personal rate of return + period balances.
    """CREATE TABLE IF NOT EXISTS voya_performance (
        id               INTEGER PRIMARY KEY,
        snapped_at       DATE NOT NULL,
        personal_ror_ytd REAL,
        total_balance    REAL,
        as_of            TEXT,
        balance_start    REAL,
        balance_end      REAL,
        growth           REAL,
        UNIQUE(snapped_at)
    )""",
    # Voya asset-class allocation snapshot — one row per (day, asset class).
    """CREATE TABLE IF NOT EXISTS voya_allocations (
        id           INTEGER PRIMARY KEY,
        snapped_at   DATE NOT NULL,
        asset_class  TEXT NOT NULL,
        pct          REAL,
        color        TEXT,
        UNIQUE(snapped_at, asset_class)
    )""",
    # Voya per-fund multi-timeframe returns (the owned funds), one row per (day, fund).
    """CREATE TABLE IF NOT EXISTS voya_fund_performance (
        id          INTEGER PRIMARY KEY,
        snapped_at  DATE NOT NULL,
        fund_code   TEXT NOT NULL,
        fund_name   TEXT,
        benchmark   TEXT,
        one_month   REAL,
        three_month REAL,
        ytd         REAL,
        one_year    REAL,
        three_year  REAL,
        five_year   REAL,
        ten_year    REAL,
        inception   REAL,
        UNIQUE(snapped_at, fund_code)
    )""",
    # Voya contribution rate + sources snapshot — one row per (day, source).
    """CREATE TABLE IF NOT EXISTS voya_contributions (
        id           INTEGER PRIMARY KEY,
        snapped_at   DATE NOT NULL,
        source_id    TEXT,
        name         TEXT NOT NULL,
        current_pct  REAL,
        actual_pct   REAL,
        contrib_type TEXT,
        UNIQUE(snapped_at, name)
    )""",
    # Migration: add image_url to news_articles for tile thumbnails
    "ALTER TABLE news_articles ADD COLUMN image_url TEXT",
    # User-controlled ordering of institution groups; one row per (page, institution_name)
    # so Dashboard and Accounts pages can be ordered independently. Schema upgrade
    # from the page-less version is handled by _migrate_institution_order_per_page().
    """CREATE TABLE IF NOT EXISTS institution_display_order (
        page             TEXT NOT NULL,
        institution_name TEXT NOT NULL,
        display_order    INTEGER NOT NULL,
        updated_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (page, institution_name)
    )""",
    # Real Plaid error state on an item (issue #73) so the Accounts "reconnect"
    # banner keys off the actual error (e.g. ITEM_LOGIN_REQUIRED) instead of
    # guessing from sync staleness. Set when a sync raises an item error;
    # cleared on the next successful sync. last_error_at times the transition.
    "ALTER TABLE plaid_items ADD COLUMN error_code TEXT",
    "ALTER TABLE plaid_items ADD COLUMN last_error_at DATETIME",
    # Manual-liability (mortgage) amount included in this snapshot's liabilities
    # (#9), so each history row's investable figure subtracts the mortgage of
    # that day rather than today's. NULL on rows written before the column
    # existed and not backfilled; readers fall back to the current mortgage.
    "ALTER TABLE net_worth_snapshots ADD COLUMN mortgage REAL",
    # Token cutoff in Unix seconds (#126): access tokens whose iat is not after
    # it are rejected. Set on deactivation so a later reactivation doesn't
    # revive old tokens. NULL (every existing row) means no cutoff, so adding
    # the column logs nobody out. Rerun-safe: a second ADD COLUMN fails with
    # "duplicate column name", which init_db ignores.
    "ALTER TABLE users ADD COLUMN tokens_valid_after INTEGER",
    # Any switch of a row between active and inactive, including a hand edit
    # in sqlite, sets the cutoff and revokes refresh tokens (#136). On
    # deactivation this matches DELETE /api/auth/users/{username}; on
    # reactivation it also kills a token minted by a request that raced the
    # deactivation (its iat can land a second after the first cutoff). MAX
    # keeps a cutoff the UPDATE itself set (or a later one) instead of
    # lowering it.
    # IF NOT EXISTS never replaces an existing trigger: to change either body,
    # add a DROP TRIGGER IF EXISTS before its CREATE.
    """CREATE TRIGGER IF NOT EXISTS users_active_change_cutoff
        AFTER UPDATE OF is_active ON users
        WHEN (OLD.is_active IS 1) IS NOT (NEW.is_active IS 1)
        BEGIN
            UPDATE users
               SET tokens_valid_after = MAX(COALESCE(NEW.tokens_valid_after, 0),
                                            CAST(strftime('%s', 'now') AS INTEGER))
             WHERE username = NEW.username;
            UPDATE refresh_tokens SET revoked = 1
             WHERE username = NEW.username AND revoked = 0;
        END""",
    # A refresh token inserted for a user who isn't active (a refresh racing a
    # deactivation) is born revoked, so it can't come back on reactivation (#136).
    """CREATE TRIGGER IF NOT EXISTS refresh_tokens_inactive_user
        AFTER INSERT ON refresh_tokens
        WHEN NOT EXISTS (SELECT 1 FROM users
                          WHERE username = NEW.username AND is_active = 1)
        BEGIN
            UPDATE refresh_tokens SET revoked = 1 WHERE id = NEW.id;
        END""",
    # Tokens carry only the username, so a new row for a name whose old row
    # was deleted by hand would accept the old tokens (#140). Every new row
    # gets a cutoff and that name's old refresh tokens are revoked. now - 1
    # keeps a login in the row's own creation second working; any token from
    # an earlier second is refused. MAX keeps a later cutoff the INSERT set.
    """CREATE TRIGGER IF NOT EXISTS users_insert_cutoff
        AFTER INSERT ON users
        BEGIN
            UPDATE users
               SET tokens_valid_after = MAX(COALESCE(NEW.tokens_valid_after, 0),
                                            CAST(strftime('%s', 'now') AS INTEGER) - 1)
             WHERE id = NEW.id;
            UPDATE refresh_tokens SET revoked = 1
             WHERE username = NEW.username AND revoked = 0;
        END""",
    # Same gap for a row renamed by hand onto a name with old tokens (#140).
    # The renamed user's own tokens carry the old name and are dead anyway,
    # so this fails closed at now. Refresh tokens of both names are revoked.
    """CREATE TRIGGER IF NOT EXISTS users_rename_cutoff
        AFTER UPDATE OF username ON users
        WHEN OLD.username IS NOT NEW.username
        BEGIN
            UPDATE users
               SET tokens_valid_after = MAX(COALESCE(NEW.tokens_valid_after, 0),
                                            CAST(strftime('%s', 'now') AS INTEGER))
             WHERE id = NEW.id;
            UPDATE refresh_tokens SET revoked = 1
             WHERE username IN (OLD.username, NEW.username) AND revoked = 0;
        END""",
    # Plaid's code for currencies with no ISO code, e.g. crypto (#137). Plaid
    # sets exactly one of iso_currency_code / unofficial_currency_code; rows
    # synced before this column existed have NULL here.
    "ALTER TABLE plaid_securities ADD COLUMN unofficial_currency_code TEXT",
    "ALTER TABLE plaid_holdings ADD COLUMN unofficial_currency_code TEXT",
    "ALTER TABLE plaid_investment_transactions ADD COLUMN unofficial_currency_code TEXT",
    # Access tokens revoked at logout, by jti, kept until the token's exp
    # (Unix seconds) so a restart or deploy doesn't forget them (#146).
    # revoke_token prunes rows past their exp.
    """CREATE TABLE IF NOT EXISTS revoked_tokens (
        jti        TEXT PRIMARY KEY,
        expires_at INTEGER NOT NULL
    )""",
    # Last 30-second TOTP step used to sign in, so a code works only once
    # (#165 review). NULL means none used yet.
    "ALTER TABLE users ADD COLUMN totp_last_step INTEGER",
    # History links (#181): a hidden account (Parker, Investor360) whose money
    # moved to another account (LPL through Plaid). Never changes either
    # account's data; unlinking sets unlinked_at. See api/account_links.py.
    """CREATE TABLE IF NOT EXISTS account_links (
        id                         INTEGER PRIMARY KEY,
        predecessor_account_number TEXT NOT NULL UNIQUE,
        successor_account_number   TEXT NOT NULL UNIQUE,
        method                     TEXT NOT NULL,
        linked_at                  DATETIME DEFAULT CURRENT_TIMESTAMP,
        unlinked_at                DATETIME
    )""",
    # Amounts added to a past net worth snapshot by a one-time repair (#181),
    # so a repair is applied once and can be reversed by subtracting it.
    """CREATE TABLE IF NOT EXISTS net_worth_snapshot_repairs (
        id         INTEGER PRIMARY KEY,
        snapped_at DATE NOT NULL,
        reason     TEXT NOT NULL,
        amount     REAL NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(snapped_at, reason)
    )""",
]


def _migrate_institution_order_per_page(conn):
    """One-time: upgrade institution_display_order from a single shared list
    to per-page ordering. The original schema used institution_name as the
    sole PRIMARY KEY; the new schema adds a 'page' column with composite
    PRIMARY KEY (page, institution_name).

    If the table already has the 'page' column, this is a no-op. Otherwise,
    existing rows (if any) are copied into the 'dashboard' page, and a new
    'accounts' page starts empty so users can drag it independently.
    """
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(institution_display_order)").fetchall()]
    if not cols or "page" in cols:
        return  # fresh DB or already migrated

    # Snapshot existing rows from the old schema
    old_rows = conn.execute(
        "SELECT institution_name, display_order FROM institution_display_order"
    ).fetchall()

    conn.execute("ALTER TABLE institution_display_order RENAME TO _institution_display_order_old")
    conn.execute("""
        CREATE TABLE institution_display_order (
            page             TEXT NOT NULL,
            institution_name TEXT NOT NULL,
            display_order    INTEGER NOT NULL,
            updated_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (page, institution_name)
        )
    """)
    for r in old_rows:
        conn.execute(
            "INSERT INTO institution_display_order (page, institution_name, display_order) "
            "VALUES ('dashboard', ?, ?)",
            (r["institution_name"], r["display_order"]),
        )
    conn.execute("DROP TABLE _institution_display_order_old")


def _migrate_i360_per_account_tables(conn):
    """Recreate i360 tables so old UNIQUE constraints include account_id.

    The original CREATE TABLE had e.g. UNIQUE(snapped_at, time_period) without
    account_id. SQLite cannot drop autoindexes from CREATE TABLE constraints, so
    INSERT OR REPLACE overwrote portfolio-wide rows with per-account data.

    Fix: recreate tables without inline UNIQUE, then the named indexes from
    MIGRATIONS (ux_i360_perf_snap_period_acct etc.) become the sole constraint.
    """
    # Only needed if the old autoindex still exists
    autoindexes = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' "
        "AND name LIKE 'sqlite_autoindex_i360_performance%'"
    ).fetchall()]
    if not autoindexes:
        # Fresh DB or already migrated — ensure account_id column exists
        for tbl in ("i360_performance", "i360_asset_allocation", "i360_activity_summary"):
            cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
            if "account_id" not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN account_id INTEGER")
        return

    # ── Recreate i360_performance ─────────────────────────────────────────
    conn.execute("""CREATE TABLE _i360_performance_new (
        id INTEGER PRIMARY KEY, snapped_at DATE NOT NULL, time_period TEXT NOT NULL,
        display_name TEXT, portfolio_return REAL, benchmark_sp500 REAL,
        benchmark_bond REAL, benchmark_tbill REAL, account_id INTEGER
    )""")
    conn.execute("""INSERT OR IGNORE INTO _i360_performance_new
        (id, snapped_at, time_period, display_name, portfolio_return,
         benchmark_sp500, benchmark_bond, benchmark_tbill, account_id)
        SELECT id, snapped_at, time_period, display_name, portfolio_return,
               benchmark_sp500, benchmark_bond, benchmark_tbill, account_id
        FROM i360_performance""")
    conn.execute("DROP TABLE i360_performance")
    conn.execute("ALTER TABLE _i360_performance_new RENAME TO i360_performance")

    # ── Recreate i360_asset_allocation ────────────────────────────────────
    conn.execute("""CREATE TABLE _i360_asset_allocation_new (
        id INTEGER PRIMARY KEY, snapped_at DATE NOT NULL, asset_name TEXT NOT NULL,
        market_value REAL NOT NULL, account_id INTEGER
    )""")
    conn.execute("""INSERT OR IGNORE INTO _i360_asset_allocation_new
        (id, snapped_at, asset_name, market_value, account_id)
        SELECT id, snapped_at, asset_name, market_value, account_id
        FROM i360_asset_allocation""")
    conn.execute("DROP TABLE i360_asset_allocation")
    conn.execute("ALTER TABLE _i360_asset_allocation_new RENAME TO i360_asset_allocation")

    # ── Recreate i360_activity_summary ────────────────────────────────────
    conn.execute("""CREATE TABLE _i360_activity_summary_new (
        id INTEGER PRIMARY KEY, snapped_at DATE NOT NULL, start_date DATE NOT NULL,
        end_date DATE NOT NULL, beginning_balance REAL, ending_balance REAL,
        net_contributions_withdrawals REAL, positions_change_in_value REAL,
        interest REAL, cap_gains REAL, management_fee REAL, management_fees_paid REAL,
        net_change REAL, total_gain_loss_after_fee REAL, credits_12b1 REAL,
        account_id INTEGER
    )""")
    conn.execute("""INSERT OR IGNORE INTO _i360_activity_summary_new
        (id, snapped_at, start_date, end_date, beginning_balance, ending_balance,
         net_contributions_withdrawals, positions_change_in_value,
         interest, cap_gains, management_fee, management_fees_paid,
         net_change, total_gain_loss_after_fee, credits_12b1, account_id)
        SELECT id, snapped_at, start_date, end_date, beginning_balance, ending_balance,
               net_contributions_withdrawals, positions_change_in_value,
               interest, cap_gains, management_fee, management_fees_paid,
               net_change, total_gain_loss_after_fee, credits_12b1, account_id
        FROM i360_activity_summary""")
    conn.execute("DROP TABLE i360_activity_summary")
    conn.execute("ALTER TABLE _i360_activity_summary_new RENAME TO i360_activity_summary")

    # Named indexes from MIGRATIONS will be created after this runs
    logger.info("Recreated i360 tables with per-account UNIQUE constraints")


def _migrate_encrypt_totp_secrets(conn):
    """One-time migration: encrypt any plaintext TOTP secrets with Fernet.

    Plaintext base32 secrets are ~32 chars; Fernet ciphertexts are ~120+ chars.
    Only rows with short values (< 80 chars) are migrated to avoid double-encrypting.
    """
    from api.encryption import encrypt
    rows = conn.execute(
        "SELECT id, totp_secret, totp_pending_secret FROM users"
    ).fetchall()
    for row in rows:
        uid = row["id"]
        updates = {}
        if row["totp_secret"] and len(row["totp_secret"]) < 80:
            updates["totp_secret"] = encrypt(row["totp_secret"])
        if row["totp_pending_secret"] and len(row["totp_pending_secret"]) < 80:
            updates["totp_pending_secret"] = encrypt(row["totp_pending_secret"])
        if updates:
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE users SET {cols} WHERE id = ?", (*updates.values(), uid))


def _migrate_coinbase_account_numbers(conn):
    """Populate account_number for Coinbase accounts and backfill account_balances.

    Sets accounts.account_number = 'coinbase' + subtype (e.g. 'coinbaseBTC')
    and copies that to all existing account_balances rows for those accounts.
    Idempotent — skips rows that already have account_number set.
    """
    # Populate accounts.account_number for coinbase source
    conn.execute("""
        UPDATE accounts SET account_number = 'coinbase' || subtype
        WHERE source = 'coinbase' AND (account_number IS NULL OR account_number = '')
    """)
    # Backfill account_balances.account_number from the accounts table
    conn.execute("""
        UPDATE account_balances SET account_number = (
            SELECT a.account_number FROM accounts a WHERE a.id = account_balances.account_id
        )
        WHERE account_id IN (SELECT id FROM accounts WHERE source = 'coinbase')
          AND (account_number IS NULL OR account_number = '')
    """)


def _migrate_plaid_account_numbers(conn):
    """Populate account_number for Plaid accounts and backfill related tables.

    Sets accounts.account_number = plaid_account_id (UUID) for Plaid source,
    then copies that to all existing rows in account_balances, transactions,
    plaid_holdings, and plaid_investment_transactions.
    Idempotent — skips rows that already have account_number set.
    """
    # Populate accounts.account_number for plaid source
    conn.execute("""
        UPDATE accounts SET account_number = plaid_account_id
        WHERE source = 'plaid' AND (account_number IS NULL OR account_number = '')
    """)
    # Backfill account_number on all related tables from accounts
    for table in ("account_balances", "transactions", "plaid_holdings",
                  "plaid_investment_transactions"):
        conn.execute(f"""
            UPDATE {table} SET account_number = (
                SELECT a.account_number FROM accounts a WHERE a.id = {table}.account_id
            )
            WHERE account_id IN (SELECT id FROM accounts WHERE source = 'plaid')
              AND (account_number IS NULL OR account_number = '')
        """)


def _migrate_i360_account_numbers(conn):
    """Populate account_number for I360/Parker accounts.

    1. Sets accounts.account_number from i360_account_map.account_number
    2. Backfills account_number on account_balances, i360_holdings, i360_account_balances
    Idempotent — only fills rows whose account_number is still empty.
    """
    # Step 1: Populate accounts.account_number from i360_account_map
    conn.execute("""
        UPDATE accounts SET account_number = (
            SELECT m.account_number FROM i360_account_map m
            WHERE m.account_id = accounts.id
        )
        WHERE source = 'investor360'
          AND (account_number IS NULL OR account_number = '')
          AND id IN (SELECT account_id FROM i360_account_map)
    """)

    # Step 2: Backfill account_number on related tables
    for table in ("account_balances", "i360_holdings", "i360_account_balances"):
        conn.execute(f"""
            UPDATE {table} SET account_number = (
                SELECT a.account_number FROM accounts a WHERE a.id = {table}.account_id
            )
            WHERE account_id IN (SELECT id FROM accounts WHERE source = 'investor360')
              AND (account_number IS NULL OR account_number = '')
        """)


def _migrate_manual_entry_account_numbers(conn):
    """Set account_number on car, home, and credit score manual entries.

    These are singleton entries with no real account number — we assign
    synthetic identifiers for consistency and snapshot correlation.
    Also fixes NULL account_number on existing home snapshot.
    Idempotent — skips rows that already have account_number set.
    """
    updates = [
        ("car_value", "vehicle_2025_kia_carnival"),
        ("home_value", "home_16623"),
        ("credit_score", "credit_experian"),
    ]
    for category, acct_num in updates:
        conn.execute(
            "UPDATE manual_entries SET account_number = ? "
            "WHERE category = ? AND (account_number IS NULL OR account_number = '')",
            (acct_num, category),
        )
    # Fix existing home snapshot with NULL account_number
    conn.execute(
        "UPDATE manual_entry_snapshots SET account_number = 'home_16623' "
        "WHERE category = 'home_value' "
        "AND (account_number IS NULL OR account_number = '')"
    )


def _rekey_manual_snapshots(conn, old_acct, new_acct, new_name):
    """Re-point manual_entry_snapshots from old_acct onto new_acct/new_name.

    Drops any old_acct snapshot that would collide with an *already-existing*
    snapshot on the UNIQUE(name, snapped_at) key (the canonical row's snapshot
    for that date wins). The old_acct's own rows are excluded from the collision
    set so the history being migrated is preserved. No-op if either account
    number is missing or unchanged.
    """
    if not old_acct or not new_acct or old_acct == new_acct:
        return
    conn.execute(
        """DELETE FROM manual_entry_snapshots
           WHERE account_number = ?
             AND snapped_at IN (
                 SELECT snapped_at FROM manual_entry_snapshots
                 WHERE name = ? AND (account_number IS NULL OR account_number <> ?)
             )""",
        (old_acct, new_name, old_acct),
    )
    conn.execute(
        "UPDATE manual_entry_snapshots SET account_number = ?, name = ? WHERE account_number = ?",
        (new_acct, new_name, old_acct),
    )


def _migrate_deactivate_voya_plaid(conn):
    """Deactivate the dead Voya Plaid accounts so Voya is sourced solely from the
    local cURL-paste sync (manual_entries VOYA401K) — not double-counted (#51).

    Voya's Plaid item expired (ITEM_LOGIN_REQUIRED, 2026-04-17) and the item row
    was removed, but its accounts were left is_active=1. The net worth snapshot
    therefore kept counting their last-known stale balances. Once Voya is also
    synced locally into a manual_entries row, the same money is counted twice.

    Flips is_active=0 on every Plaid-sourced Voya account. NON-destructive: the
    accounts, their account_balances history, holdings, transactions, and all
    past net_worth_snapshots are preserved — the rows simply stop contributing
    to future snapshots and drop out of the active accounts list. Idempotent —
    a no-op once they are all deactivated.
    """
    cur = conn.execute(
        "UPDATE accounts SET is_active = 0 "
        "WHERE source = 'plaid' AND is_active = 1 "
        "AND institution_name LIKE '%Voya%'"
    )
    if cur.rowcount:
        logger.info(
            "Deactivated %d dead Voya Plaid account(s); Voya now sourced from local sync",
            cur.rowcount,
        )


def _migrate_hide_investor360_accounts(conn):
    """Hide the Parker (Commonwealth/NFS) Investor360 accounts (#179).

    Parker moved to LPL Financial, which syncs through Plaid. The Investor360
    data stopped on 2026-11-03 and the same money now shows on the LPL
    accounts, so the old accounts would be counted twice.

    Flips is_active=0 on every source='investor360' account, the same
    "kept but not shown or counted" state used for disconnected Plaid accounts.
    NON-destructive: the accounts, their account_balances history, every i360_*
    table and all past net_worth_snapshots are kept. Idempotent: a no-op once
    they are all inactive.
    """
    cur = conn.execute(
        "UPDATE accounts SET is_active = 0 WHERE source = 'investor360' AND is_active = 1"
    )
    if cur.rowcount:
        logger.info("Hid %d Investor360 (Parker) account(s); Parker now syncs from LPL via Plaid",
                    cur.rowcount)


def _migrate_voya_real_account_number(conn):
    """Move Voya 401k onto its real account number (861956) and stitch the
    Plaid-era balance history into the local-sync entry so the Accounts page
    shows ONE continuous series, queried by account_number ordered by date (#53).

    Why: Voya was given a synthetic account_number 'VOYA401K' (#51). That '401K'
    suffix collided with Insperity's '105001401K' through the LIKE '%<last4>'
    fallback in the manual-entry history endpoint, cross-contaminating both
    charts. Worse, the Plaid-era history was stranded in account_balances under
    the deactivated Voya Plaid accounts (#52), in a different table than the Voya
    card reads. Using the real plan number 861956 shares no suffix with Insperity,
    so exact matching just works and the two are fully decoupled.

    Steps (all idempotent):
      1. Re-key the manual_entries row + its manual_entry_snapshots from
         'VOYA401K' to '861956'.
      2. Backfill the deactivated Voya Plaid account_balances (summed per day)
         into manual_entry_snapshots under 861956, de-duped on UNIQUE(name,
         snapped_at) so existing local-sync points always win.

    Net-worth neutral: only the manual entry's account_number and the
    manual_entry_snapshots history are touched. The entry's value, the active
    accounts, and net_worth_snapshots are never modified — this adds historical
    per-account points only.
    """
    OLD, NEW = "VOYA401K", "861956"
    # 1. Re-key the current entry + its accumulated snapshot history.
    conn.execute(
        "UPDATE manual_entries SET account_number = ? WHERE account_number = ?",
        (NEW, OLD),
    )
    conn.execute(
        "UPDATE manual_entry_snapshots SET account_number = ? WHERE account_number = ?",
        (NEW, OLD),
    )
    entry = conn.execute(
        "SELECT name FROM manual_entries WHERE account_number = ?", (NEW,)
    ).fetchone()
    if not entry:
        return  # No Voya entry yet — nothing to stitch history onto.
    name = entry["name"]
    # 2. Backfill the Plaid-era history, summed across the deactivated Voya
    #    accounts so the line is the true historical TOTAL (matches how the
    #    local-sync entry stores the aggregate balance).
    rows = conn.execute(
        """SELECT b.snapped_at AS snapped_at, SUM(b.current) AS total
           FROM account_balances b
           JOIN accounts a ON a.account_number = b.account_number
           WHERE a.source = 'plaid' AND a.is_active = 0
             AND a.institution_name LIKE '%Voya%'
             AND b.current IS NOT NULL
           GROUP BY b.snapped_at"""
    ).fetchall()
    inserted = 0
    for r in rows:
        cur = conn.execute(
            """INSERT INTO manual_entry_snapshots
                   (name, account_number, category, value, snapped_at)
               VALUES (?, ?, 'invested', ?, ?)
               ON CONFLICT(name, snapped_at) DO NOTHING""",
            (name, NEW, r["total"], r["snapped_at"]),
        )
        inserted += cur.rowcount
    if inserted:
        logger.info("Voya: backfilled %d Plaid-era history point(s) under 861956", inserted)


def _migrate_backfill_insperity_snapshots(conn):
    """Backfill manual_entry_snapshots for Insperity 401K from insperity_holdings (#61).

    The Insperity sync recorded its weekly balance history only in
    insperity_holdings (the `balance` column), never in manual_entry_snapshots —
    unlike Voya, whose sync writes both. The per-account Performance chart reads
    manual_entry_snapshots via getManualEntryHistory, so every weekly Insperity
    sync was invisible there and the chart showed a single stray point. The data
    was never lost; it lived in insperity_holdings the whole time.

    This copies one summed point per day from insperity_holdings into
    manual_entry_snapshots under the Insperity account_number, de-duped on
    UNIQUE(name, snapped_at) so any pre-existing snapshot wins. Idempotent:
    a no-op once every holdings day already has a snapshot.

    Net-worth neutral — only per-account history points are added; the entry's
    value, active accounts, and net_worth_snapshots are untouched.
    """
    ACCT = "105001401K"
    entry = conn.execute(
        "SELECT name FROM manual_entries WHERE account_number = ?", (ACCT,)
    ).fetchone()
    if not entry:
        return  # No Insperity entry yet — nothing to backfill onto.
    name = entry["name"]
    rows = conn.execute(
        """SELECT snapped_at AS snapped_at, SUM(balance) AS total
           FROM insperity_holdings
           WHERE balance IS NOT NULL
           GROUP BY snapped_at"""
    ).fetchall()
    inserted = 0
    for r in rows:
        cur = conn.execute(
            """INSERT INTO manual_entry_snapshots
                   (name, account_number, category, value, snapped_at)
               VALUES (?, ?, 'invested', ?, ?)
               ON CONFLICT(name, snapped_at) DO NOTHING""",
            # str(): insperity_holdings.snapped_at is a DATE column, so under
            # PARSE_DECLTYPES it reads back as a date object — coerce to the
            # "YYYY-MM-DD" text form the snapshot table stores everywhere else.
            (name, ACCT, r["total"], str(r["snapped_at"])),
        )
        inserted += cur.rowcount
    if inserted:
        logger.info(
            "Insperity: backfilled %d holdings day(s) into manual_entry_snapshots",
            inserted,
        )


# Orphaned manual_entry_snapshots account numbers -> the entry's real number
# (#9). Exact literals only: a home row stored under a truncated number and an
# Optum HSA row stored with an extra digit.
_ORPHAN_SNAPSHOT_REKEYS = (
    ("16623S17THDRPHOENIXAZ85045", "16623S17THDRPHOENIXAZ850456"),
    ("4309414404", "430941440"),
)


def _migrate_rekey_orphan_manual_snapshots(conn):
    """Re-attach the orphaned history rows listed in _ORPHAN_SNAPSHOT_REKEYS.

    Each old account_number's rows move onto the manual entry that owns the new
    account_number (its name too), via _rekey_manual_snapshots, which drops an
    old row only if the entry already has a snapshot that day. Skipped when no
    entry has the new number. Idempotent: once moved, no rows carry the old
    number.
    """
    for old_acct, new_acct in _ORPHAN_SNAPSHOT_REKEYS:
        entry = conn.execute(
            "SELECT name FROM manual_entries WHERE account_number = ?", (new_acct,)
        ).fetchone()
        if not entry:
            continue
        moved = conn.execute(
            "SELECT COUNT(*) FROM manual_entry_snapshots WHERE account_number = ?",
            (old_acct,),
        ).fetchone()[0]
        if not moved:
            continue
        _rekey_manual_snapshots(conn, old_acct, new_acct, entry["name"])
        logger.info(
            "Re-keyed %d orphaned snapshot row(s) %s -> %s", moved, old_acct, new_acct
        )


def _migrate_seed_manual_entry_snapshots(conn):
    """Give manual entries that have no history a first snapshot (#20 via #9).

    Every manual_entries row with an account_number and zero
    manual_entry_snapshots rows under that exact account_number gets one row
    holding its current value, dated its entered_at (the date the value was
    recorded, not today). ON CONFLICT DO NOTHING keeps any existing
    (name, snapped_at) row. Entries without an account_number are skipped and
    logged, since history is keyed by account_number. Idempotent: once seeded,
    the entry has a snapshot and is no longer selected.
    """
    unkeyed = conn.execute(
        "SELECT name FROM manual_entries WHERE account_number IS NULL OR account_number = ''"
    ).fetchall()
    if unkeyed:
        logger.info(
            "Manual snapshot seed: skipped %d entr(ies) without an account_number: %s",
            len(unkeyed), ", ".join(r["name"] for r in unkeyed),
        )
    cur = conn.execute(
        """INSERT INTO manual_entry_snapshots
               (name, account_number, category, value, snapped_at)
           SELECT m.name, m.account_number, m.category, m.value,
                  COALESCE(date(m.entered_at), m.entered_at)
           FROM manual_entries m
           WHERE m.account_number IS NOT NULL AND m.account_number <> ''
             AND NOT EXISTS (
                 SELECT 1 FROM manual_entry_snapshots s
                 WHERE s.account_number = m.account_number
             )
           ON CONFLICT(name, snapped_at) DO NOTHING"""
    )
    if cur.rowcount:
        logger.info("Manual snapshot seed: created %d first snapshot(s)", cur.rowcount)


def _migrate_backfill_nw_mortgage(conn):
    """Backfill net_worth_snapshots.mortgage for rows written before #9.

    For each row with mortgage IS NULL, the mortgage as of that date is the sum,
    over every account_number that has other_liability snapshot history, of
    ABS(value) of that account's latest manual_entry_snapshots row on or before
    the row's date (ABS because PDF imports stored the mortgage negative). Exact
    account_number matching only. A row with no snapshot on or before its date
    stays NULL and the net worth endpoints fall back to the current mortgage.

    One SQL UPDATE, so dates are compared by SQLite and never handled in Python.
    Idempotent: only NULL rows are touched, and a stored value is never
    overwritten.
    """
    def _filled() -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM net_worth_snapshots WHERE mortgage IS NOT NULL"
        ).fetchone()[0]

    before = _filled()
    conn.execute(
        """UPDATE net_worth_snapshots
           SET mortgage = (
               SELECT SUM(ABS(s.value))
               FROM (SELECT DISTINCT account_number AS acct
                     FROM manual_entry_snapshots
                     WHERE category = 'other_liability'
                       AND account_number IS NOT NULL AND account_number <> '') l
               JOIN manual_entry_snapshots s ON s.id = (
                   SELECT s2.id FROM manual_entry_snapshots s2
                   WHERE s2.account_number = l.acct
                     AND date(s2.snapped_at) <= date(net_worth_snapshots.snapped_at)
                   ORDER BY date(s2.snapped_at) DESC, s2.id DESC
                   LIMIT 1
               )
           )
           WHERE mortgage IS NULL"""
    )
    backfilled = _filled() - before
    if backfilled:
        logger.info("Net worth mortgage backfill: set mortgage on %d row(s)", backfilled)


def init_db():
    with get_db() as conn:
        conn.executescript(SCHEMA)
        # Recreate i360 tables BEFORE migrations loop — the loop creates
        # named UNIQUE indexes that must target the recreated tables.
        try:
            _migrate_i360_per_account_tables(conn)
        except Exception as exc:
            logger.warning("I360 per-account table migration failed: %s", exc)
        # Upgrade institution_display_order to per-page schema BEFORE migrations
        # loop, because the loop's CREATE TABLE IF NOT EXISTS would otherwise
        # silently skip the schema change.
        try:
            _migrate_institution_order_per_page(conn)
        except Exception as exc:
            logger.warning("institution_display_order migration failed: %s", exc)
        # Run migrations silently (ignore if column/table already exists)
        _expected_msg_fragments = (
            "duplicate column name",
            "already exists",
            "table already exists",
            "no such column",
        )
        for migration in MIGRATIONS:
            try:
                conn.execute(migration)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if not any(frag in msg for frag in _expected_msg_fragments):
                    logger.warning("Unexpected migration error: %s | SQL: %.120s", exc, migration)
        # Every authenticated request reads users.tokens_valid_after (#126), so
        # starting without it would 500 every call while /api/health passes.
        # Fail startup instead, so the deploy health check catches it.
        user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "tokens_valid_after" not in user_cols:
            raise RuntimeError("users.tokens_valid_after migration did not apply")
        # verify_totp_code writes it on every 2FA login.
        if "totp_last_step" not in user_cols:
            raise RuntimeError("users.totp_last_step migration did not apply")
        # The #136 and #140 triggers keep hand edits (deactivation, a deleted
        # and recreated or renamed user) from reviving tokens; refuse to start
        # without them, the same as the column above.
        triggers = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()}
        for name in ("users_active_change_cutoff", "refresh_tokens_inactive_user",
                     "users_insert_cutoff", "users_rename_cutoff"):
            if name not in triggers:
                raise RuntimeError(f"trigger {name} migration did not apply")
        # Every authenticated request checks revoked_tokens (#146); without it
        # every call would 500 while /api/health passes.
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'revoked_tokens'"
        ).fetchone():
            raise RuntimeError("revoked_tokens migration did not apply")
        # One-time: encrypt any plaintext TOTP secrets still in the DB
        try:
            _migrate_encrypt_totp_secrets(conn)
        except Exception as exc:
            logger.warning("TOTP encryption migration failed: %s", exc)
        # Populate account_number for Coinbase accounts + backfill account_balances
        try:
            _migrate_coinbase_account_numbers(conn)
        except Exception as exc:
            logger.warning("Coinbase account_number migration failed: %s", exc)
        # Populate account_number for Plaid accounts + backfill all related tables
        try:
            _migrate_plaid_account_numbers(conn)
        except Exception as exc:
            logger.warning("Plaid account_number migration failed: %s", exc)
        # Populate account_number for I360 accounts
        try:
            _migrate_i360_account_numbers(conn)
        except Exception as exc:
            logger.warning("I360 account_number migration failed: %s", exc)
        # Set account_number on car/home/credit manual entries
        try:
            _migrate_manual_entry_account_numbers(conn)
        except Exception as exc:
            logger.warning("Manual entry account_number migration failed: %s", exc)
        # Deactivate dead Voya Plaid accounts — Voya is sourced solely from the
        # local sync now, so the orphaned Plaid rows would double-count net worth.
        try:
            _migrate_deactivate_voya_plaid(conn)
        except Exception as exc:
            logger.warning("Voya Plaid deactivation migration failed: %s", exc)
        # Move Voya onto its real account number (861956) and stitch the Plaid-era
        # balance history into the local-sync entry so the Accounts page chart is
        # continuous. Runs AFTER deactivation so the source accounts are is_active=0.
        try:
            _migrate_voya_real_account_number(conn)
        except Exception as exc:
            logger.warning("Voya real account-number migration failed: %s", exc)
        # Hide the Investor360 (Parker) accounts now that Parker syncs from LPL
        # through Plaid; history is kept (#179).
        try:
            _migrate_hide_investor360_accounts(conn)
        except Exception as exc:
            logger.warning("Investor360 hide migration failed: %s", exc)
        # Link each hidden Parker account to the LPL account it moved to, then
        # fix the 2026-11-24 snapshot that counted neither (#181).
        try:
            from api.account_links import auto_link_accounts, repair_cutover_snapshots
            auto_link_accounts(conn)
            repair_cutover_snapshots(conn)
        except Exception as exc:
            logger.warning("Account history link migration failed: %s", exc)
        # Backfill Insperity per-account balance history from insperity_holdings
        # into manual_entry_snapshots — the sync only ever wrote the holdings
        # table, so the Performance chart (which reads snapshots) looked empty.
        try:
            _migrate_backfill_insperity_snapshots(conn)
        except Exception as exc:
            logger.warning("Insperity snapshot backfill migration failed: %s", exc)
        # Re-attach two orphaned history rows stored under mistyped numbers (#9).
        try:
            _migrate_rekey_orphan_manual_snapshots(conn)
        except Exception as exc:
            logger.warning("Orphan manual snapshot re-key migration failed: %s", exc)
        # First history point for manual entries that have none (#20 via #9).
        try:
            _migrate_seed_manual_entry_snapshots(conn)
        except Exception as exc:
            logger.warning("Manual entry snapshot seed migration failed: %s", exc)
        # Store the as-of-date mortgage on net worth rows written before the
        # mortgage column existed (#9), so history nets out that day's mortgage.
        try:
            _migrate_backfill_nw_mortgage(conn)
        except Exception as exc:
            logger.warning("Net worth mortgage backfill migration failed: %s", exc)
        # _migrate_i360_per_account_tables runs before MIGRATIONS loop (above)


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
