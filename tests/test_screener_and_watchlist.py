"""Tests for Dakota Multi-Factor Stock Screener & Persistent Watchlist Engine.

Covers:
- Isolated SQLite schema initialization across dynamic DB paths
- Watchlist CRUD (add, update notes/targets, list with live enrichment, remove)
- Input validation (invalid ticker, unknown symbol, negative target price, invalid ranges)
- Multi-factor screener queries (exchange, score range, price range, only_priced, watchlist_only)
- Multi-column sorting allowlist (price, change_pct, volume, score, ticker)
- FastAPI endpoint integration (/api/stocks, /api/watchlist, /api/stocks/{ticker})
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def isolated_universe_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create an isolated SQLite DB seeded with deterministic equities for screener/watchlist tests."""
    from src.market import universe_manager

    db_file = tmp_path / "test_dakota.db"
    monkeypatch.setattr(universe_manager, "DB_PATH", db_file)
    monkeypatch.setattr(universe_manager, "_SCHEMA_ENSURED", False)
    if hasattr(universe_manager, "_ENSURED_DB_PATH"):
        monkeypatch.setattr(universe_manager, "_ENSURED_DB_PATH", None)

    universe_manager._ensure_schema()

    conn = sqlite3.connect(str(db_file))
    rows = [
        ("TCS", "Tata Consultancy Services Limited", "NSE", "main", "control", 4.0, "Low", "Clean", 3920.50, 1.45, 4250.0, 3300.0, 2100000, 0, "completed", "2026-11-28T10:00:00Z"),
        ("INFY", "Infosys Limited", "NSE", "main", "control", 6.0, "Low", "Clean", 1840.00, -0.65, 1950.0, 1350.0, 5400000, 0, "completed", "2026-11-28T10:00:00Z"),
        ("HDFCBANK", "HDFC Bank Limited", "NSE", "main", "control", 8.0, "Low", "Clean", 1720.25, 0.80, 1790.0, 1360.0, 8900000, 0, "completed", "2026-11-28T10:00:00Z"),
        ("CLOUD", "Varanium Cloud Limited", "NSE", "SME", "case", 88.0, "High", "Critical", 42.10, -4.95, 250.0, 38.0, 125000, 1, "completed", "2026-11-28T10:00:00Z"),
        ("ASRL", "Add-Shop E-Retail Limited", "BSE", "SME", "case", 74.0, "High", "Critical", 18.75, 4.98, 65.0, 12.0, 95000, 1, "completed", "2026-11-28T10:00:00Z"),
        ("MIDCAPX", "Midcap Industrial Ltd", "BSE", "main", "control", 45.0, "Elevated", "Caution", 295.00, 2.30, 340.0, 210.0, 410000, 0, "completed", "2026-11-28T10:00:00Z"),
        ("UNPRICEDCO", "Unpriced Test Corp", "NSE", "main", "control", 15.0, "Low", "Clean", None, None, None, None, None, 0, "completed", "2026-11-28T10:00:00Z"),
    ]
    conn.executemany(
        """
        INSERT INTO stock_assessments (
            ticker, name, exchange, segment, role, score, band, verdict,
            latest_price, change_pct, high_52w, low_52w, volume, is_surveillance,
            status, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()
    return db_file


def test_watchlist_crud_and_enrichment(isolated_universe_db: Path):
    """Verify adding, updating, listing with market enrichment, and removing from watchlist."""
    from src.market.watchlist import (
        add_or_update_watchlist,
        is_in_watchlist,
        list_watchlist,
        remove_from_watchlist,
    )

    # Initially empty
    empty = list_watchlist()
    assert empty["count"] == 0
    assert empty["items"] == []
    assert empty["provenance"]["is_synthetic"] is False
    assert is_in_watchlist("TCS") is False

    # Add TCS with target price and note
    added = add_or_update_watchlist(
        "tcs",
        notes="Strong FCF and deal pipeline",
        target_price=4200.0,
        alert_below=3700.0,
    )
    assert added["ticker"] == "TCS"
    assert added["target_price"] == 4200.0
    assert added["alert_below"] == 3700.0
    assert added["notes"] == "Strong FCF and deal pipeline"
    assert added["latest_price"] == 3920.50
    assert added["band"] == "Low"
    assert is_in_watchlist("TCS") is True

    # Update TCS preserves added_at while updating notes/target
    orig_added_at = added["added_at"]
    updated = add_or_update_watchlist("TCS", notes="Updated note", target_price=4300.0)
    assert updated["added_at"] == orig_added_at
    assert updated["notes"] == "Updated note"
    assert updated["target_price"] == 4300.0

    # Add CLOUD
    add_or_update_watchlist("CLOUD", notes="Watch SEBI order updates")
    listing = list_watchlist()
    assert listing["count"] == 2
    tickers = {item["ticker"] for item in listing["items"]}
    assert tickers == {"TCS", "CLOUD"}

    # Remove CLOUD
    rem = remove_from_watchlist("CLOUD")
    assert rem["deleted"] == "CLOUD"
    assert rem["removed"] is True
    assert rem["count"] == 1
    assert is_in_watchlist("CLOUD") is False


def test_watchlist_validation_rejects_bad_inputs(isolated_universe_db: Path):
    """Verify invalid tickers, unknown symbols, and negative price targets are rejected."""
    from src.market.watchlist import add_or_update_watchlist

    with pytest.raises(ValueError):
        add_or_update_watchlist("NOT A VALID TICKER!!")

    with pytest.raises(ValueError):
        add_or_update_watchlist("FAKEUNKNOWN999")

    with pytest.raises(ValueError):
        add_or_update_watchlist("TCS", target_price=-100.0)

    with pytest.raises(ValueError):
        add_or_update_watchlist("TCS", alert_above=0.0)


def test_multifactor_screener_filters_and_sorting(isolated_universe_db: Path):
    """Verify exchange, score range, price range, only_priced, watchlist_only, and sort_by."""
    from src.market.universe_manager import query_stocks
    from src.market.watchlist import add_or_update_watchlist

    # Filter by exchange = BSE
    bse = query_stocks(exchange="BSE")
    assert bse["total"] == 2
    assert {s["ticker"] for s in bse["stocks"]} == {"ASRL", "MIDCAPX"}

    # Filter by score range [40, 80]
    mid_risk = query_stocks(min_score=40.0, max_score=80.0)
    assert mid_risk["total"] == 2
    assert {s["ticker"] for s in mid_risk["stocks"]} == {"ASRL", "MIDCAPX"}

    # Filter by price range [1000, 2000]
    price_band = query_stocks(min_price=1000.0, max_price=2000.0)
    assert price_band["total"] == 2
    assert {s["ticker"] for s in price_band["stocks"]} == {"INFY", "HDFCBANK"}

    # only_priced excludes UNPRICEDCO
    priced = query_stocks(only_priced=True)
    assert priced["total"] == 6
    assert all(s["latest_price"] is not None for s in priced["stocks"])

    # Sort by price_desc
    by_price = query_stocks(only_priced=True, sort_by="price_desc")
    assert by_price["stocks"][0]["ticker"] == "TCS"
    assert by_price["stocks"][-1]["ticker"] == "ASRL"

    # Sort by change_desc
    by_change = query_stocks(only_priced=True, sort_by="change_desc")
    assert by_change["stocks"][0]["ticker"] == "ASRL"
    assert by_change["stocks"][-1]["ticker"] == "CLOUD"

    # Sort by volume_desc
    by_vol = query_stocks(only_priced=True, sort_by="volume_desc")
    assert by_vol["stocks"][0]["ticker"] == "HDFCBANK"

    # Watchlist filter + in_watchlist flag
    add_or_update_watchlist("INFY")
    add_or_update_watchlist("MIDCAPX")
    wl_only = query_stocks(watchlist_only=True)
    assert wl_only["total"] == 2
    assert wl_only["watchlist_count"] == 2
    assert {s["ticker"] for s in wl_only["stocks"]} == {"INFY", "MIDCAPX"}
    assert all(s["in_watchlist"] is True for s in wl_only["stocks"])

    # Invalid range raises ValueError
    with pytest.raises(ValueError):
        query_stocks(min_score=80.0, max_score=20.0)
    with pytest.raises(ValueError):
        query_stocks(min_price=-5.0)


def test_fastapi_screener_and_watchlist_api(isolated_universe_db: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify /api/stocks and /api/watchlist endpoints end-to-end with auth."""
    import backend.main as bmain
    from src.engine import risk_engine
    from src.market import decision_engine
    from src.security.config_guard import get_api_token

    monkeypatch.setattr(
        risk_engine,
        "assess",
        lambda tk: {"score": 8.0, "band": "Low", "verdict": "Clean", "contributions": {"coordination": 0}, "reasons": []},
    )
    monkeypatch.setattr(
        decision_engine,
        "evaluate_investment_stance",
        lambda tk, risk_data=None: {"stance": "CONSOLIDATING_WATCHLIST", "headline": "Clean", "subtext": ""},
    )

    client = TestClient(bmain.app)
    headers = {"Authorization": f"Bearer {get_api_token()}"}

    # Unauthorized request must return 401
    unauth = client.get("/api/watchlist")
    assert unauth.status_code == 401

    # Add to watchlist
    post_resp = client.post(
        "/api/watchlist",
        json={"ticker": "HDFCBANK", "notes": "Core banking holding", "target_price": 1900.0},
        headers=headers,
    )
    assert post_resp.status_code == 200
    post_data = post_resp.json()
    assert post_data["status"] == "ok"
    assert post_data["item"]["ticker"] == "HDFCBANK"
    assert post_data["item"]["target_price"] == 1900.0

    # List watchlist
    list_resp = client.get("/api/watchlist", headers=headers)
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data["count"] == 1
    assert list_data["items"][0]["ticker"] == "HDFCBANK"

    # Screener query with multi-factor filters & watchlist_only
    scr_resp = client.get(
        "/api/stocks?exchange=NSE&min_price=1500&sort=price_desc&watchlist_only=true",
        headers=headers,
    )
    assert scr_resp.status_code == 200
    scr_data = scr_resp.json()
    assert scr_data["total"] == 1
    assert scr_data["stocks"][0]["ticker"] == "HDFCBANK"
    assert scr_data["stocks"][0]["in_watchlist"] is True

    # Stock detail endpoint exposes in_watchlist flag
    detail_resp = client.get("/api/stocks/HDFCBANK", headers=headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["in_watchlist"] is True

    # Invalid filter range returns HTTP 400
    bad_resp = client.get("/api/stocks?min_score=90&max_score=10", headers=headers)
    assert bad_resp.status_code == 400

    # Delete from watchlist
    del_resp = client.delete("/api/watchlist/HDFCBANK", headers=headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["removed"] is True

    list_after = client.get("/api/watchlist", headers=headers).json()
    assert list_after["count"] == 0
