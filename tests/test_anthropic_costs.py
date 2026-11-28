"""Anthropic cost feed (#183): the HTTP call is mocked."""
import logging
from datetime import date

import httpx
import pytest

from api import anthropic_costs
from tests.conftest import _test_get_db

TODAY = date(2026, 11, 28)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_ADMIN_API_KEY", "sk-ant-admin-secret-value")
    monkeypatch.setattr(anthropic_costs, "_missing_key_logged", False)
    yield
    with _test_get_db() as conn:
        conn.execute("DELETE FROM operating_cost_usage")
        conn.commit()


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _row(cents):
    return {"cost": {"currency": "USD", "amount": cents, "list_amount": cents, "requests": None}}


def _stored():
    with _test_get_db() as conn:
        return {r["month"]: r["amount"] for r in conn.execute("SELECT month, amount FROM operating_cost_usage")}


def test_cents_are_converted_to_dollars_and_both_months_stored():
    seen = []

    def handler(request):
        seen.append(request)
        month_to_date = "ending_at" not in request.url.params
        return httpx.Response(200, json={"data": [_row("41280.000000" if month_to_date else "1250.500000")],
                                         "has_more": False, "next_page": None})

    assert anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler)) is True
    assert _stored() == {"2026-11": 412.80, "2026-10": 12.51}
    first = seen[0]
    assert first.url.params["starting_at"] == "2026-11-01T00:00:00Z"
    assert first.headers["x-api-key"] == "sk-ant-admin-secret-value"
    assert first.headers["anthropic-beta"] == "analytics-usage-cost-2026-08-24"
    assert seen[1].url.params["starting_at"] == "2026-10-01T00:00:00Z"
    assert seen[1].url.params["ending_at"] == "2026-11-01T00:00:00Z"


def test_pages_are_followed_and_summed():
    def handler(request):
        if request.url.params.get("page") == "p2":
            return httpx.Response(200, json={"data": [_row("300.000000")], "has_more": False})
        return httpx.Response(200, json={"data": [_row("200.000000"), _row("100.000000")],
                                         "has_more": True, "next_page": "p2"})

    anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler))
    assert _stored()["2026-11"] == 6.0


def test_a_repeated_cursor_stops_paging():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"data": [_row("100.000000")], "has_more": True, "next_page": "same"})

    anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler))
    assert len(calls) == 4  # per month: the first page, then the repeated cursor stops it


def test_january_uses_december_of_the_previous_year():
    seen = []

    def handler(request):
        seen.append(request.url.params["starting_at"])
        return httpx.Response(200, json={"data": [], "has_more": False})

    anthropic_costs.refresh_anthropic_costs(date(2027, 1, 15), _client(handler))
    assert seen == ["2027-01-01T00:00:00Z", "2026-12-01T00:00:00Z"]
    assert _stored() == {"2027-01": 0.0, "2026-12": 0.0}


def test_missing_key_does_nothing_and_logs_once(monkeypatch, caplog):
    monkeypatch.setenv("ANTHROPIC_ADMIN_API_KEY", "")

    def handler(request):
        raise AssertionError("no request without a key")

    with caplog.at_level(logging.INFO, logger="vaultic.anthropic_costs"):
        assert anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler)) is False
        assert anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler)) is False
    assert _stored() == {}
    assert len([r for r in caplog.records if "not set" in r.getMessage()]) == 1


def test_http_error_keeps_old_numbers_and_never_logs_the_key(caplog):
    with _test_get_db() as conn:
        conn.execute("INSERT INTO operating_cost_usage (source, month, amount) VALUES ('auto_anthropic', '2026-11', 5.0)")
        conn.commit()
    with caplog.at_level(logging.DEBUG, logger="vaultic.anthropic_costs"):
        ok = anthropic_costs.refresh_anthropic_costs(
            TODAY, _client(lambda request: httpx.Response(401, json={"error": "bad"})))
    assert ok is False
    assert _stored() == {"2026-11": 5.0}
    assert "sk-ant-admin" not in caplog.text
    assert "HTTP 401" in caplog.text


def test_network_error_and_bad_payload_are_swallowed():
    def boom(request):
        raise httpx.ConnectError("down")

    assert anthropic_costs.refresh_anthropic_costs(TODAY, _client(boom)) is False
    bad = _client(lambda request: httpx.Response(200, json={"data": [_row("abc")], "has_more": False}))
    assert anthropic_costs.refresh_anthropic_costs(TODAY, bad) is False
    assert _stored() == {}


def test_the_apis_data_refreshed_at_is_stored_with_the_month():
    def handler(request):
        return httpx.Response(200, json={"data": [_row("100.000000")], "has_more": False,
                                         "data_refreshed_at": "2026-11-28T09:15:00Z"})

    anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler))
    with _test_get_db() as conn:
        stored = {r["month"]: r["data_refreshed_at"] for r in conn.execute(
            "SELECT month, data_refreshed_at FROM operating_cost_usage")}
    assert stored["2026-11"] == "2026-11-28T09:15:00Z"


@pytest.mark.parametrize("raw, expected", [
    ("2026-11-28T09:15:00.123456+02:00", "2026-11-28T07:15:00Z"),
    ("2026-11-28T09:15:00", "2026-11-28T09:15:00Z"),
    ("not a time", None),
    (12345, None),
    ("", None),
])
def test_data_refreshed_at_is_normalized_or_dropped_without_failing_the_pull(raw, expected):
    def handler(request):
        return httpx.Response(200, json={"data": [_row("100.000000")], "has_more": False,
                                         "data_refreshed_at": raw})

    assert anthropic_costs.refresh_anthropic_costs(TODAY, _client(handler)) is True
    with _test_get_db() as conn:
        stored = {r["month"]: r["data_refreshed_at"] for r in conn.execute(
            "SELECT month, data_refreshed_at FROM operating_cost_usage")}
    assert stored["2026-11"] == expected
    assert _stored()["2026-11"] == 1.0
