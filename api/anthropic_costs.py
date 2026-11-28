"""Anthropic spend feed for the operating-costs panel (#183).

Reads the organization's cost from the Usage and Cost Analytics API
(GET /v1/organizations/analytics/cost) with a separate Admin API key, and stores
dollars per calendar month in operating_cost_usage. With no key the job does nothing.
"""
import logging
import os
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import httpx

from api.database import get_db

logger = logging.getLogger("vaultic.anthropic_costs")

SOURCE = "auto_anthropic"
COST_URL = "https://api.anthropic.com/v1/organizations/analytics/cost"
API_VERSION = "2026-10-21"
BETA = "analytics-usage-cost-2026-08-24"
MAX_PAGES = 50
_missing_key_logged = False


def admin_key_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_ADMIN_API_KEY", "").strip())


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _previous_month_start(d: date) -> date:
    first = _month_start(d)
    return (first.replace(year=first.year - 1, month=12) if first.month == 1
            else first.replace(month=first.month - 1))


def _normalize_refreshed_at(value: object) -> str | None:
    """The API's data_refreshed_at as UTC 'YYYY-MM-DDTHH:MM:SSZ', or None when it is
    missing or can't be parsed, so a bad value never reaches the panel's GET."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fetch_total_dollars(client: httpx.Client, key: str, start: date,
                         end: date | None) -> tuple[float, str | None]:
    """Sum the cost rows of one date range, following pages, and return it with the API's
    data_refreshed_at (usage after that time is missing). Amounts are decimal strings in cents."""
    headers = {"x-api-key": key, "anthropic-version": API_VERSION, "anthropic-beta": BETA}
    params: dict[str, str] = {"starting_at": f"{start.isoformat()}T00:00:00Z", "limit": "1000"}
    if end is not None:
        params["ending_at"] = f"{end.isoformat()}T00:00:00Z"
    total_cents = Decimal(0)
    seen_pages: set[str] = set()
    refreshed_at = None
    for _ in range(MAX_PAGES):
        resp = client.get(COST_URL, headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        body = resp.json()
        refreshed_at = _normalize_refreshed_at(body.get("data_refreshed_at")) or refreshed_at
        for row in body.get("data") or []:
            total_cents += Decimal(str((row.get("cost") or {}).get("amount") or "0"))
        next_page = body.get("next_page")
        if not body.get("has_more") or not next_page or next_page in seen_pages:
            break
        seen_pages.add(next_page)
        params["page"] = next_page
    return float((total_cents / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), refreshed_at


def refresh_anthropic_costs(today: date | None = None, client: httpx.Client | None = None) -> bool:
    """Store this month's month-to-date and last month's cost. Returns True when both were stored.

    Never raises: the external call is the system boundary, and a failure leaves
    the previous numbers in place.
    """
    global _missing_key_logged
    key = os.environ.get("ANTHROPIC_ADMIN_API_KEY", "").strip()
    if not key:
        if not _missing_key_logged:
            logger.info("ANTHROPIC_ADMIN_API_KEY is not set; skipping the Anthropic cost feed")
            _missing_key_logged = True
        return False
    today = today or date.today()
    this_start = _month_start(today)
    last_start = _previous_month_start(today)
    own_client = client is None
    client = client or httpx.Client()
    try:
        values = {
            month_key(this_start): _fetch_total_dollars(client, key, this_start, None),
            month_key(last_start): _fetch_total_dollars(client, key, last_start, this_start),
        }
    except httpx.HTTPStatusError as exc:
        # Only the status code: the exception text carries the request URL.
        logger.warning("Anthropic cost feed failed with HTTP %s; keeping the previous numbers",
                       exc.response.status_code)
        return False
    except (httpx.HTTPError, ValueError, InvalidOperation, AttributeError):
        logger.warning("Anthropic cost feed failed; keeping the previous numbers")
        return False
    finally:
        if own_client:
            client.close()
    with get_db() as conn:
        for month, (amount, refreshed_at) in values.items():
            conn.execute(
                "INSERT INTO operating_cost_usage (source, month, amount, fetched_at, data_refreshed_at) "
                "VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?) "
                "ON CONFLICT(source, month) DO UPDATE SET amount = excluded.amount, "
                "fetched_at = excluded.fetched_at, data_refreshed_at = excluded.data_refreshed_at",
                (SOURCE, month, amount, refreshed_at),
            )
    return True
