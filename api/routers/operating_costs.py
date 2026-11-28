"""Operating costs: what the owner pays each month to run his projects (#183)."""
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.anthropic_costs import SOURCE as ANTHROPIC_SOURCE, admin_key_configured, month_key
from api.database import get_db
from api.dependencies import get_current_user

router = APIRouter(prefix="/api/operating-costs", tags=["operating-costs"])

Category = Literal["hosting", "api", "domain", "subscription", "backup"]
Cycle = Literal["monthly", "yearly", "one_time", "usage"]
Source = Literal["manual", "estimate", "auto_anthropic", "estimate_plaid"]

UPCOMING_DAYS = 30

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
    source: Source = "manual"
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


def upcoming_changes(rows: list[dict], today: date, days: int = UPCOMING_DAYS) -> list[dict]:
    """Renewals and end dates from today through today + days, soonest first."""
    first, last = today.isoformat(), (today + timedelta(days=days)).isoformat()
    items = []
    for row in rows:
        for field, kind in (("renewal_date", "renewal"), ("end_date", "ends")):
            when = row[field]
            if when and first <= when <= last:
                items.append({"id": row["id"], "service": row["service"], "project": row["project"],
                              "date": when, "kind": kind})
    return sorted(items, key=lambda i: (i["date"], i["service"]))


def build_summary(rows: list[dict], today: date, usage: dict[str, float], plaid_items: int,
                  anthropic_configured: bool) -> dict:
    """Rows with their computed fields, the monthly total, the unknown count and upcoming changes."""
    out = [{**row, **compute_row(row, today, usage, plaid_items, anthropic_configured)} for row in rows]
    total = sum(r["monthly_amount"] for r in out if r["status"] == "active")
    return {
        "rows": out,
        "total_monthly": round(total, 2),
        "unknown_count": sum(1 for r in out if r["status"] == "unknown"),
        "upcoming": upcoming_changes(out, today),
    }


def _seed_if_needed(conn, username: str, today: date) -> None:
    claimed = conn.execute(
        "INSERT OR IGNORE INTO operating_costs_seeded (username) VALUES (?)", (username,)
    ).rowcount
    if not claimed:
        return
    conn.executemany(
        "INSERT INTO operating_costs (username, service, project, category, amount, cycle, "
        "start_date, end_date, source, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(username, s, p, c, a, cy, today.isoformat(), end, src, notes)
         for s, p, c, a, cy, src, notes, end in SEED_ROWS],
    )


def _ensure_owned(conn, cost_id: int, username: str) -> None:
    row = conn.execute(
        "SELECT 1 FROM operating_costs WHERE id = ? AND username = ?", (cost_id, username)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Cost not found")


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


@router.get("")
async def list_costs(user: str = Depends(get_current_user)):
    today = date.today()
    with get_db() as conn:
        _seed_if_needed(conn, user, today)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM operating_costs WHERE username = ? ORDER BY project, service, id", (user,)
        ).fetchall()]
        usage_rows = conn.execute(
            "SELECT month, amount, fetched_at FROM operating_cost_usage WHERE source = ?",
            (ANTHROPIC_SOURCE,),
        ).fetchall()
        # plaid_items has no owner column: the household shares its connections.
        # error_code is set while an item is disconnected, so only clean items count.
        plaid_count = conn.execute(
            "SELECT COUNT(*) AS n FROM plaid_items WHERE error_code IS NULL"
        ).fetchone()["n"]
    usage = {r["month"]: r["amount"] for r in usage_rows}
    configured = admin_key_configured()
    summary = build_summary(rows, today, usage, plaid_count, configured)
    last = today.replace(day=1) - timedelta(days=1)
    fetched = [str(r["fetched_at"]) for r in usage_rows if r["fetched_at"]]
    summary["anthropic"] = {
        "configured": configured,
        "this_month": usage.get(month_key(today)),
        "last_month": usage.get(month_key(last)),
        "fetched_at": max(fetched) if fetched else None,
    }
    summary["plaid"] = {
        "active_items": plaid_count,
        "per_item_price": next((r["amount"] for r in rows if r["source"] == "estimate_plaid"), None),
    }
    return summary


@router.post("")
async def create_cost(req: CostCreate, user: str = Depends(get_current_user)):
    today = date.today()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO operating_costs (username, service, project, category, amount, cycle, "
            "start_date, end_date, renewal_date, source, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user, req.service.strip(), req.project.strip(), req.category, req.amount, req.cycle,
             _iso(req.start_date or today), _iso(req.end_date), _iso(req.renewal_date), req.source, req.notes),
        )
    return {"ok": True, "id": cur.lastrowid}


@router.patch("/{cost_id}")
async def update_cost(cost_id: int, req: CostUpdate, user: str = Depends(get_current_user)):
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
        _ensure_owned(conn, cost_id, user)
        if changes:
            # Column names come from the CostUpdate model fields, never from the request.
            sets = ", ".join(f"{col} = ?" for col in changes)
            conn.execute(
                f"UPDATE operating_costs SET {sets}, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND username = ?",
                (*changes.values(), cost_id, user),
            )
    return {"ok": True, "id": cost_id}


@router.delete("/{cost_id}")
async def delete_cost(cost_id: int, user: str = Depends(get_current_user)):
    with get_db() as conn:
        _ensure_owned(conn, cost_id, user)
        conn.execute("DELETE FROM operating_costs WHERE id = ? AND username = ?", (cost_id, user))
    return {"ok": True, "id": cost_id}
