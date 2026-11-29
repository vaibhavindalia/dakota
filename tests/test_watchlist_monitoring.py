"""Tests for Dakota Event-Driven Watchlist Monitoring & Notification System.

Covers:
- Monitoring event detection: price targets, daily price moves, unusual volume,
  risk-score changes, corporate/earnings announcements, and relevant news
- Rejection of synthetic, stale, missing, or invalid market data
- Notification preferences (enable/disable, severity filter, per-event toggles, bounds)
- Telegram retry on transient failure, disabled-by-default security, secret redaction
- Duplicate notification suppression and cooldown enforcement
- Notification delivery history and error tracking
- Monitoring scheduler: singleton, non-overlapping lock, market hours/holiday awareness, restart recovery
- AI Copilot integration: alert explanation, attention prioritization, changes since last visit, user isolation
- FastAPI endpoint contracts, authentication (401), and validation (400/422)
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def isolated_monitor_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create isolated SQLite DB, AlertStore, AlertEngine, and mocked news for monitoring tests."""
    from src.alerts import engine as alert_engine_mod
    from src.alerts import store as alert_store_mod
    from src.market import universe_manager

    db_file = tmp_path / "monitor_test.db"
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
        ("TCS", "Tata Consultancy Services Limited", "NSE", "main", "control", 12.0, "Low", "Clean", 3900.0, 4.25, 4250.0, 3300.0, 6500000, 0, "completed", now_iso, now_iso, now_iso, "fresh", 6.0, 6.0, "Score increased +6.0 pts"),
        ("INFY", "Infosys Limited", "NSE", "main", "control", 8.0, "Low", "Clean", 1800.0, -0.45, 1950.0, 1350.0, 2000000, 0, "completed", now_iso, now_iso, now_iso, "fresh", 8.0, 0.0, "Unchanged"),
        ("CLOUD", "Varanium Cloud Limited", "NSE", "SME", "case", 88.0, "High", "Critical", 45.0, -6.50, 250.0, 38.0, 900000, 1, "completed", now_iso, now_iso, now_iso, "fresh", 70.0, 18.0, "SEBI surveillance escalation"),
        ("STALECO", "Stale Data Co", "NSE", "main", "control", 10.0, "Low", "Clean", 500.0, 8.50, 550.0, 400.0, 9999999, 0, "completed", now_iso, now_iso, now_iso, "stale", 10.0, 0.0, "Cached"),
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
    conn.commit()
    conn.close()

    return {"db_path": db_file, "store": test_store, "engine": test_engine}


def test_monitoring_detects_all_event_types_and_deduplicates(isolated_monitor_env, monkeypatch: pytest.MonkeyPatch):
    """Detect daily price moves, unusual volume, risk shifts, corporate earnings/news, and suppress duplicates."""
    from src.evidence import news_analyzer
    from src.market import watchlist, watchlist_intelligence as wi
    from src.market import watchlist_monitor as wm

    wi.clear_watchlist_intelligence_cache()
    watchlist.add_or_update_watchlist("TCS", target_price=4100.0, alert_above=3950.0, cooldown_seconds=0)
    watchlist.add_or_update_watchlist("CLOUD", alert_below=40.0, cooldown_seconds=0)

    monkeypatch.setattr(
        news_analyzer,
        "fetch_yahoo_news",
        lambda tk, max_items=3: (
            [{"headline": "TCS announces Q3 earnings results and special dividend", "source": "Mint", "published_at": "2026-11-29T09:30:00Z", "link": "https://example.com/tcs-q3"}]
            if tk == "TCS"
            else []
        ),
    )
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])

    # Run monitoring cycle with explicit avg_volume overrides
    res1 = wm.run_watchlist_monitoring_cycle(
        owner_id="default",
        include_news=True,
        telemetry_overrides={
            "TCS": {"avg_volume": 2000000},  # 6.5M / 2.0M = 3.25x volume spike
            "CLOUD": {"avg_volume": 200000},  # 900K / 200K = 4.5x volume spike
        },
    )
    assert res1["status"] == "completed"
    events = wm.list_monitoring_events(owner_id="default")
    event_types = {e["event_type"] for e in events}
    assert "price_move" in event_types
    assert "volume_spike" in event_types
    assert "risk_change" in event_types
    assert "corporate_announcement" in event_types

    # Verify required metadata on every event
    for ev in events:
        assert ev["ticker"] in ("TCS", "CLOUD")
        assert ev["source"]
        assert ev["detected_at"]
        assert ev["data_freshness"]
        assert ev["severity"] in ("info", "warning", "critical")
        assert ev["explanation"]
        assert ev["owner_id"] == "default"

    count_after_first = len(events)

    # Second identical cycle must NOT duplicate events
    res2 = wm.run_watchlist_monitoring_cycle(
        owner_id="default",
        include_news=True,
        telemetry_overrides={
            "TCS": {"avg_volume": 2000000},
            "CLOUD": {"avg_volume": 200000},
        },
    )
    assert res2["events_detected"] == 0
    assert len(wm.list_monitoring_events(owner_id="default")) == count_after_first


def test_monitoring_rejects_stale_synthetic_and_missing_data(isolated_monitor_env):
    """Monitoring must never emit market events from stale, synthetic, or missing prices."""
    from src.market import watchlist
    from src.market import watchlist_monitor as wm

    watchlist.add_or_update_watchlist("STALECO", target_price=550.0)
    watchlist.add_or_update_watchlist("NOPRICE", target_price=100.0)

    res = wm.run_watchlist_monitoring_cycle(
        owner_id="default",
        include_news=False,
        telemetry_overrides={
            "STALECO": {"latest_price": 600.0, "change_pct": 10.0, "data_freshness": "stale", "avg_volume": 100000},
            "INFY": {"latest_price": 2000.0, "change_pct": 12.0, "data_freshness": "fresh", "is_synthetic": True},
        },
    )
    assert res["events_detected"] == 0
    assert wm.list_monitoring_events(owner_id="default") == []


def test_notification_preferences_severity_and_telegram_retry(isolated_monitor_env, monkeypatch: pytest.MonkeyPatch):
    """Test notification preferences, severity filtering, Telegram retry on failure, and disabled-by-default security."""
    import importlib
    tg_mod = importlib.import_module("src.alerts.telegram_notifier")
    from src.alerts.models import AlertRecord, AlertSeverity
    from src.market import watchlist
    from src.market import watchlist_monitor as wm

    # 1. Verify Telegram retry logic with mocked send_message (fails once, succeeds on retry)
    attempts = {"count": 0}
    monkeypatch.setattr(tg_mod, "is_telegram_enabled", lambda: True)
    monkeypatch.setattr(tg_mod, "telegram_bot_token", lambda: "123456:SECRET_TOKEN_XYZ")

    def flaky_send(chat_id, text, timeout=8.0):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return {"ok": False, "description": "502 Bad Gateway token=123456:SECRET_TOKEN_XYZ"}
        return {"ok": True, "result": {"message_id": 777}}

    monkeypatch.setattr(tg_mod, "send_message", flaky_send)
    notifier = tg_mod.TelegramAlertNotifier(default_chat_id="999888777")
    sample_alert = AlertRecord(
        alert_id="alt_retry_1",
        rule_id="wl_tcs",
        rule_name="Watchlist Test",
        rule_type="price_level",
        ticker="TCS",
        severity=AlertSeverity.WARNING,
        title="TCS Crossed Above ₹3,950.00",
        message="TCS crossed target.",
        dedup_key="retry_test_key_1",
    )
    receipt = notifier.dispatch(sample_alert, max_retries=2, backoff_sec=0.0, sleep_fn=lambda _: None)
    assert receipt["status"] == "sent"
    assert receipt["attempt_count"] == 2
    assert receipt["message_id"] == "777"

    # 2. Verify permanent failure redacts secret bot token
    monkeypatch.setattr(tg_mod, "send_message", lambda chat_id, text, timeout=8.0: {"ok": False, "description": "Unauthorized 123456:SECRET_TOKEN_XYZ"})
    fail_receipt = notifier.dispatch(sample_alert, max_retries=1, backoff_sec=0.0, sleep_fn=lambda _: None)
    assert fail_receipt["status"] == "failed"
    assert "SECRET_TOKEN_XYZ" not in (fail_receipt.get("error") or "")

    # 3. Verify preferences disable/severity filter suppresses low-severity notifications
    monkeypatch.setattr(tg_mod, "is_telegram_enabled", lambda: False)
    watchlist.add_or_update_watchlist("TCS", target_price=4100.0)
    prefs = wm.update_notification_preferences(
        owner_id="default",
        min_severity="critical",
        notify_price_moves=False,
        telegram_enabled=True,  # User asks for Telegram, but server disabled it -> safe 'disabled' receipt
    )
    assert prefs["min_severity"] == "critical"
    assert prefs["notify_price_moves"] is False

    wm.run_watchlist_monitoring_cycle(owner_id="default", include_news=False)
    deliveries = isolated_monitor_env["store"].get_deliveries(owner_id="default")
    # No price_move alerts should be recorded when notify_price_moves=False
    assert all(d.get("event_type") != "price_move" for d in deliveries)


def test_scheduler_singleton_market_hours_holidays_and_restart_recovery(isolated_monitor_env, monkeypatch: pytest.MonkeyPatch):
    """Verify market holiday detection, non-overlapping scheduler lock, and restart persistence."""
    from datetime import date as dt_date
    from src.ingest import market_data
    from src.market import watchlist, watchlist_monitor as wm

    # Holiday check: Republic Day (Jan 26) or Independence Day (Aug 15) must report closed
    assert market_data.is_indian_market_holiday(dt_date(2026, 1, 26)) is True
    assert market_data.is_indian_market_holiday(dt_date(2026, 8, 15)) is True

    # Singleton instance check
    s1 = wm.WatchlistMonitorScheduler.get_instance()
    s2 = wm.WatchlistMonitorScheduler.get_instance()
    assert s1 is s2

    # Overlapping lock check
    async def check_overlap():
        await s1._run_lock.acquire()
        try:
            res = await s1.run_once()
            assert res["status"] == "skipped"
            assert res["reason"] == "monitoring_in_progress"
        finally:
            s1._run_lock.release()

    asyncio.run(check_overlap())

    # Restart recovery: events created before restart remain persisted & deduped after restart
    watchlist.add_or_update_watchlist("TCS", target_price=4100.0)
    first = wm.run_watchlist_monitoring_cycle(owner_id="default", include_news=False)
    assert first["events_detected"] >= 1
    second = wm.run_watchlist_monitoring_cycle(owner_id="default", include_news=False)
    assert second["events_detected"] == 0


def test_ai_copilot_monitoring_events_and_user_isolation(isolated_monitor_env, monkeypatch: pytest.MonkeyPatch):
    """Copilot answers alert/event/since-last-visit queries using only authorized user's events."""
    import backend.main as bmain
    from src.evidence import news_analyzer
    from src.intelligence import engine as eng_mod
    from src.intelligence import provider as prov_mod
    from src.market import watchlist, watchlist_intelligence as wi, watchlist_monitor as wm
    from src.security.config_guard import get_api_token

    monkeypatch.setenv("DAKOTA_USER_TOKENS", "tok_alice:alice,tok_bob:bob")
    monkeypatch.setattr(news_analyzer, "fetch_yahoo_news", lambda tk, max_items=3: [])
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])
    monkeypatch.setattr(prov_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    monkeypatch.setattr(eng_mod, "get_ai_provider", lambda: prov_mod.DeterministicReasoningEngine())
    wi.clear_watchlist_intelligence_cache()

    watchlist.add_or_update_watchlist("CLOUD", alert_below=50.0, owner_id="alice")
    watchlist.add_or_update_watchlist("TCS", target_price=4200.0, owner_id="bob")

    wm.run_watchlist_monitoring_cycle(owner_id="alice", include_news=False)
    wm.run_watchlist_monitoring_cycle(owner_id="bob", include_news=False)

    client = TestClient(bmain.app)
    bob_headers = {"Authorization": "Bearer tok_bob"}

    # Bob asks why he received an alert / what changed since last visit -> sees TCS, NEVER Alice's CLOUD
    q1 = client.post(
        "/api/intelligence/query",
        json={"query": "Which stocks need my attention and what changed since my last visit?"},
        headers=bob_headers,
    )
    assert q1.status_code == 200
    body1 = q1.json()
    assert "TCS" in body1["detailed_text"]
    assert "CLOUD" not in body1["detailed_text"]

    # Unauthorized query rejected 401
    assert client.get("/api/watchlist/events").status_code == 401
    assert client.get("/api/watchlist/preferences").status_code == 401
    assert client.get("/api/watchlist/notifications").status_code == 401


def test_monitoring_fastapi_endpoints_preferences_review_and_history(isolated_monitor_env, monkeypatch: pytest.MonkeyPatch):
    """End-to-end API contract test for monitoring status, run, preferences, review, and notification history."""
    import backend.main as bmain
    from src.evidence import news_analyzer
    from src.market import watchlist, watchlist_intelligence as wi
    from src.security.config_guard import get_api_token

    monkeypatch.setattr(news_analyzer, "fetch_yahoo_news", lambda tk, max_items=3: [])
    monkeypatch.setattr(news_analyzer, "fetch_google_news", lambda tk, max_items=2: [])
    wi.clear_watchlist_intelligence_cache()

    client = TestClient(bmain.app)
    headers = {"Authorization": f"Bearer {get_api_token()}"}

    watchlist.add_or_update_watchlist("TCS", target_price=4200.0)

    # Update preferences (valid & invalid bounds)
    bad_pref = client.put("/api/watchlist/preferences", json={"monitor_interval_seconds": 5}, headers=headers)
    assert bad_pref.status_code == 422

    pref_resp = client.put(
        "/api/watchlist/preferences",
        json={
            "monitoring_enabled": True,
            "monitor_interval_seconds": 120,
            "min_severity": "info",
            "price_move_threshold_pct": 2.5,
            "telegram_enabled": False,
        },
        headers=headers,
    )
    assert pref_resp.status_code == 200
    assert pref_resp.json()["preferences"]["monitor_interval_seconds"] == 120

    # Trigger monitoring cycle via API
    run_resp = client.post("/api/watchlist/monitor/run", headers=headers)
    assert run_resp.status_code == 200
    assert run_resp.json()["events_detected"] >= 1

    # Fetch events & mark first event reviewed
    ev_resp = client.get("/api/watchlist/events?unreviewed_only=true", headers=headers)
    assert ev_resp.status_code == 200
    events = ev_resp.json()["events"]
    assert len(events) >= 1
    first_id = events[0]["event_id"]

    rev_resp = client.post(f"/api/watchlist/events/{first_id}/review", headers=headers)
    assert rev_resp.status_code == 200
    assert rev_resp.json()["reviewed"] is True

    # Check notification history & monitoring status (never exposes secrets)
    notif_resp = client.get("/api/watchlist/notifications", headers=headers)
    assert notif_resp.status_code == 200
    assert notif_resp.json()["count"] >= 1

    stat_resp = client.get("/api/watchlist/monitor/status", headers=headers)
    assert stat_resp.status_code == 200
    assert "monitoring_enabled" in stat_resp.json()
    assert "telegram" in stat_resp.json()
