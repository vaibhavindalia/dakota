"""Tests for Dakota Watchlist Intelligence Engine: Price Alerts, Event Intelligence & AI Copilot RAG.

Covers:
- Above-target and below-target price crossings
- Price gaps across thresholds
- Initial-add beyond threshold suppression (no false fire on arming)
- Duplicate alert prevention and dedup keys
- Cooldown enforcement and automatic re-arming on pullback
- Stale, synthetic, and missing price guards
- Alert persistence and acknowledgement
- Multiple watchlisted stocks evaluation
- Normalized watchlist event intelligence & missing-news handling
- AI Copilot bounded watchlist retrieval, empty watchlist, and citations
- FastAPI endpoint integration & unauthorized access rejection (401)
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, AlertStore, AlertEngine, and external news calls for deterministic tests."""
    from src.alerts import engine as alert_engine_mod
    from src.alerts import store as alert_store_mod
    from src.market import universe_manager

    db_file = tmp_path / "watchlist_intel.db"
    monkeypatch.setattr(universe_manager, "DB_PATH", db_file)
    monkeypatch.setattr(universe_manager, "_SCHEMA_ENSURED", False)
    if hasattr(universe_manager, "_ENSURED_DB_PATH"):
        monkeypatch.setattr(universe_manager, "_ENSURED_DB_PATH", None)
    universe_manager._ensure_schema()

    test_store = alert_store_mod.AlertStore(db_path=db_file)
    test_engine = alert_engine_mod.AlertEngine(store=test_store)
    monkeypatch.setattr(alert_store_mod, "alert_store", test_store)
    monkeypatch.setattr(alert_engine_mod, "alert_engine", test_engine)

    conn = sqlite3.connect(str(db_file))
    now_iso = datetime.now(timezone.utc).isoformat()
    stocks = [
        ("TCS", "Tata Consultancy Services Limited", "NSE", "main", "control", 12.0, "Low", "Clean", 3900.0, 0.85, 4250.0, 3300.0, 2100000, 0, "completed", now_iso, now_iso, now_iso, "fresh", 6.0, 6.0, "Score increased by +6.0 pts"),
        ("INFY", "Infosys Limited", "NSE", "main", "control", 8.0, "Low", "Clean", 1800.0, -1.20, 1950.0, 1350.0, 4200000, 0, "completed", now_iso, now_iso, now_iso, "fresh", 8.0, 0.0, "Unchanged"),
        ("CLOUD", "Varanium Cloud Limited", "NSE", "SME", "case", 88.0, "High", "Critical", 45.0, -4.90, 250.0, 38.0, 180000, 1, "completed", now_iso, now_iso, now_iso, "fresh", 70.0, 18.0, "Surveillance order escalation"),
        ("STALECO", "Stale Data Co", "NSE", "main", "control", 10.0, "Low", "Clean", 500.0, 0.5, 550.0, 400.0, 100000, 0, "completed", now_iso, now_iso, now_iso, "stale", 10.0, 0.0, "Cached"),
        ("NOPRICE", "No Price Corp", "NSE", "main", "control", 15.0, "Low", "Clean", None, None, None, None, None, 0, "completed", now_iso, now_iso, None, "unavailable", 15.0, 0.0, "No price"),
    ]
    conn.executemany(
        """
        INSERT INTO stock_assessments (
            ticker, name, exchange, segment, role, score, band, verdict,
            latest_price, change_pct, high_52w, low_52w, volume, is_surveillance,
            status, updated_at, calculated_at, market_data_as_of, data_freshness,
            previous_score, score_change, change_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        stocks,
    )
    conn.execute(
        """
        INSERT INTO stock_risk_history (
            ticker, score, band, verdict, market_data_as_of, calculated_at,
            data_freshness, score_change, change_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("CLOUD", 88.0, "High", "Critical", now_iso, now_iso, "fresh", 18.0, "Surveillance order escalation"),
    )
    conn.commit()
    conn.close()

    return {"db_path": db_file, "store": test_store, "engine": test_engine}


def _fresh_tick(price: float, ts: str | None = None, change_pct: float = 1.0) -> dict[str, Any]:
    t = ts or datetime.now(timezone.utc).isoformat()
    return {
        "latest_price": price,
        "change_pct": change_pct,
        "data_freshness": "fresh",
        "is_synthetic": False,
        "market_event_timestamp": t,
        "observation_timestamp": t,
        "retrieved_at": t,
    }


def test_above_and_below_crossing_and_initial_arm_suppression(isolated_env):
    """Initial add beyond threshold must NOT trigger; real upward/downward crossings must trigger."""
    from src.market.watchlist import add_or_update_watchlist
    engine = isolated_env["engine"]

    # TCS starts at 3900.0; alert_above=3800 is ALREADY exceeded -> must NOT trigger initially
    add_or_update_watchlist("TCS", alert_above=3800.0, alert_below=3700.0)
    initial_alerts = engine.evaluate_watchlist_alerts(
        "TCS", _fresh_tick(3910.0, ts="2026-11-29T10:00:00+00:00")
    )
    assert initial_alerts == []

    # Now set alert_above=3950, alert_below=3850 while price is 3900 (strictly inside corridor)
    add_or_update_watchlist("TCS", alert_above=3950.0, alert_below=3850.0, cooldown_seconds=0)
    inside = engine.evaluate_watchlist_alerts("TCS", _fresh_tick(3920.0, ts="2026-11-29T10:01:00+00:00"))
    assert inside == []

    # Cross above 3950
    crossed_up = engine.evaluate_watchlist_alerts("TCS", _fresh_tick(3960.0, ts="2026-11-29T10:02:00+00:00"))
    assert len(crossed_up) == 1
    assert crossed_up[0].ticker == "TCS"
    assert crossed_up[0].threshold_value == 3950.0
    assert crossed_up[0].trigger_value == 3960.0
    assert "above" in crossed_up[0].title.lower()

    # Staying above (3980) must NOT duplicate
    still_above = engine.evaluate_watchlist_alerts("TCS", _fresh_tick(3980.0, ts="2026-11-29T10:03:00+00:00"))
    assert still_above == []

    # Cross below 3850 (price gap down from 3980 -> 3820)
    gapped_down = engine.evaluate_watchlist_alerts("TCS", _fresh_tick(3820.0, ts="2026-11-29T10:04:00+00:00"))
    assert len(gapped_down) == 1
    assert gapped_down[0].threshold_value == 3850.0
    assert gapped_down[0].trigger_value == 3820.0
    assert "below" in gapped_down[0].title.lower()


def test_price_gap_duplicate_cooldown_and_rearming(isolated_env):
    """Verify gap crossing, duplicate suppression, cooldown gating, and pullback re-arming."""
    from src.market.watchlist import add_or_update_watchlist
    engine = isolated_env["engine"]
    store = isolated_env["store"]

    # INFY starts at 1800.0; set alert_above=1850.0 with 300s cooldown
    add_or_update_watchlist("INFY", alert_above=1850.0, cooldown_seconds=300)

    # Gap up from 1800 -> 1910 crosses 1850
    t1 = "2026-11-29T10:05:00+00:00"
    fired1 = engine.evaluate_watchlist_alerts("INFY", _fresh_tick(1910.0, ts=t1))
    assert len(fired1) == 1

    # Duplicate tick at exact same timestamp/value is suppressed
    dup = engine.evaluate_watchlist_alerts("INFY", _fresh_tick(1910.0, ts=t1))
    assert dup == []

    # Pullback below 1850 re-arms the alert state
    t2 = "2026-11-29T10:06:00+00:00"
    pullback = engine.evaluate_watchlist_alerts("INFY", _fresh_tick(1830.0, ts=t2))
    assert pullback == []

    # Immediate cross back above within 300s cooldown is suppressed by cooldown
    t3 = "2026-11-29T10:07:00+00:00"
    suppressed = engine.evaluate_watchlist_alerts("INFY", _fresh_tick(1865.0, ts=t3))
    assert suppressed == []

    # Simulate cooldown expiry by updating above_last_triggered_at 10 minutes ago & pulling back then crossing
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
    conn = sqlite3.connect(str(isolated_env["db_path"]))
    conn.execute(
        "UPDATE watchlist SET above_last_triggered_at = ?, above_triggered = 0, baseline_price = 1830.0 WHERE ticker = 'INFY'",
        (old_ts,),
    )
    conn.commit()
    conn.close()

    t4 = "2026-11-29T10:15:00+00:00"
    fired2 = engine.evaluate_watchlist_alerts("INFY", _fresh_tick(1870.0, ts=t4))
    assert len(fired2) == 1
    assert len(store.get_alerts(ticker="INFY")) == 2


def test_stale_synthetic_and_missing_prices_never_trigger(isolated_env):
    """Stale, synthetic, and missing prices must never trigger watchlist alerts."""
    from src.market.watchlist import add_or_update_watchlist
    engine = isolated_env["engine"]

    add_or_update_watchlist("STALECO", alert_above=520.0, cooldown_seconds=0)
    stale_res = engine.evaluate_watchlist_alerts(
        "STALECO",
        {"latest_price": 560.0, "data_freshness": "stale", "is_synthetic": False, "market_event_timestamp": "2026-11-29T09:00:00+00:00"},
    )
    assert stale_res == []

    synth_res = engine.evaluate_watchlist_alerts(
        "STALECO",
        {"latest_price": 560.0, "data_freshness": "fresh", "is_synthetic": True, "market_event_timestamp": "2026-11-29T09:05:00+00:00"},
    )
    assert synth_res == []

    add_or_update_watchlist("NOPRICE", alert_above=100.0, cooldown_seconds=0)
    missing_res = engine.evaluate_watchlist_alerts(
        "NOPRICE",
        {"latest_price": None, "data_freshness": "unavailable", "is_synthetic": False},
    )
    assert missing_res == []


def test_multiple_watchlisted_stocks_and_acknowledgement(isolated_env):
    """Evaluate multiple watchlisted equities together and verify alert acknowledgement."""
    from src.market.watchlist import add_or_update_watchlist
    from src.alerts.models import AlertStatus
    engine = isolated_env["engine"]
    store = isolated_env["store"]

    add_or_update_watchlist("TCS", alert_above=3950.0, cooldown_seconds=0)
    add_or_update_watchlist("CLOUD", alert_below=40.0, cooldown_seconds=0)

    # Simulate price updates in stock_assessments
    conn = sqlite3.connect(str(isolated_env["db_path"]))
    now_iso = datetime.now(timezone.utc).isoformat()
    conn.execute("UPDATE stock_assessments SET latest_price = 3975.0, data_freshness = 'fresh', market_data_as_of = ? WHERE ticker = 'TCS'", (now_iso,))
    conn.execute("UPDATE stock_assessments SET latest_price = 37.5, data_freshness = 'fresh', market_data_as_of = ? WHERE ticker = 'CLOUD'", (now_iso,))
    conn.commit()
    conn.close()

    alerts = engine.evaluate_all_watchlist_alerts()
    assert len(alerts) == 2
    assert {a.ticker for a in alerts} == {"TCS", "CLOUD"}

    # Acknowledge one alert
    ok = store.update_alert_status(alerts[0].alert_id, AlertStatus.ACKNOWLEDGED)
    assert ok is True
    fetched = store.get_alert(alerts[0].alert_id)
    assert fetched is not None
    assert fetched.status == AlertStatus.ACKNOWLEDGED
    assert fetched.acknowledged_at is not None


def test_watchlist_event_intelligence_and_missing_news(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """Build normalized watchlist intelligence context with news and handle offline/missing news cleanly."""
    from src.market.watchlist import add_or_update_watchlist
    from src.market import watchlist_intelligence as wi

    wi.clear_watchlist_intelligence_cache()
    add_or_update_watchlist("TCS", target_price=4000.0, alert_above=3950.0)
    add_or_update_watchlist("CLOUD", alert_below=40.0)

    # Mock Yahoo/Google news: TCS has 1 headline, CLOUD fails/returns empty
    from src.evidence import news_analyzer
    monkeypatch.setattr(
        news_analyzer,
        "fetch_yahoo_news",
        lambda tk, max_items=3: (
            [{"headline": "TCS signs multi-year European banking transformation deal", "source": "Reuters", "published_at": "2026-11-29T08:00:00Z", "link": "https://example.com/tcs"}]
            if tk == "TCS"
            else (_ for _ in ()).throw(RuntimeError("network offline"))
        ),
    )
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])

    ctx = wi.build_watchlist_intelligence_context(include_news=True)
    assert ctx["count"] == 2
    assert ctx["provenance"]["is_synthetic"] is False
    assert any(ev["event_type"] == "news" and ev["ticker"] == "TCS" for ev in ctx["events"])
    assert any(ev["event_type"] == "risk_change" and ev["ticker"] == "CLOUD" for ev in ctx["events"])

    cloud_item = next(i for i in ctx["items"] if i["ticker"] == "CLOUD")
    assert cloud_item["news_status"] == "unavailable"
    assert cloud_item["score_change"] == 18.0
    tcs_item = next(i for i in ctx["items"] if i["ticker"] == "TCS")
    assert tcs_item["news_status"] == "available"
    assert tcs_item["target_proximity"]["target_distance_pct"] is not None


def test_ai_copilot_watchlist_retrieval_isolation_and_empty_state(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """Copilot must retrieve bounded watchlist evidence, cite sources, and handle empty watchlists."""
    from src.intelligence.engine import IntelligenceEngine
    from src.intelligence.models import IntelligenceQuery
    from src.intelligence.retriever import IntelligenceRetriever
    from src.evidence import news_analyzer
    from src.market import watchlist_intelligence as wi

    monkeypatch.setattr(news_analyzer, "fetch_yahoo_news", lambda tk, max_items=3: [])
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])
    wi.clear_watchlist_intelligence_cache()

    retriever = IntelligenceRetriever()
    engine = IntelligenceEngine()

    # 1. Empty watchlist returns explicit empty-watchlist evidence (no hallucinated stocks)
    empty_ev = retriever.retrieve("What happened to my watchlist today?")
    assert len(empty_ev) >= 1
    assert "empty" in empty_ev[0].snippet.lower() or "0" in empty_ev[0].snippet

    # 2. Populated watchlist retrieves ONLY tracked stocks (bounded), NOT untracked INFY/STALECO
    from src.market.watchlist import add_or_update_watchlist
    add_or_update_watchlist("TCS", target_price=4000.0, alert_above=3950.0)
    add_or_update_watchlist("CLOUD", alert_below=40.0)
    wi.clear_watchlist_intelligence_cache()

    ev_items = retriever.retrieve("Which watchlisted stocks experienced significant risk changes?")
    assert len(ev_items) >= 2
    entity_ids = {e.entity_id for e in ev_items if e.entity_id}
    assert "TCS" in entity_ids or "CLOUD" in entity_ids
    assert "STALECO" not in entity_ids

    # Force deterministic offline provider to verify grounded answer synthesis without LLM cost
    from src.intelligence import provider as prov_mod
    monkeypatch.setattr(prov_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    from src.intelligence import engine as eng_mod
    monkeypatch.setattr(eng_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())

    ans = engine.process_query(
        IntelligenceQuery(query="Summarize the most important news and risk changes affecting my watchlist.")
    )
    assert ans.citations
    assert any(t in ans.detailed_text for t in ("TCS", "CLOUD"))
    assert "[E1]" in ans.detailed_text
    assert ans.unknowns_and_limitations


def test_fastapi_watchlist_intelligence_and_auth_enforcement(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """Verify /api/watchlist/intelligence, /api/watchlist/evaluate, and 401 auth enforcement."""
    import backend.main as bmain
    from src.evidence import news_analyzer
    from src.market import watchlist_intelligence as wi
    from src.security.config_guard import get_api_token

    monkeypatch.setattr(news_analyzer, "fetch_yahoo_news", lambda tk, max_items=3: [])
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])
    wi.clear_watchlist_intelligence_cache()

    client = TestClient(bmain.app)
    headers = {"Authorization": f"Bearer {get_api_token()}"}

    # Unauthorized checks
    assert client.get("/api/watchlist/intelligence").status_code == 401
    assert client.post("/api/watchlist/evaluate").status_code == 401

    # Add TCS with alert_above=3950
    add_resp = client.post(
        "/api/watchlist",
        json={"ticker": "TCS", "target_price": 4100.0, "alert_above": 3950.0, "notes": "Breakout watch"},
        headers=headers,
    )
    assert add_resp.status_code == 200

    # Push TCS price past 3950 in DB
    conn = sqlite3.connect(str(isolated_env["db_path"]))
    now_iso = datetime.now(timezone.utc).isoformat()
    conn.execute("UPDATE stock_assessments SET latest_price = 3985.0, data_freshness = 'fresh', market_data_as_of = ? WHERE ticker = 'TCS'", (now_iso,))
    conn.commit()
    conn.close()

    # Evaluate alerts via API
    eval_resp = client.post("/api/watchlist/evaluate", headers=headers)
    assert eval_resp.status_code == 200
    eval_data = eval_resp.json()
    assert eval_data["alerts_generated"] == 1
    alert_id = eval_data["alerts"][0]["alert_id"]

    # Fetch intelligence feed via API
    wi.clear_watchlist_intelligence_cache()
    intel_resp = client.get("/api/watchlist/intelligence", headers=headers)
    assert intel_resp.status_code == 200
    intel_data = intel_resp.json()
    assert intel_data["count"] == 1
    assert len(intel_data["alerts"]) == 1
    assert intel_data["alerts"][0]["alert_id"] == alert_id

    # Acknowledge alert via existing /api/alerts/{id}/acknowledge
    ack_resp = client.post(f"/api/alerts/{alert_id}/acknowledge", headers=headers)
    assert ack_resp.status_code == 200
    assert ack_resp.json()["alert_status"] == "acknowledged"


def test_cross_user_watchlist_authorization_isolation(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """Ensure one authenticated user's private watchlist cannot leak to another user or spoofed context."""
    import backend.main as bmain
    from src.evidence import news_analyzer
    from src.intelligence import engine as eng_mod
    from src.intelligence import provider as prov_mod
    from src.market import watchlist_intelligence as wi

    monkeypatch.setenv("DAKOTA_USER_TOKENS", "tok_alice_secret:alice,tok_bob_secret:bob")
    monkeypatch.setattr(news_analyzer, "fetch_yahoo_news", lambda tk, max_items=3: [])
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])
    monkeypatch.setattr(prov_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    monkeypatch.setattr(eng_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    wi.clear_watchlist_intelligence_cache()

    client = TestClient(bmain.app)
    alice_headers = {"Authorization": "Bearer tok_alice_secret"}
    bob_headers = {"Authorization": "Bearer tok_bob_secret"}

    assert client.post("/api/watchlist", json={"ticker": "CLOUD", "target_price": 60.0}, headers=alice_headers).status_code == 200
    assert client.post("/api/watchlist", json={"ticker": "INFY", "target_price": 1950.0}, headers=bob_headers).status_code == 200

    # Bob's watchlist and intelligence contain only INFY, never CLOUD
    bob_wl = client.get("/api/watchlist", headers=bob_headers).json()
    assert [i["ticker"] for i in bob_wl["items"]] == ["INFY"]

    bob_intel = client.get("/api/watchlist/intelligence", headers=bob_headers).json()
    assert [i["ticker"] for i in bob_intel["items"]] == ["INFY"]

    # Even if Bob attempts to spoof active_context to Alice's owner_id, Copilot only retrieves Bob's INFY
    spoof_resp = client.post(
        "/api/intelligence/query",
        json={
            "query": "Summarize my watchlist stocks and target prices.",
            "active_context": {
                "authorized_owner_id": "alice",
                "watchlist_owner_id": "alice",
                "requested_owner_id": "alice",
            },
        },
        headers=bob_headers,
    )
    assert spoof_resp.status_code == 200
    body = spoof_resp.json()
    assert "INFY" in body["detailed_text"]
    assert "CLOUD" not in body["detailed_text"]


def test_stale_intelligence_and_legacy_watchlist_migration(isolated_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify stale watchlist freshness surfaces in limitations and legacy schema migrates safely."""
    from src.evidence import news_analyzer
    from src.intelligence import engine as eng_mod
    from src.intelligence import provider as prov_mod
    from src.intelligence.models import IntelligenceQuery
    from src.market import universe_manager, watchlist, watchlist_intelligence as wi

    monkeypatch.setattr(news_analyzer, "fetch_yahoo_news", lambda tk, max_items=3: [])
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])
    monkeypatch.setattr(prov_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    monkeypatch.setattr(eng_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    wi.clear_watchlist_intelligence_cache()

    watchlist.add_or_update_watchlist("STALECO", target_price=550.0)
    ctx = wi.build_watchlist_intelligence_context(include_news=False)
    assert ctx["freshness_summary"]["stale"] == 1

    engine = eng_mod.IntelligenceEngine()
    ans = engine.process_query(IntelligenceQuery(query="What happened to my watchlist today?"))
    assert any("stale" in lim.lower() for lim in ans.unknowns_and_limitations)

    # Legacy watchlist migration (without owner_id / baseline_price) preserves existing rows
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute("CREATE TABLE stock_assessments (ticker TEXT PRIMARY KEY, name TEXT, exchange TEXT, segment TEXT, role TEXT, score REAL, band TEXT, verdict TEXT, latest_price REAL, change_pct REAL, high_52w REAL, low_52w REAL, volume INTEGER, is_surveillance INTEGER, status TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO stock_assessments (ticker, name, exchange) VALUES ('TCS', 'TCS Ltd', 'NSE')")
    conn.execute("CREATE TABLE watchlist (ticker TEXT PRIMARY KEY, notes TEXT DEFAULT '', target_price REAL, alert_above REAL, alert_below REAL, added_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    conn.execute("INSERT INTO watchlist (ticker, notes, target_price, added_at, updated_at) VALUES ('TCS', 'Keep long term', 4200.0, '2026-10-01T00:00:00Z', '2026-10-01T00:00:00Z')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(universe_manager, "DB_PATH", legacy_db)
    monkeypatch.setattr(universe_manager, "_SCHEMA_ENSURED", False)
    monkeypatch.setattr(universe_manager, "_ENSURED_DB_PATH", None)
    universe_manager._ensure_schema()

    migrated = watchlist.list_watchlist(owner_id="default")
    assert migrated["count"] == 1
    assert migrated["items"][0]["ticker"] == "TCS"
    assert migrated["items"][0]["target_price"] == 4200.0
    assert migrated["items"][0]["notes"] == "Keep long term"
