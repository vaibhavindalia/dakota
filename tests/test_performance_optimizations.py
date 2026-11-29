"""Targeted unit and contract tests verifying Dakota performance optimizations."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import src.alerts.store as st_mod
import src.ingest.market_data as md
import src.market.universe_manager as um
from src.alerts.models import AlertRecord, AlertSeverity, AlertStatus
from src.intelligence.provider import clear_ai_provider_cache, get_ai_provider
from src.market.db_utils import open_sqlite_connection, reset_wal_cache


def test_sqlite_wal_and_composite_indexes_eliminate_temp_sort_btrees(tmp_path):
    """Verify WAL PRAGMA and composite indexes remove TEMP B-TREE sorts on hot queries."""
    db_file = tmp_path / "perf_test.db"
    reset_wal_cache()

    orig_db = um.DB_PATH
    orig_store = st_mod.alert_store
    try:
        um.DB_PATH = db_file
        um._SCHEMA_ENSURED = False
        um._ENSURED_DB_PATH = None
        um._ensure_schema()

        store = st_mod.AlertStore(db_path=db_file)
        st_mod.alert_store = store

        conn = open_sqlite_connection(db_file)
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        plan_screener = [
            tuple(r)
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT s.ticker FROM stock_assessments s "
                "LEFT JOIN watchlist w ON s.ticker = w.ticker AND w.owner_id = 'default' "
                "ORDER BY s.score DESC, s.ticker ASC LIMIT 50"
            ).fetchall()
        ]
        plan_alerts_tk = [
            tuple(r)
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM alerts WHERE ticker = 'RELIANCE' ORDER BY created_at DESC LIMIT 8"
            ).fetchall()
        ]
        plan_alerts_st = [
            tuple(r)
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM alerts WHERE status = 'active' ORDER BY created_at DESC LIMIT 50"
            ).fetchall()
        ]
        conn.close()

        assert not any("TEMP B-TREE" in str(r) for r in plan_screener)
        assert not any("TEMP B-TREE" in str(r) for r in plan_alerts_tk)
        assert not any("TEMP B-TREE" in str(r) for r in plan_alerts_st)
    finally:
        um.DB_PATH = orig_db
        um._SCHEMA_ENSURED = False
        um._ENSURED_DB_PATH = None
        st_mod.alert_store = orig_store


def test_batch_risk_history_and_alerts_match_single_ticker_queries(tmp_path):
    """Verify batched SQLite queries match single-ticker outputs cleanly."""
    db_file = tmp_path / "batch_test.db"
    reset_wal_cache()

    orig_db = um.DB_PATH
    orig_store = st_mod.alert_store
    try:
        um.DB_PATH = db_file
        um._SCHEMA_ENSURED = False
        um._ENSURED_DB_PATH = None
        um._ensure_schema()
        store = st_mod.AlertStore(db_path=db_file)
        st_mod.alert_store = store

        conn = um._get_connection()
        for idx in range(5):
            conn.execute(
                "INSERT INTO stock_risk_history (ticker, score, band, verdict, calculated_at, score_change) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("INFY", 40.0 + idx, "Elevated", "ok", f"2026-11-2{idx}T10:00:00Z", float(idx)),
            )
        conn.execute(
            "INSERT INTO stock_risk_history (ticker, score, band, verdict, calculated_at, score_change) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("TCS", 22.0, "Low", "clean", "2026-11-29T10:00:00Z", 0.0),
        )
        conn.commit()
        conn.close()

        for idx in range(4):
            store.save_alert(
                AlertRecord(
                    alert_id=f"AL_{idx}",
                    rule_id="r1",
                    rule_name="Test",
                    rule_type="price_above",
                    ticker="INFY",
                    severity=AlertSeverity.WARNING,
                    status=AlertStatus.ACTIVE,
                    title=f"Alert {idx}",
                    message="Triggered",
                    created_at=f"2026-11-2{idx}T12:00:00Z",
                    dedup_key=f"dedup_AL_{idx}",
                    data_freshness="fresh",
                )
            )

        hist_batch = um.get_stock_risk_history_batch(["INFY", "TCS", "WIPRO"], limit_per_ticker=3)
        assert len(hist_batch["INFY"]) == 3
        assert hist_batch["INFY"][0]["score"] == 44.0
        assert len(hist_batch["TCS"]) == 1
        assert hist_batch["WIPRO"] == []

        alerts_batch = store.get_alerts_for_tickers(["INFY", "WIPRO"], limit_per_ticker=2)
        assert len(alerts_batch["INFY"]) == 2
        assert alerts_batch["INFY"][0].alert_id == "AL_3"
        assert alerts_batch["WIPRO"] == []
    finally:
        um.DB_PATH = orig_db
        um._SCHEMA_ENSURED = False
        um._ENSURED_DB_PATH = None
        st_mod.alert_store = orig_store


def test_fetch_ohlcv_singleflight_deduplicates_concurrent_symbol_requests(monkeypatch):
    """Concurrent fetch_ohlcv calls for the same uncached symbol trigger only ONE yfinance fetch."""
    call_count = 0
    call_lock = threading.Lock()

    sample_idx = pd.date_range("2026-10-01", periods=5, freq="D")
    sample_hist = pd.DataFrame(
        {
            "Open": [100.0, 101.0, 102.0, 103.0, 104.0],
            "High": [105.0, 106.0, 107.0, 108.0, 109.0],
            "Low": [99.0, 100.0, 101.0, 102.0, 103.0],
            "Close": [102.0, 103.0, 104.0, 105.0, 106.0],
            "Volume": [1000, 1100, 1200, 1300, 1400],
        },
        index=sample_idx,
    )

    class _FakeTicker:
        def __init__(self, symbol: str):
            self.symbol = symbol

        def history(self, **_kwargs):
            nonlocal call_count
            time.sleep(0.08)
            with call_lock:
                call_count += 1
            return sample_hist

    import yfinance as yf

    monkeypatch.setattr(yf, "Ticker", _FakeTicker)
    with md._FAILED_FETCH_LOCK:
        md._FAILED_FETCH_CACHE.pop("TESTSF", None)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda _: md.fetch_ohlcv("TESTSF", date(2026, 10, 1), date(2026, 10, 5)),
                range(4),
            )
        )

    assert call_count == 1
    assert all(len(df) == 5 for df in results)


def test_ai_provider_singleton_cache_reuses_client_instances(monkeypatch):
    """get_ai_provider reuses initialized provider objects across identical env configurations."""
    clear_ai_provider_cache()
    monkeypatch.setenv("DAKOTA_ENABLE_LOCAL_QWEN", "0")
    monkeypatch.setenv("AI_PROVIDER_PRIORITY", "builtin")

    p1 = get_ai_provider()
    p2 = get_ai_provider()
    assert p1 is p2

    clear_ai_provider_cache()
    p3 = get_ai_provider()
    assert p3 is not p1
