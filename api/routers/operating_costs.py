"""Operating costs: what the household pays each month to run its projects (#183).

One shared list for every admin user; the rows are seeded once for the household.
"""
import calendar
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.anthropic_costs import SOURCE as ANTHROPIC_SOURCE, admin_key_configured, month_key
from api.database import get_db
from api.dependencies import admin_required

router = APIRouter(prefix="/api/operating-costs", tags=["operating-costs"])

Category = Literal["hosting", "api", "domain", "subscription", "backup"]
Cycle = Literal["monthly", "yearly", "one_time", "usage"]
Source = Literal["manual", "estimate", "auto_anthropic", "estimate_plaid"]
HandSource = Literal["manual", "estimate"]
AUTO_SOURCES = ("auto_anthropic", "estimate_plaid")

UPCOMING_DAYS = 30
SEED_SCOPE = "household"
STALE_AFTER = timedelta(days=2)
SPIKE_RATIO = 1.25

# (service, project, category, amount, cycle, source, notes, end_date). Amounts come
# from the projects' own docs; None means "needs your amount" and the note says what to enter.
_V, _A, _C, _M = "Vaultic", "All projects", "crypto-alpha", "Campaign Matcher"
SEED_ROWS = [
    ("Oracle Cloud A1 server", _V, "hosting", 0, "monthly", "manual", "Always-free tier", None),
    ("Cloudflare R2 (Litestream backups)", _V, "backup", 0, "monthly", "manual", "Free tier expected", None),
    ("vaulticsage.com domain", _V, "domain", None, "yearly", "estimate",
     "README estimates about $1/mo. Enter the yearly price and renewal date.", None),
    ("Plaid", _V, "api", None, "monthly", "estimate_plaid",
     "Enter the per-institution monthly price from your Plaid invoice; the count comes from your connected banks.", None),
    ("Tavily (news feed)", _V, "api", 0, "monthly", "manual", "Free plan, 1,000 searches a month.", None),
    ("Anthropic API", _A, "api", None, "usage", "auto_anthropic",
     "Pulls month-to-date automatically once ANTHROPIC_ADMIN_API_KEY is set. "
     "Repo docs estimate Vaultic $0–3 and crypto-alpha $1–2 a month.", None),
    ("Claude subscription", _A, "subscription", None, "monthly", "manual",
     "Your Claude plan. Enter the monthly price.", None),
    ("GitHub", _A, "subscription", None, "monthly", "manual",
     "Enter your plan price, or 0 if free.", None),
    ("Tailscale", _A, "subscription", None, "monthly", "manual",
     "Used by KitchenCart. Enter 0 if you're on the free Personal plan.", None),
    ("AWS Lightsail 2 GB server", _C, "hosting", 12.00, "monthly", "manual", None, None),
    ("getneonsignals.com domain (Cloudflare)", _C, "domain", 10.46, "yearly", "manual",
     "Enter the renewal date.", None),
    ("Helius RPC Developer plan", _C, "api", 49.00, "monthly", "manual",
     "Cancelled Nov 13; paid access ends Dec 7, then free.", "2026-12-07"),
    ("Alchemy RPC", _C, "api", 0, "monthly", "manual", "Free tier.", None),
    ("Jupiter Tokens API", _C, "api", 0, "monthly", "manual",
     "Free tier. Confirm the $25/mo Developer plan was cancelled.", None),
    ("OpenAI API", _C, "api", None, "usage", "estimate",
     "Project notes estimate about $0.50 a month.", None),
    ("Birdeye API", _C, "api", None, "monthly", "manual",
     "Plan not written down. Enter the price, or 0.", None),
    ("PumpPortal account-trade stream", _C, "api", None, "usage", "manual",
     "0.01 SOL per 10,000 events, only when the stream is on.", None),
    ("X (@GetNeonSignals) Premium", _C, "subscription", None, "monthly", "manual",
     "Project notes say Premium was skipped. Enter the price if you subscribed, or 0.", None),
    ("Market (product data)", _M, "subscription", None, "monthly", "manual",
     "Subscription price isn't in the repo. Enter it.", None),
    ("Chrome Web Store developer account", _M, "subscription", 5.00, "one_time", "manual",
     "One-time fee, not in the monthly total.", None),
]


class CostCreate(BaseModel):
    service: str = Field(min_length=1, max_length=120)
    project: str = Field(min_length=1, max_length=80)
    category: Category
    amount: float | None = Field(default=None, ge=0, le=1_000_000)
    cycle: Cycle
    start_date: date | None = None
    end_date: date | None = None
    renewal_date: date | None = None
    source: HandSource = "manual"
    notes: str | None = Field(default=None, max_length=500)


class CostUpdate(BaseModel):
    service: str | None = Field(default=None, min_length=1, max_length=120)
    project: str | None = Field(default=None, min_length=1, max_length=80)
    category: Category | None = None
    amount: float | None = Field(default=None, ge=0, le=1_000_000)
    cycle: Cycle | None = None
    start_date: date | None = None
    end_date: date | None = None
    renewal_date: date | None = None
    source: Source | None = None
    notes: str | None = Field(default=None, max_length=500)


def compute_row(row: dict, today: date, usage: dict[str, float], plaid_items: int,
                anthropic_configured: bool) -> dict:
    """The row's monthly figure and status. Pure: today and the feeds are passed in.

    status: ended / scheduled (outside its dates), unknown (no amount yet),
    one_time (not a monthly cost) or active (counts in the total).
    """
    amount = row["amount"]
    cycle = row["cycle"]
    if row["source"] == "estimate_plaid":
        amount = None if amount is None else amount * plaid_items
        cycle = "monthly"
    elif row["source"] == "auto_anthropic" and anthropic_configured:
        auto = usage.get(month_key(today))
        if auto is not None:
            amount = auto
    monthly = None
    if amount is not None:
        monthly = amount / 12 if cycle == "yearly" else amount
    if row["end_date"] and row["end_date"] < today.isoformat():
        status = "ended"
    elif row["start_date"] and row["start_date"] > today.isoformat():
        status = "scheduled"
    elif amount is None:
        status = "unknown"
    elif cycle == "one_time":
        status = "one_time"
    else:
        status = "active"
    return {"monthly_amount": None if status == "one_time" else monthly, "status": status,
            "display_amount": amount}


def _add_months(anchor: date, months: int) -> date:
    """The anchor's day in the month `months` later, clamped (Jan 31 + 1 month = Feb 28 or 29)."""
    index = anchor.year * 12 + anchor.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(anchor.day, calendar.monthrange(year, month + 1)[1]))


def next_renewal(row: dict, today: date) -> str | None:
    """The row's next renewal date, or None.

    A date that has passed rolls forward from the original day: by whole years on a
    yearly row (Feb 29 falls on Feb 28 in non-leap years) and by whole months on a
    monthly row. One-time and usage rows have no recurring renewal, so a past date is
    None. A renewal after the row's end date is None on every path.
    """
    when = row["renewal_date"]
    if not when:
        return None
    anchor = date.fromisoformat(when)
    if anchor < today:
        step = {"yearly": 12, "monthly": 1}.get(row["cycle"])
        if step is None:
            return None
        count = ((today.year - anchor.year) * 12 + today.month - anchor.month) // step * step
        candidate = _add_months(anchor, count)
        if candidate < today:
            candidate = _add_months(anchor, count + step)
        anchor = candidate
    if row["end_date"] and anchor.isoformat() > row["end_date"]:
        return None
    return anchor.isoformat()


def upcoming_changes(rows: list[dict], today: date, days: int = UPCOMING_DAYS) -> list[dict]:
    """Renewals, end dates and future start dates within the next `days` days, soonest first.

    A start date counts only once it is after today: seed rows start today.
    """
    first, last = today.isoformat(), (today + timedelta(days=days)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    items = []
    for row in rows:
        for when, kind, floor in ((next_renewal(row, today), "renewal", first),
                                  (row["end_date"], "ends", first),
                                  (row["start_date"], "starts", tomorrow)):
            if when and floor <= when <= last:
                items.append({"id": row["id"], "service": row["service"], "project": row["project"],
                              "date": when, "kind": kind})
    return sorted(items, key=lambda i: (i["date"], i["service"]))


def build_summary(rows: list[dict], today: date, usage: dict[str, float], plaid_items: int,
                  anthropic_configured: bool) -> dict:
    """Rows with their computed fields, the monthly total, the unknown count and upcoming changes."""
    out = [{**row, **compute_row(row, today, usage, plaid_items, anthropic_configured),
            "next_renewal": next_renewal(row, today)} for row in rows]
    total = sum(r["monthly_amount"] for r in out if r["status"] == "active")
    return {
        "rows": out,
        "total_monthly": round(total, 2),
        "unknown_count": sum(1 for r in out if r["status"] == "unknown"),
        "upcoming": upcoming_changes(out, today),
    }


def _seed_if_needed(conn, today: date) -> None:
    if conn.execute("SELECT 1 FROM operating_costs_seeded WHERE scope = ?", (SEED_SCOPE,)).fetchone():
        return
    claimed = conn.execute(
        "INSERT OR IGNORE INTO operating_costs_seeded (scope) VALUES (?)", (SEED_SCOPE,)
    ).rowcount
    if not claimed:
        return
    conn.executemany(
        "INSERT INTO operating_costs (service, project, category, amount, cycle, "
        "start_date, end_date, source, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(s, p, c, a, cy, today.isoformat(), end, src, notes)
         for s, p, c, a, cy, src, notes, end in SEED_ROWS],
    )


def _load_cost(conn, cost_id: int) -> dict:
    row = conn.execute("SELECT * FROM operating_costs WHERE id = ?", (cost_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Cost not found")
    return dict(row)


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _as_datetime(value) -> datetime | None:
    """Parse a stored timestamp. A DATETIME column comes back as text, because sqlite's
    default converters (PARSE_DECLTYPES) only cover DATE and TIMESTAMP. Naive means UTC."""
    if value is None:
        return None
    value = datetime.fromisoformat(str(value).replace(" ", "T").replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _record_row_usage(conn, cost_id: int, cycle: str, amount: float | None, today: date) -> None:
    """Remember this month's amount of a hand-entered usage row, so months can be compared."""
    source, month = f"row:{cost_id}", month_key(today)
    if cycle != "usage":
        return
    if amount is None:
        conn.execute("DELETE FROM operating_cost_usage WHERE source = ? AND month = ?", (source, month))
        return
    conn.execute(
        "INSERT INTO operating_cost_usage (source, month, amount, fetched_at) "
        "VALUES (?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(source, month) DO UPDATE SET "
        "amount = excluded.amount, fetched_at = excluded.fetched_at",
        (source, month, amount),
    )


def anthropic_status(usage: dict[str, float], fetched_at: datetime | None, configured: bool,
                     now: datetime, refreshed_at: datetime | None = None) -> dict:
    """The Anthropic feed's numbers for the panel: this and last month, a projection
    of this month, whether it runs well above last month, and whether the feed looks
    broken (key set but no successful pull in 2 days).

    The projection divides the month so far by the days the data covers: up to the API's
    data_refreshed_at, or, when it gave none, up to the last pull minus its 24 hour lag.
    At least 1 day, so the first hours of a month don't blow it up.
    """
    today = now.date()
    this_month = usage.get(month_key(today))
    last_month = usage.get(month_key(today.replace(day=1) - timedelta(days=1)))
    projected = None
    if this_month is not None:
        days_in_month = calendar.monthrange(today.year, today.month)[1]
        covered_to = refreshed_at or (fetched_at - timedelta(hours=24) if fetched_at else now)
        month_start = datetime(today.year, today.month, 1, tzinfo=timezone.utc)
        elapsed = min(max((covered_to - month_start).total_seconds() / 86400, 1), days_in_month)
        projected = round(this_month / elapsed * days_in_month, 2)
    return {
        "configured": configured,
        "this_month": this_month,
        "last_month": last_month,
        "projected": projected,
        "spike": bool(projected is not None and last_month and projected >= last_month * SPIKE_RATIO),
        "fetched_at": fetched_at.isoformat() if fetched_at else None,
        "stale": configured and (fetched_at is None or now - fetched_at > STALE_AFTER),
    }


@router.get("")
async def list_costs(_user: str = Depends(admin_required)):
    now = datetime.now(timezone.utc)
    today = now.date()
    with get_db() as conn:
        _seed_if_needed(conn, today)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM operating_costs ORDER BY project, service, id"
        ).fetchall()]
        usage_rows = conn.execute(
            "SELECT source, month, amount, fetched_at, data_refreshed_at FROM operating_cost_usage "
            "WHERE source = ? OR source LIKE 'row:%'", (ANTHROPIC_SOURCE,),
        ).fetchall()
        # plaid_items has no owner column: the household shares its connections. Plaid
        # bills items in an error state too, and a disconnect deletes the row.
        plaid_count = conn.execute("SELECT COUNT(*) AS n FROM plaid_items").fetchone()["n"]
    feed = [r for r in usage_rows if r["source"] == ANTHROPIC_SOURCE]
    usage = {r["month"]: r["amount"] for r in feed}
    configured = admin_key_configured()
    summary = build_summary(rows, today, usage, plaid_count, configured)
    history = {(r["source"], r["month"]): r["amount"] for r in usage_rows}
    this_key = month_key(today)
    last_key = month_key(today.replace(day=1) - timedelta(days=1))
    for row in summary["rows"]:
        if row["cycle"] == "usage" and row["source"] != "auto_anthropic":
            row["usage_this_month"] = history.get((f"row:{row['id']}", this_key))
            row["usage_last_month"] = history.get((f"row:{row['id']}", last_key))
            # No entry for this month yet: the amount is still the figure from an earlier month.
            earlier = [m for (src, m) in history if src == f"row:{row['id']}" and m < this_key]
            row["figure_month"] = (max(earlier) if earlier and row["usage_this_month"] is None
                                   and row["amount"] is not None else None)
    fetched = [t for t in (_as_datetime(r["fetched_at"]) for r in feed) if t]
    this_feed = next((r for r in feed if r["month"] == this_key), None)
    refreshed = _as_datetime(this_feed["data_refreshed_at"]) if this_feed else None
    summary["anthropic"] = anthropic_status(usage, max(fetched) if fetched else None, configured, now, refreshed)
    summary["plaid"] = {
        "items": plaid_count,
        "per_item_price": next((r["amount"] for r in rows if r["source"] == "estimate_plaid"), None),
    }
    return summary


@router.post("")
async def create_cost(req: CostCreate, _user: str = Depends(admin_required)):
    today = datetime.now(timezone.utc).date()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO operating_costs (service, project, category, amount, cycle, "
            "start_date, end_date, renewal_date, source, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (req.service.strip(), req.project.strip(), req.category, req.amount, req.cycle,
             _iso(req.start_date or today), _iso(req.end_date), _iso(req.renewal_date), req.source, req.notes),
        )
        _record_row_usage(conn, cur.lastrowid, req.cycle, req.amount, today)
    return {"ok": True, "id": cur.lastrowid}


@router.patch("/{cost_id}")
async def update_cost(cost_id: int, req: CostUpdate, _user: str = Depends(admin_required)):
    changes = {k: getattr(req, k) for k in req.model_fields_set}
    for required in ("service", "project", "category", "cycle", "source", "start_date"):
        if required in changes and changes[required] is None:
            raise HTTPException(status_code=422, detail=f"{required} cannot be empty")
    for field in ("start_date", "end_date", "renewal_date"):
        if field in changes:
            changes[field] = _iso(changes[field])
    for field in ("service", "project"):
        if field in changes:
            changes[field] = changes[field].strip()
    with get_db() as conn:
        current = _load_cost(conn, cost_id)
        new_source = changes.get("source", current["source"])
        if new_source != current["source"] and (new_source in AUTO_SOURCES or current["source"] in AUTO_SOURCES):
            raise HTTPException(status_code=422, detail="The source of this row cannot be changed")
        if changes:
            # Column names come from the CostUpdate model fields, never from the request.
            sets = ", ".join(f"{col} = ?" for col in changes)
            conn.execute(
                f"UPDATE operating_costs SET {sets}, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (*changes.values(), cost_id),
            )
            if current["source"] not in AUTO_SOURCES and ("amount" in changes or "cycle" in changes):
                _record_row_usage(conn, cost_id, changes.get("cycle", current["cycle"]),
                                  changes.get("amount", current["amount"]),
                                  datetime.now(timezone.utc).date())
    return {"ok": True, "id": cost_id}


@router.delete("/{cost_id}")
async def delete_cost(cost_id: int, _user: str = Depends(admin_required)):
    with get_db() as conn:
        _load_cost(conn, cost_id)
        conn.execute("DELETE FROM operating_costs WHERE id = ?", (cost_id,))
        conn.execute("DELETE FROM operating_cost_usage WHERE source = ?", (f"row:{cost_id}",))
    return {"ok": True, "id": cost_id}
