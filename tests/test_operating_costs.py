"""Operating costs (#183): roll-up, seeding, CRUD, the shared household list, feeds."""
from datetime import date, datetime, timedelta, timezone

import pytest

from api.auth import create_token
from api.routers.operating_costs import (
    SEED_ROWS, anthropic_status, build_summary, compute_row, next_renewal, upcoming_changes,
)
from tests.conftest import _test_get_db

TODAY = date(2026, 11, 28)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_ADMIN_API_KEY", raising=False)
    yield
    with _test_get_db() as conn:
        conn.execute("DELETE FROM operating_costs")
        conn.execute("DELETE FROM operating_costs_seeded")
        conn.execute("DELETE FROM operating_cost_usage")
        conn.execute("DELETE FROM plaid_items WHERE item_id LIKE 'ZZOC_%'")
        conn.execute("DELETE FROM users WHERE username = 'zzoc_other'")
        conn.commit()


def _row(**kw):
    base = {"id": 1, "service": "Svc", "project": "P", "category": "api", "amount": 10.0,
            "cycle": "monthly", "start_date": "2026-01-01", "end_date": None,
            "renewal_date": None, "source": "manual", "notes": None}
    return {**base, **kw}


def _summary(rows, usage=None, plaid=0, configured=False):
    return build_summary(rows, TODAY, usage or {}, plaid, configured)


def _other_headers(admin=True):
    with _test_get_db() as conn:
        conn.execute("INSERT INTO users (username, password_hash, is_active, is_admin) VALUES ('zzoc_other', 'x', 1, ?)",
                     (1 if admin else 0,))
        conn.commit()
    return {"Authorization": f"Bearer {create_token('zzoc_other')}"}


def _body(**kw):
    return {"service": "Thing", "project": "Proj", "category": "api", "cycle": "monthly",
            "amount": 5, **kw}


# ── pure roll-up ──────────────────────────────────────────────────────────────

class TestRollUp:
    def test_monthly_counts_as_entered(self):
        assert _summary([_row(amount=20)])["total_monthly"] == 20

    def test_yearly_is_divided_by_twelve(self):
        s = _summary([_row(amount=120, cycle="yearly")])
        assert s["total_monthly"] == 10
        assert s["rows"][0]["monthly_amount"] == 10

    def test_one_time_is_excluded(self):
        s = _summary([_row(amount=5, cycle="one_time"), _row(id=2, amount=3)])
        assert s["total_monthly"] == 3
        assert s["rows"][0]["status"] == "one_time"
        assert s["rows"][0]["monthly_amount"] is None

    def test_usage_counts_as_entered(self):
        assert _summary([_row(amount=7.5, cycle="usage")])["total_monthly"] == 7.5

    def test_ended_row_is_excluded_after_its_end_date(self):
        helius = _row(amount=49, end_date="2026-12-07")
        assert compute_row(helius, date(2026, 12, 7), {}, 0, False)["status"] == "active"
        after = compute_row(helius, date(2026, 12, 8), {}, 0, False)
        assert after["status"] == "ended"
        assert build_summary([helius], date(2026, 12, 8), {}, 0, False)["total_monthly"] == 0

    def test_future_start_is_excluded(self):
        s = _summary([_row(start_date="2026-12-01")])
        assert s["total_monthly"] == 0
        assert s["rows"][0]["status"] == "scheduled"

    def test_null_amount_is_unknown_and_not_in_total(self):
        s = _summary([_row(amount=None), _row(id=2, amount=4)])
        assert s["total_monthly"] == 4
        assert s["unknown_count"] == 1
        assert s["rows"][0]["status"] == "unknown"

    def test_ended_row_with_null_amount_is_not_unknown(self):
        assert _summary([_row(amount=None, end_date="2026-01-01")])["unknown_count"] == 0

    def test_total_is_rounded_to_cents(self):
        assert _summary([_row(amount=10.46, cycle="yearly")])["total_monthly"] == 0.87


class TestEstimates:
    def test_plaid_multiplies_per_item_price_by_item_count(self):
        s = _summary([_row(source="estimate_plaid", amount=2.5)], plaid=3)
        assert s["total_monthly"] == 7.5

    def test_plaid_without_a_price_is_unknown(self):
        s = _summary([_row(source="estimate_plaid", amount=None)], plaid=3)
        assert s["unknown_count"] == 1

    def test_anthropic_uses_month_to_date_when_configured(self):
        row = _row(source="auto_anthropic", cycle="usage", amount=1.0)
        s = _summary([row], usage={"2026-11": 4.25, "2026-10": 9.0}, configured=True)
        assert s["total_monthly"] == 4.25

    def test_anthropic_falls_back_to_manual_amount_without_key(self):
        row = _row(source="auto_anthropic", cycle="usage", amount=1.0)
        s = _summary([row], usage={"2026-11": 4.25}, configured=False)
        assert s["total_monthly"] == 1.0

    def test_anthropic_without_amount_or_data_is_unknown(self):
        row = _row(source="auto_anthropic", cycle="usage", amount=None)
        assert _summary([row], configured=True)["unknown_count"] == 1


class TestUpcoming:
    def test_window_is_today_through_thirty_days(self):
        rows = [
            _row(id=1, service="today", renewal_date="2026-11-28"),
            _row(id=2, service="edge", end_date="2026-12-28"),
            _row(id=3, service="past", cycle="one_time", renewal_date="2026-11-27"),
            _row(id=4, service="late", renewal_date="2026-12-29"),
        ]
        got = upcoming_changes(rows, TODAY)
        assert [(i["service"], i["kind"]) for i in got] == [("today", "renewal"), ("edge", "ends")]

    def test_sorted_by_date(self):
        rows = [_row(id=1, service="b", end_date="2026-12-07"), _row(id=2, service="a", renewal_date="2026-12-01")]
        assert [i["date"] for i in upcoming_changes(rows, TODAY)] == ["2026-12-01", "2026-12-07"]


# ── endpoints ─────────────────────────────────────────────────────────────────

class TestAuth:
    @pytest.mark.parametrize("method,path", [
        ("get", "/api/operating-costs"), ("post", "/api/operating-costs"),
        ("patch", "/api/operating-costs/1"), ("delete", "/api/operating-costs/1"),
    ])
    def test_requires_token(self, client, method, path):
        assert getattr(client, method)(path).status_code == 401


class TestSeeding:
    def test_first_get_seeds_every_row(self, client, auth_headers):
        data = client.get("/api/operating-costs", headers=auth_headers).json()
        assert len(data["rows"]) == len(SEED_ROWS)
        by_service = {r["service"]: r for r in data["rows"]}
        assert by_service["AWS Lightsail 2 GB server"]["amount"] == 12.00
        assert by_service["Helius RPC Developer plan"]["end_date"] == "2026-12-07"
        assert by_service["Claude subscription"]["amount"] is None

    def test_seeds_once_and_deleted_rows_stay_deleted(self, client, auth_headers):
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        assert client.delete(f"/api/operating-costs/{rows[0]['id']}", headers=auth_headers).json()["ok"]
        again = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        assert len(again) == len(SEED_ROWS) - 1
        assert rows[0]["id"] not in {r["id"] for r in again}

    def test_total_matches_seeded_known_amounts(self, client, auth_headers):
        data = client.get("/api/operating-costs", headers=auth_headers).json()
        expected = 12 + 10.46 / 12 + (49 if date.today() <= date(2026, 12, 7) else 0)
        assert data["total_monthly"] == pytest.approx(expected, abs=0.01)
        assert data["unknown_count"] == sum(1 for r in SEED_ROWS if r[3] is None)


class TestCrud:
    def test_create_update_delete(self, client, auth_headers):
        client.get("/api/operating-costs", headers=auth_headers)
        made = client.post("/api/operating-costs", headers=auth_headers, json=_body(service="ZZ new")).json()
        assert made["ok"] and made["id"]
        cid = made["id"]
        assert client.patch(f"/api/operating-costs/{cid}", headers=auth_headers,
                            json={"amount": 9.5, "notes": "hi"}).json()["ok"]
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        row = next(r for r in rows if r["id"] == cid)
        assert row["amount"] == 9.5 and row["notes"] == "hi" and row["service"] == "ZZ new"
        assert row["start_date"] == date.today().isoformat()
        assert client.delete(f"/api/operating-costs/{cid}", headers=auth_headers).json()["ok"]

    def test_patch_can_clear_amount_and_end_date(self, client, auth_headers):
        cid = client.post("/api/operating-costs", headers=auth_headers,
                          json=_body(end_date="2026-12-01")).json()["id"]
        client.patch(f"/api/operating-costs/{cid}", headers=auth_headers,
                     json={"amount": None, "end_date": None})
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        row = next(r for r in rows if r["id"] == cid)
        assert row["amount"] is None and row["end_date"] is None

    @pytest.mark.parametrize("bad", [
        {"cycle": "weekly"}, {"category": "food"}, {"amount": -1}, {"source": "magic"},
        {"service": ""}, {"start_date": "not-a-date"},
    ])
    def test_validation_errors(self, client, auth_headers, bad):
        assert client.post("/api/operating-costs", headers=auth_headers, json=_body(**bad)).status_code == 422

    def test_patch_validation_and_required_fields(self, client, auth_headers):
        cid = client.post("/api/operating-costs", headers=auth_headers, json=_body()).json()["id"]
        assert client.patch(f"/api/operating-costs/{cid}", headers=auth_headers, json={"cycle": "daily"}).status_code == 422
        assert client.patch(f"/api/operating-costs/{cid}", headers=auth_headers, json={"service": None}).status_code == 422

    def test_missing_row_is_404(self, client, auth_headers):
        assert client.patch("/api/operating-costs/999999", headers=auth_headers, json={"amount": 1}).status_code == 404
        assert client.delete("/api/operating-costs/999999", headers=auth_headers).status_code == 404


class TestSharedHouseholdList:
    def test_two_admins_see_and_edit_the_same_list(self, client, auth_headers):
        cid = client.post("/api/operating-costs", headers=auth_headers, json=_body()).json()["id"]
        other = _other_headers()
        seen = client.get("/api/operating-costs", headers=other).json()["rows"]
        assert next(r for r in seen if r["id"] == cid)["amount"] == 5
        assert client.patch(f"/api/operating-costs/{cid}", headers=other, json={"amount": 8}).json()["ok"]
        mine = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        assert next(r for r in mine if r["id"] == cid)["amount"] == 8
        assert client.delete(f"/api/operating-costs/{cid}", headers=other).json()["ok"]
        mine = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        assert cid not in {r["id"] for r in mine}

    def test_seeded_once_for_the_household_not_once_per_user(self, client, auth_headers):
        client.get("/api/operating-costs", headers=auth_headers)
        other = client.get("/api/operating-costs", headers=_other_headers()).json()["rows"]
        assert len(other) == len(SEED_ROWS)
        with _test_get_db() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM operating_costs").fetchone()["n"] == len(SEED_ROWS)
            assert conn.execute("SELECT COUNT(*) AS n FROM operating_costs_seeded").fetchone()["n"] == 1

    def test_a_row_deleted_by_one_admin_does_not_return_for_the_other(self, client, auth_headers):
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        client.delete(f"/api/operating-costs/{rows[0]['id']}", headers=auth_headers)
        other = client.get("/api/operating-costs", headers=_other_headers()).json()["rows"]
        assert len(other) == len(SEED_ROWS) - 1

    def test_missing_row_is_404_for_everyone(self, client):
        other = _other_headers()
        assert client.patch("/api/operating-costs/999999", headers=other, json={"amount": 1}).status_code == 404


class TestFeeds:
    def test_plaid_estimate_counts_every_item_including_ones_in_error(self, client, auth_headers):
        with _test_get_db() as conn:
            conn.execute("INSERT INTO plaid_items (item_id, access_token_enc) VALUES ('ZZOC_1', 'x')")
            conn.execute("INSERT INTO plaid_items (item_id, access_token_enc) VALUES ('ZZOC_2', 'x')")
            conn.execute("INSERT INTO plaid_items (item_id, access_token_enc, error_code) VALUES ('ZZOC_3', 'x', 'ITEM_LOGIN_REQUIRED')")
            conn.commit()
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        plaid = next(r for r in rows if r["source"] == "estimate_plaid")
        client.patch(f"/api/operating-costs/{plaid['id']}", headers=auth_headers, json={"amount": 3})
        data = client.get("/api/operating-costs", headers=auth_headers).json()
        assert data["plaid"] == {"items": 3, "per_item_price": 3.0}
        assert next(r for r in data["rows"] if r["id"] == plaid["id"])["monthly_amount"] == 9.0

    def test_anthropic_key_missing_falls_back_to_manual(self, client, auth_headers):
        with _test_get_db() as conn:
            conn.execute("INSERT INTO operating_cost_usage (source, month, amount) VALUES ('auto_anthropic', ?, 8.0)",
                         (date.today().strftime("%Y-%m"),))
            conn.commit()
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        row = next(r for r in rows if r["source"] == "auto_anthropic")
        data = client.get("/api/operating-costs", headers=auth_headers).json()
        assert data["anthropic"]["configured"] is False
        assert data["anthropic"]["this_month"] == 8.0
        assert row["monthly_amount"] is None and row["status"] == "unknown"

    def test_anthropic_value_is_used_once_key_is_set(self, client, auth_headers, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_ADMIN_API_KEY", "sk-ant-admin-test")
        month = date.today().strftime("%Y-%m")
        with _test_get_db() as conn:
            conn.execute("INSERT INTO operating_cost_usage (source, month, amount) VALUES ('auto_anthropic', ?, 8.0)", (month,))
            conn.commit()
        data = client.get("/api/operating-costs", headers=auth_headers).json()
        row = next(r for r in data["rows"] if r["source"] == "auto_anthropic")
        assert data["anthropic"]["configured"] is True
        assert row["monthly_amount"] == 8.0 and row["status"] == "active"


# ── review findings ───────────────────────────────────────────────────────────

class TestAdminOnly:
    @pytest.mark.parametrize("method,path", [
        ("get", "/api/operating-costs"), ("post", "/api/operating-costs"),
        ("patch", "/api/operating-costs/1"), ("delete", "/api/operating-costs/1"),
    ])
    def test_non_admin_gets_403_and_nothing_is_seeded(self, client, method, path):
        headers = _other_headers(admin=False)
        kwargs = {"json": _body()} if method in ("post", "patch") else {}
        assert getattr(client, method)(path, headers=headers, **kwargs).status_code == 403
        with _test_get_db() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM operating_costs_seeded").fetchone()["n"] == 0
            assert conn.execute("SELECT COUNT(*) AS n FROM operating_costs").fetchone()["n"] == 0


class TestUpcomingStartsAndRenewals:
    def test_future_start_in_window_is_listed_but_today_is_not(self):
        rows = [_row(id=1, service="soon", start_date="2026-12-10"),
                _row(id=2, service="seed", start_date="2026-11-28"),
                _row(id=3, service="far", start_date="2027-02-01")]
        got = upcoming_changes(rows, TODAY)
        assert [(i["service"], i["kind"]) for i in got] == [("soon", "starts")]

    def test_yearly_renewal_in_the_past_rolls_forward_by_whole_years(self):
        row = _row(cycle="yearly", renewal_date="2025-12-05")
        assert next_renewal(row, TODAY) == "2026-12-05"
        assert next_renewal(row, date(2026, 12, 6)) == "2027-12-05"
        assert [i["date"] for i in upcoming_changes([row], TODAY)] == ["2026-12-05"]

    def test_renewal_today_and_future_dates_stay_as_entered(self):
        assert next_renewal(_row(cycle="yearly", renewal_date="2026-11-28"), TODAY) == "2026-11-28"
        assert next_renewal(_row(cycle="yearly", renewal_date="2027-03-01"), TODAY) == "2027-03-01"

    def test_monthly_renewal_in_the_past_rolls_forward_by_whole_months(self):
        row = _row(cycle="monthly", renewal_date="2026-09-15")
        assert next_renewal(row, TODAY) == "2026-12-15"
        assert next_renewal(row, date(2026, 12, 15)) == "2026-12-15"
        assert [i["date"] for i in upcoming_changes([row], TODAY)] == ["2026-12-15"]

    def test_monthly_roll_clamps_the_day_in_short_months(self):
        row = _row(cycle="monthly", renewal_date="2026-01-31")
        assert next_renewal(row, date(2026, 2, 1)) == "2026-02-28"
        assert next_renewal(row, date(2026, 3, 1)) == "2026-03-31"
        assert next_renewal(row, date(2028, 1, 31)) == "2028-01-31"
        assert next_renewal(_row(cycle="monthly", renewal_date="2026-01-31"), date(2028, 2, 1)) == "2028-02-29"

    def test_one_time_and_usage_rows_have_no_past_renewal(self):
        for cycle in ("one_time", "usage"):
            assert next_renewal(_row(cycle=cycle, renewal_date="2026-01-01"), TODAY) is None
        assert next_renewal(_row(cycle="one_time", renewal_date="2026-12-01"), TODAY) == "2026-12-01"

    def test_an_ended_row_never_lists_a_renewal(self):
        ended = _row(cycle="monthly", renewal_date="2026-12-01", end_date="2026-11-01")
        assert next_renewal(ended, TODAY) is None
        assert upcoming_changes([ended], TODAY) == []
        future = _row(cycle="yearly", renewal_date="2026-12-20", end_date="2026-12-10")
        assert next_renewal(future, TODAY) is None
        assert [i["kind"] for i in upcoming_changes([future], TODAY)] == ["ends"]

    def test_feb_29_renewal_falls_on_feb_28_in_non_leap_years(self):
        row = _row(cycle="yearly", renewal_date="2024-02-29")
        assert next_renewal(row, date(2026, 1, 10)) == "2026-02-28"
        assert next_renewal(row, date(2027, 3, 1)) == "2028-02-29"

    def test_roll_forward_stops_at_the_end_date(self):
        row = _row(cycle="yearly", renewal_date="2025-12-05", end_date="2026-06-01")
        assert next_renewal(row, TODAY) is None


class TestSourceRules:
    def test_post_rejects_auto_sources(self, client, auth_headers):
        for source in ("auto_anthropic", "estimate_plaid"):
            assert client.post("/api/operating-costs", headers=auth_headers,
                               json=_body(source=source)).status_code == 422

    def test_post_accepts_estimate(self, client, auth_headers):
        assert client.post("/api/operating-costs", headers=auth_headers, json=_body(source="estimate")).status_code == 200

    def test_patch_cannot_move_a_row_to_or_from_an_auto_source(self, client, auth_headers):
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        anthropic = next(r for r in rows if r["source"] == "auto_anthropic")
        plaid = next(r for r in rows if r["source"] == "estimate_plaid")
        hand = client.post("/api/operating-costs", headers=auth_headers, json=_body()).json()["id"]
        assert client.patch(f"/api/operating-costs/{anthropic['id']}", headers=auth_headers, json={"source": "manual"}).status_code == 422
        assert client.patch(f"/api/operating-costs/{plaid['id']}", headers=auth_headers, json={"source": "estimate"}).status_code == 422
        assert client.patch(f"/api/operating-costs/{hand}", headers=auth_headers, json={"source": "auto_anthropic"}).status_code == 422
        assert client.patch(f"/api/operating-costs/{hand}", headers=auth_headers, json={"source": "estimate_plaid"}).status_code == 422

    def test_patch_keeping_the_same_auto_source_is_fine(self, client, auth_headers):
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        plaid = next(r for r in rows if r["source"] == "estimate_plaid")
        assert client.patch(f"/api/operating-costs/{plaid['id']}", headers=auth_headers,
                            json={"source": "estimate_plaid", "amount": 2}).status_code == 200


class TestAnthropicStatus:
    NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
    DAY_15 = datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc)   # data covers 15 days of the month

    def test_projection_scales_month_to_date_by_days_the_data_covers(self):
        got = anthropic_status({"2026-11": 15.0, "2026-10": 20.0}, self.NOW - timedelta(hours=3), True,
                               self.NOW, refreshed_at=self.DAY_15)
        assert got["projected"] == 30.0          # 15 / 15 days x 30 days
        assert got["spike"] is True              # 30 >= 20 x 1.25
        assert got["stale"] is False

    def test_projection_uses_the_refresh_time_not_todays_date(self):
        # Today is the 16th, but the data only covers the first 10 days.
        refreshed = datetime(2026, 11, 11, 0, 0, tzinfo=timezone.utc)
        got = anthropic_status({"2026-11": 10.0}, self.NOW, True, self.NOW, refreshed_at=refreshed)
        assert got["projected"] == 30.0

    def test_projection_without_a_refresh_time_subtracts_a_day_from_the_pull(self):
        fetched = datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc)   # data covers up to Nov 15 00:00
        got = anthropic_status({"2026-11": 14.0}, fetched, True, self.NOW)
        assert got["projected"] == 30.0          # 14 / 14 days x 30

    def test_projection_covers_at_least_one_day(self):
        now = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
        refreshed = datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc)
        assert anthropic_status({"2026-11": 1.0}, now, True, now, refreshed_at=refreshed)["projected"] == 30.0

    def test_no_spike_below_the_threshold_or_without_last_month(self):
        args = (self.NOW, True, self.NOW)
        assert anthropic_status({"2026-11": 15.0, "2026-10": 25.0}, *args, refreshed_at=self.DAY_15)["spike"] is False
        assert anthropic_status({"2026-11": 15.0}, *args, refreshed_at=self.DAY_15)["spike"] is False

    def test_stale_when_the_last_pull_is_over_two_days_old_even_with_data(self):
        got = anthropic_status({"2026-10": 5.0}, self.NOW - timedelta(days=3), True, self.NOW)
        assert got["stale"] is True and got["this_month"] is None and got["projected"] is None

    def test_a_missing_current_month_row_is_not_stale_after_a_recent_pull(self):
        # The 1st, before the 05:30 UTC job: only last month's row exists, pulled yesterday.
        now = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)
        got = anthropic_status({"2026-11": 5.0}, now - timedelta(hours=22), True, now)
        assert got["stale"] is False and got["this_month"] is None

    def test_never_pulled_is_stale_when_configured(self):
        assert anthropic_status({}, None, True, self.NOW)["stale"] is True

    def test_stale_when_last_pull_is_over_two_days_old(self):
        assert anthropic_status({"2026-11": 1.0}, self.NOW - timedelta(days=3), True, self.NOW)["stale"] is True
        assert anthropic_status({"2026-11": 1.0}, self.NOW - timedelta(days=1), True, self.NOW)["stale"] is False

    def test_not_stale_when_the_key_is_not_configured(self):
        assert anthropic_status({}, None, False, self.NOW)["stale"] is False

    def test_endpoint_reports_fetched_at_and_stale(self, client, auth_headers, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_ADMIN_API_KEY", "sk-ant-admin-test")
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        with _test_get_db() as conn:
            conn.execute("INSERT INTO operating_cost_usage (source, month, amount, fetched_at) "
                         "VALUES ('auto_anthropic', ?, 2.0, '2020-01-01 00:00:00')", (month,))
            conn.commit()
        got = client.get("/api/operating-costs", headers=auth_headers).json()["anthropic"]
        assert got["stale"] is True
        assert got["fetched_at"].startswith("2020-01-01")


class TestUsageHistory:
    def _usage_rows(self, cid):
        with _test_get_db() as conn:
            return {r["month"]: r["amount"] for r in conn.execute(
                "SELECT month, amount FROM operating_cost_usage WHERE source = ?", (f"row:{cid}",))}

    def test_usage_row_amount_is_recorded_on_create_and_update(self, client, auth_headers):
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        cid = client.post("/api/operating-costs", headers=auth_headers,
                          json=_body(cycle="usage", amount=3)).json()["id"]
        assert self._usage_rows(cid) == {month: 3}
        client.patch(f"/api/operating-costs/{cid}", headers=auth_headers, json={"amount": 4.5})
        assert self._usage_rows(cid) == {month: 4.5}
        client.patch(f"/api/operating-costs/{cid}", headers=auth_headers, json={"amount": None})
        assert self._usage_rows(cid) == {}

    def test_non_usage_rows_record_no_history(self, client, auth_headers):
        cid = client.post("/api/operating-costs", headers=auth_headers, json=_body(amount=3)).json()["id"]
        assert self._usage_rows(cid) == {}

    def test_get_shows_last_and_this_month_once_history_exists(self, client, auth_headers):
        now = datetime.now(timezone.utc)
        cid = client.post("/api/operating-costs", headers=auth_headers,
                          json=_body(cycle="usage", amount=3)).json()["id"]
        last = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        with _test_get_db() as conn:
            conn.execute("INSERT INTO operating_cost_usage (source, month, amount) VALUES (?, ?, 1.5)", (f"row:{cid}", last))
            conn.commit()
        row = next(r for r in client.get("/api/operating-costs", headers=auth_headers).json()["rows"] if r["id"] == cid)
        assert row["usage_this_month"] == 3 and row["usage_last_month"] == 1.5

    def test_no_history_yet_is_null(self, client, auth_headers):
        rows = client.get("/api/operating-costs", headers=auth_headers).json()["rows"]
        openai = next(r for r in rows if r["service"] == "OpenAI API")
        assert openai["usage_this_month"] is None and openai["usage_last_month"] is None

    def test_delete_removes_the_history(self, client, auth_headers):
        cid = client.post("/api/operating-costs", headers=auth_headers,
                          json=_body(cycle="usage", amount=3)).json()["id"]
        client.delete(f"/api/operating-costs/{cid}", headers=auth_headers)
        assert self._usage_rows(cid) == {}


def test_a_second_get_does_not_reseed(client, auth_headers):
    client.get("/api/operating-costs", headers=auth_headers)
    client.get("/api/operating-costs", headers=auth_headers)
    with _test_get_db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM operating_costs").fetchone()["n"] == len(SEED_ROWS)


class TestFigureFromEarlierMonth:
    def test_unchanged_usage_row_is_marked_once_the_month_changes(self, client, auth_headers):
        now = datetime.now(timezone.utc)
        cid = client.post("/api/operating-costs", headers=auth_headers,
                          json=_body(cycle="usage", amount=3)).json()["id"]
        last = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        with _test_get_db() as conn:     # make the only entry belong to last month
            conn.execute("UPDATE operating_cost_usage SET month = ? WHERE source = ?", (last, f"row:{cid}"))
            conn.commit()
        row = next(r for r in client.get("/api/operating-costs", headers=auth_headers).json()["rows"] if r["id"] == cid)
        assert row["figure_month"] == last
        assert row["status"] == "active" and row["monthly_amount"] == 3     # still counts in the total

    def test_row_updated_this_month_is_not_marked(self, client, auth_headers):
        cid = client.post("/api/operating-costs", headers=auth_headers,
                          json=_body(cycle="usage", amount=3)).json()["id"]
        row = next(r for r in client.get("/api/operating-costs", headers=auth_headers).json()["rows"] if r["id"] == cid)
        assert row["figure_month"] is None
