"""Universe Manager: High-performance access and sync for 2,615+ Indian stocks.

Maintains SQLite persistence in `data/dakota.db` for instant querying (<5ms),
supports debounced live search, segment filtering, pagination, and on-demand risk scoring.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[2]
DB_PATH = BASE_DIR / "data" / "dakota.db"

logger = logging.getLogger(__name__)
_SCHEMA_ENSURED = False
_ENSURED_DB_PATH: Path | None = None
_KNOWN_UNIVERSE_SYMBOLS: set[str] | None = None


def _get_known_universe_symbols() -> set[str]:
    """Load authoritative symbol allowlist from local universe CSVs and surveillance registry."""
    global _KNOWN_UNIVERSE_SYMBOLS
    if _KNOWN_UNIVERSE_SYMBOLS is not None:
        return _KNOWN_UNIVERSE_SYMBOLS
    symbols: set[str] = set()
    try:
        import csv
        for fname in ("universe.csv", "nse_universe.csv"):
            fpath = BASE_DIR / "config" / fname
            if fpath.exists():
                with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                    reader = csv.DictReader(fh)
                    for row in reader:
                        sym = (row.get("ticker") or row.get("symbol") or row.get("SYMBOL") or "").strip().upper()
                        if sym:
                            symbols.add(sym)
    except Exception as exc:
        logger.debug("Could not cache CSV universe symbols: %s", exc)
    _KNOWN_UNIVERSE_SYMBOLS = symbols
    return symbols


def _is_known_equity_symbol(ticker: str) -> bool:
    """Return True if ticker exists in universe CSVs, surveillance cohort, or local raw price files."""
    if ticker in _get_known_universe_symbols():
        return True
    try:
        from src.surveillance.universe import surveillance_universe
        if surveillance_universe.get_equity(ticker) is not None:
            return True
    except Exception:
        pass
    for folder in ("nse", "bse", "prices"):
        for ext in (".parquet", ".csv"):
            if (BASE_DIR / "data" / "raw" / folder / f"{ticker}{ext}").exists():
                return True
    return False


def _get_connection() -> sqlite3.Connection:
    from src.market.db_utils import open_sqlite_connection

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not _SCHEMA_ENSURED or _ENSURED_DB_PATH != DB_PATH:
        _ensure_schema()
    return open_sqlite_connection(DB_PATH, timeout=10.0)


def _ensure_schema() -> None:
    """Ensure SQLite database, stock_assessments columns, watchlist, and stock_risk_history exist idempotently."""
    global _SCHEMA_ENSURED, _ENSURED_DB_PATH
    from src.market.db_utils import open_sqlite_connection

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _SCHEMA_ENSURED = True
    _ENSURED_DB_PATH = DB_PATH
    conn = open_sqlite_connection(DB_PATH, timeout=10.0)
    try:
        cur = conn.cursor()
        cur.execute("""
        CREATE TABLE IF NOT EXISTS stock_assessments (
            ticker TEXT PRIMARY KEY,
            name TEXT,
            exchange TEXT,
            segment TEXT,
            role TEXT,
            score REAL,
            band TEXT,
            verdict TEXT,
            latest_price REAL,
            change_pct REAL,
            high_52w REAL,
            low_52w REAL,
            volume INTEGER,
            is_surveillance INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            updated_at TEXT,
            calculated_at TEXT,
            market_data_as_of TEXT,
            data_freshness TEXT DEFAULT 'cached',
            contributions_json TEXT,
            reasons_json TEXT,
            previous_score REAL,
            score_change REAL DEFAULT 0.0,
            change_reason TEXT
        );
        """)
        existing_cols = {
            row["name"]
            for row in cur.execute("PRAGMA table_info(stock_assessments)").fetchall()
        }
        migrations = [
            ("calculated_at", "TEXT"),
            ("market_data_as_of", "TEXT"),
            ("data_freshness", "TEXT DEFAULT 'cached'"),
            ("contributions_json", "TEXT"),
            ("reasons_json", "TEXT"),
            ("previous_score", "REAL"),
            ("score_change", "REAL DEFAULT 0.0"),
            ("change_reason", "TEXT"),
        ]
        for col_name, col_type in migrations:
            if col_name not in existing_cols:
                cur.execute(f"ALTER TABLE stock_assessments ADD COLUMN {col_name} {col_type};")

        cur.execute("""
        CREATE TABLE IF NOT EXISTS stock_risk_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker TEXT NOT NULL,
            score REAL NOT NULL,
            band TEXT NOT NULL,
            verdict TEXT,
            contributions_json TEXT,
            reasons_json TEXT,
            market_data_as_of TEXT,
            calculated_at TEXT NOT NULL,
            data_freshness TEXT,
            score_change REAL DEFAULT 0.0,
            change_reason TEXT
        );
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS watchlist (
            owner_id TEXT NOT NULL DEFAULT 'default',
            ticker TEXT NOT NULL,
            notes TEXT DEFAULT '',
            target_price REAL,
            alert_above REAL,
            alert_below REAL,
            baseline_price REAL,
            above_triggered INTEGER NOT NULL DEFAULT 0,
            below_triggered INTEGER NOT NULL DEFAULT 0,
            above_last_triggered_at TEXT,
            below_last_triggered_at TEXT,
            cooldown_seconds INTEGER NOT NULL DEFAULT 300,
            added_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner_id, ticker)
        );
        """)
        wl_cols = {
            row["name"]
            for row in cur.execute("PRAGMA table_info(watchlist)").fetchall()
        }
        wl_migrations = [
            ("baseline_price", "REAL"),
            ("above_triggered", "INTEGER NOT NULL DEFAULT 0"),
            ("below_triggered", "INTEGER NOT NULL DEFAULT 0"),
            ("above_last_triggered_at", "TEXT"),
            ("below_last_triggered_at", "TEXT"),
            ("cooldown_seconds", "INTEGER NOT NULL DEFAULT 300"),
        ]
        for col_name, col_type in wl_migrations:
            if col_name not in wl_cols:
                cur.execute(f"ALTER TABLE watchlist ADD COLUMN {col_name} {col_type};")
        if "owner_id" not in wl_cols:
            # Backward-compatible migration: preserve existing rows under owner_id='default'
            cur.execute("""
            CREATE TABLE watchlist_v2 (
                owner_id TEXT NOT NULL DEFAULT 'default',
                ticker TEXT NOT NULL,
                notes TEXT DEFAULT '',
                target_price REAL,
                alert_above REAL,
                alert_below REAL,
                baseline_price REAL,
                above_triggered INTEGER NOT NULL DEFAULT 0,
                below_triggered INTEGER NOT NULL DEFAULT 0,
                above_last_triggered_at TEXT,
                below_last_triggered_at TEXT,
                cooldown_seconds INTEGER NOT NULL DEFAULT 300,
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (owner_id, ticker)
            );
            """)
            cur.execute("""
            INSERT INTO watchlist_v2 (
                owner_id, ticker, notes, target_price, alert_above, alert_below,
                baseline_price, above_triggered, below_triggered,
                above_last_triggered_at, below_last_triggered_at, cooldown_seconds,
                added_at, updated_at
            )
            SELECT 'default', ticker, notes, target_price, alert_above, alert_below,
                   baseline_price, above_triggered, below_triggered,
                   above_last_triggered_at, below_last_triggered_at, cooldown_seconds,
                   added_at, updated_at
            FROM watchlist;
            """)
            cur.execute("DROP TABLE watchlist;")
            cur.execute("ALTER TABLE watchlist_v2 RENAME TO watchlist;")
        cur.execute("""
        CREATE TABLE IF NOT EXISTS watchlist_events (
            event_id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL DEFAULT 'default',
            ticker TEXT NOT NULL,
            event_type TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'info',
            title TEXT NOT NULL,
            explanation TEXT NOT NULL,
            previous_value TEXT,
            current_value TEXT,
            source TEXT NOT NULL,
            observation_timestamp TEXT,
            detected_at TEXT NOT NULL,
            data_freshness TEXT NOT NULL,
            reviewed INTEGER NOT NULL DEFAULT 0,
            reviewed_at TEXT,
            dedup_key TEXT UNIQUE,
            metadata_json TEXT
        );
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS watchlist_notification_preferences (
            owner_id TEXT PRIMARY KEY,
            monitoring_enabled INTEGER NOT NULL DEFAULT 1,
            monitor_interval_seconds INTEGER NOT NULL DEFAULT 60,
            in_app_enabled INTEGER NOT NULL DEFAULT 1,
            telegram_enabled INTEGER NOT NULL DEFAULT 0,
            min_severity TEXT NOT NULL DEFAULT 'info',
            notify_price_targets INTEGER NOT NULL DEFAULT 1,
            notify_price_moves INTEGER NOT NULL DEFAULT 1,
            notify_volume_spikes INTEGER NOT NULL DEFAULT 1,
            notify_risk_changes INTEGER NOT NULL DEFAULT 1,
            notify_news_events INTEGER NOT NULL DEFAULT 1,
            price_move_threshold_pct REAL NOT NULL DEFAULT 3.0,
            volume_spike_multiplier REAL NOT NULL DEFAULT 2.0,
            cooldown_seconds INTEGER NOT NULL DEFAULT 300,
            last_visited_at TEXT,
            last_monitor_run_at TEXT,
            updated_at TEXT NOT NULL
        );
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_segment ON stock_assessments(segment);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_band ON stock_assessments(band);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_status ON stock_assessments(status);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_score ON stock_assessments(score DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_score_ticker ON stock_assessments(score DESC, ticker ASC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_exchange_score ON stock_assessments(exchange, score DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_surv_seg ON stock_assessments(is_surveillance, segment);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_risk_history_ticker ON stock_risk_history(ticker, id DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_watchlist_added ON watchlist(owner_id, added_at DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_wl_events_owner_time ON watchlist_events(owner_id, detected_at DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_wl_events_ticker ON watchlist_events(owner_id, ticker, detected_at DESC);")
        conn.commit()
    except Exception:
        _SCHEMA_ENSURED = False
        _ENSURED_DB_PATH = None
        raise
    finally:
        conn.close()


_SORT_CLAUSES: dict[str, str] = {
    "score_desc": "ORDER BY s.score DESC NULLS LAST, s.ticker ASC",
    "score_asc": "ORDER BY s.score ASC NULLS LAST, s.ticker ASC",
    "price_desc": "ORDER BY s.latest_price DESC NULLS LAST, s.ticker ASC",
    "price_asc": "ORDER BY s.latest_price ASC NULLS LAST, s.ticker ASC",
    "change_desc": "ORDER BY s.change_pct DESC NULLS LAST, s.ticker ASC",
    "change_asc": "ORDER BY s.change_pct ASC NULLS LAST, s.ticker ASC",
    "volume_desc": "ORDER BY s.volume DESC NULLS LAST, s.ticker ASC",
    "volume_asc": "ORDER BY s.volume ASC NULLS LAST, s.ticker ASC",
    "ticker_asc": "ORDER BY s.ticker ASC",
    "ticker_desc": "ORDER BY s.ticker DESC",
    "updated_desc": "ORDER BY s.updated_at DESC NULLS LAST, s.ticker ASC",
}


def _validate_range(
    min_val: float | None,
    max_val: float | None,
    label: str,
    *,
    allow_zero: bool = True,
) -> None:
    """Validate optional numeric filter bounds."""
    for bound_name, val in ((f"min_{label}", min_val), (f"max_{label}", max_val)):
        if val is not None:
            if not math.isfinite(val):
                raise ValueError(f"{bound_name} must be a finite number")
            if val < 0 or (not allow_zero and val == 0):
                raise ValueError(f"{bound_name} must be non-negative")
    if min_val is not None and max_val is not None and min_val > max_val:
        raise ValueError(f"min_{label} ({min_val}) cannot exceed max_{label} ({max_val})")


def query_stocks(
    search: str = "",
    segment: str = "",
    band: str = "",
    page: int = 1,
    limit: int = 50,
    sort_by: str = "score_desc",
    *,
    exchange: str = "",
    min_score: float | None = None,
    max_score: float | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    only_priced: bool = False,
    watchlist_only: bool = False,
    owner_id: str = "default",
) -> dict[str, Any]:
    """Query stocks with multi-factor screening, watchlist enrichment, sorting, and pagination."""
    _validate_range(min_score, max_score, "score")
    _validate_range(min_price, max_price, "price")
    owner_clean = str(owner_id or "default").strip() or "default"

    page = max(1, page)
    limit = max(1, min(limit, 200))
    offset = (page - 1) * limit

    conn = _get_connection()
    cur = conn.cursor()

    conditions: list[str] = []
    params: list[Any] = []

    if search:
        search_term = f"%{search.strip().upper()}%"
        conditions.append("(s.ticker LIKE ? OR UPPER(s.name) LIKE ?)")
        params.extend([search_term, search_term])

    if segment:
        seg_clean = segment.strip().lower()
        if seg_clean == "surveillance":
            conditions.append("s.is_surveillance = 1")
        elif seg_clean == "sme":
            conditions.append("LOWER(COALESCE(s.segment, '')) LIKE '%sme%'")
        elif seg_clean == "main":
            conditions.append("LOWER(COALESCE(s.segment, '')) = 'main' AND s.is_surveillance = 0")

    if exchange:
        ex_clean = exchange.strip().upper()
        if ex_clean in ("NSE", "BSE"):
            conditions.append("UPPER(COALESCE(s.exchange, '')) = ?")
            params.append(ex_clean)

    if band:
        band_clean = band.strip().capitalize()
        if band_clean in ("High", "Elevated", "Low"):
            conditions.append("s.band = ?")
            params.append(band_clean)
        elif band_clean == "Pending":
            conditions.append("(s.score IS NULL OR s.band IS NULL OR s.band = 'Pending')")

    if min_score is not None:
        conditions.append("s.score >= ?")
        params.append(float(min_score))
    if max_score is not None:
        conditions.append("s.score <= ?")
        params.append(float(max_score))

    if min_price is not None:
        conditions.append("s.latest_price >= ?")
        params.append(float(min_price))
    if max_price is not None:
        conditions.append("s.latest_price <= ?")
        params.append(float(max_price))

    if only_priced:
        conditions.append("s.latest_price IS NOT NULL")

    if watchlist_only:
        conditions.append("w.ticker IS NOT NULL")

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    sort_clause = _SORT_CLAUSES.get(sort_by, _SORT_CLAUSES["score_desc"])

    try:
        if watchlist_only:
            count_sql = f"""
            SELECT COUNT(*)
            FROM stock_assessments s
            INNER JOIN watchlist w ON s.ticker = w.ticker AND w.owner_id = ?
            {where_clause}
            """
            cur.execute(count_sql, [owner_clean] + params)
        else:
            count_sql = f"""
            SELECT COUNT(*)
            FROM stock_assessments s
            {where_clause}
            """
            cur.execute(count_sql, params)
        total_matching = cur.fetchone()[0]

        query_sql = f"""
        SELECT s.ticker, s.name, s.exchange, s.segment, s.role, s.score, s.band, s.verdict,
               s.latest_price, s.change_pct, s.high_52w, s.low_52w, s.volume, s.is_surveillance,
               s.status, s.updated_at, s.data_freshness, s.market_data_as_of,
               s.previous_score, s.score_change, s.change_reason,
               w.added_at AS watchlist_added_at,
               w.target_price AS target_price,
               w.alert_above AS alert_above,
               w.alert_below AS alert_below,
               w.above_triggered AS above_triggered,
               w.below_triggered AS below_triggered,
               w.cooldown_seconds AS cooldown_seconds,
               w.notes AS watchlist_notes
        FROM stock_assessments s
        LEFT JOIN watchlist w ON s.ticker = w.ticker AND w.owner_id = ?
        {where_clause}
        {sort_clause}
        LIMIT ? OFFSET ?
        """
        cur.execute(query_sql, [owner_clean] + params + [limit, offset])
        rows: list[dict[str, Any]] = []
        for raw_row in cur.fetchall():
            rec = dict(raw_row)
            added_at = rec.pop("watchlist_added_at", None)
            rec["in_watchlist"] = added_at is not None
            rec["above_triggered"] = bool(rec.get("above_triggered"))
            rec["below_triggered"] = bool(rec.get("below_triggered"))
            rows.append(rec)

        cur.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM stock_assessments),
                (SELECT COUNT(score) FROM stock_assessments),
                (SELECT COUNT(*) FROM watchlist WHERE owner_id = ?)
            """,
            (owner_clean,),
        )
        global_total, global_assessed, watchlist_count = cur.fetchone()
    finally:
        conn.close()

    total_pages = (total_matching + limit - 1) // limit if total_matching > 0 else 1

    return {
        "stocks": rows,
        "items": rows,
        "total": total_matching,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "global_total": global_total,
        "global_assessed": global_assessed,
        "watchlist_count": watchlist_count,
    }


def get_or_assess_stock(
    ticker: str,
    force_refresh: bool = False,
    max_age_seconds: int | None = None,
) -> dict[str, Any]:
    """Retrieve stock record from DB. If score is missing, stale, or force_refresh requested, assess it on-demand and cache it."""
    from src.security.validation import validate_ticker
    ticker = validate_ticker(ticker)
    conn = _get_connection()
    cur = conn.cursor()

    cur.execute("SELECT * FROM stock_assessments WHERE ticker = ?", (ticker,))
    row = cur.fetchone()

    if not row:
        if not _is_known_equity_symbol(ticker):
            conn.close()
            return {"ticker": ticker, "status": "not_found", "score": None, "band": "Unavailable"}
        # Stock in universe CSV/raw data but not yet in database: attempt on-demand assessment
        try:
            from src.engine.risk_engine import assess
            risk = assess(ticker)
            score = risk.get("score")
            band = risk.get("band", "Unavailable")
            verdict = risk.get("verdict", "")
            now_iso = datetime.now(timezone.utc).isoformat()
            cur.execute("""
            INSERT OR REPLACE INTO stock_assessments (
                ticker, name, exchange, segment, role, score, band, verdict, status, updated_at
            ) VALUES (?, ?, 'NSE', 'main', 'control', ?, ?, ?, 'completed', ?)
            """, (ticker, ticker, score, band, verdict, now_iso))
            conn.commit()
            cur.execute("SELECT * FROM stock_assessments WHERE ticker = ?", (ticker,))
            row = cur.fetchone()
        except Exception as exc:
            logger.warning("Dynamic assessment creation failed for %s: %s", ticker, exc)
            conn.close()
            return {"ticker": ticker, "status": "not_found", "score": None, "band": "Unavailable"}

    data = dict(row)

    # Check staleness
    needs_refresh = force_refresh
    if not needs_refresh and max_age_seconds is not None and data.get("updated_at"):
        try:
            raw_ts = str(data["updated_at"]).replace("Z", "+00:00")
            updated_dt = datetime.fromisoformat(raw_ts)
            if updated_dt.tzinfo is None:
                updated_dt = updated_dt.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if (now - updated_dt).total_seconds() > max_age_seconds:
                needs_refresh = True
        except Exception:
            pass

    # If already assessed and no refresh requested, return directly
    if not needs_refresh and data.get("score") is not None and data.get("status") == "completed":
        conn.close()
        return data

    # Perform on-demand assessment
    try:
        from src.engine.risk_engine import assess
        risk = assess(ticker)
        score = risk.get("score")
        band = risk.get("band", "Unavailable")
        verdict = risk.get("verdict", "")

        now_iso = datetime.now(timezone.utc).isoformat()
        prev_score = data.get("score")
        score_change = round(score - prev_score, 1) if prev_score is not None and score is not None else 0.0
        change_reason = "Initial assessment" if prev_score is None else (
            f"Score changed by {score_change:+0.1f} pts" if score_change != 0 else "No significant score variance"
        )
        calculated_at = risk.get("calculated_at", now_iso)
        market_data_as_of = risk.get("market_data_as_of", now_iso)
        data_freshness = risk.get("data_freshness", "fresh")
        contrib_json = json.dumps(risk.get("contributions", {}))
        reasons_json = json.dumps(risk.get("reasons", []))

        cur.execute("""
        UPDATE stock_assessments SET
            score = ?,
            band = ?,
            verdict = ?,
            status = 'completed',
            updated_at = ?,
            calculated_at = ?,
            market_data_as_of = ?,
            data_freshness = ?,
            contributions_json = ?,
            reasons_json = ?,
            previous_score = ?,
            score_change = ?,
            change_reason = ?
        WHERE ticker = ?
        """, (
            score, band, verdict, now_iso, calculated_at, market_data_as_of,
            data_freshness, contrib_json, reasons_json, prev_score, score_change,
            change_reason, ticker
        ))

        # Record timeline history
        cur.execute("""
        INSERT INTO stock_risk_history (
            ticker, score, band, verdict, contributions_json, reasons_json,
            market_data_as_of, calculated_at, data_freshness, score_change, change_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ticker, score, band, verdict, contrib_json, reasons_json,
            market_data_as_of, calculated_at, data_freshness, score_change, change_reason
        ))
        conn.commit()

        data.update({
            "score": score,
            "band": band,
            "verdict": verdict,
            "status": "completed",
            "updated_at": now_iso,
            "calculated_at": calculated_at,
            "market_data_as_of": market_data_as_of,
            "data_freshness": data_freshness,
            "contributions_json": contrib_json,
            "reasons_json": reasons_json,
            "previous_score": prev_score,
            "score_change": score_change,
            "change_reason": change_reason,
            "contributions": risk.get("contributions", {}),
            "reasons": risk.get("reasons", []),
        })
    except Exception as exc:
        logger.warning("On-demand assessment failed for %s: %s", ticker, exc)
    finally:
        conn.close()

    return data


def get_stock_risk_history(ticker: str, limit: int = 10) -> list[dict[str, Any]]:
    """Retrieve historical risk assessments and timeline shifts for a ticker."""
    from src.security.validation import validate_ticker
    clean_ticker = validate_ticker(ticker)
    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
        SELECT id, ticker, score, band, verdict, contributions_json, reasons_json,
               market_data_as_of, calculated_at, data_freshness, score_change, change_reason
        FROM stock_risk_history
        WHERE ticker = ?
        ORDER BY id DESC
        LIMIT ?
        """, (clean_ticker, limit))
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_stock_risk_history_batch(
    tickers: list[str],
    limit_per_ticker: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Retrieve bounded recent risk history for multiple tickers in a single query."""
    clean_tickers = [str(t).upper().strip() for t in tickers if str(t).strip()]
    if not clean_tickers:
        return {}
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in clean_tickers}
    placeholders = ",".join("?" for _ in clean_tickers)
    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT id, ticker, score, band, verdict, contributions_json, reasons_json,
                   market_data_as_of, calculated_at, data_freshness, score_change, change_reason
            FROM (
                SELECT id, ticker, score, band, verdict, contributions_json, reasons_json,
                       market_data_as_of, calculated_at, data_freshness, score_change, change_reason,
                       ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY id DESC) AS rn
                FROM stock_risk_history
                WHERE ticker IN ({placeholders})
            )
            WHERE rn <= ?
            ORDER BY ticker ASC, id DESC
            """,
            [*clean_tickers, max(1, int(limit_per_ticker))],
        )
        for row in cur.fetchall():
            rec = dict(row)
            tk = str(rec.get("ticker", "")).upper().strip()
            if tk in out:
                out[tk].append(rec)
    finally:
        conn.close()
    return out


def sync_pending_batch(batch_size: int = 10) -> int:
    """Assess a batch of pending stocks in the background."""
    conn = _get_connection()
    cur = conn.cursor()

    cur.execute("""
    SELECT ticker FROM stock_assessments
    WHERE score IS NULL AND status = 'pending'
    ORDER BY ticker ASC
    LIMIT ?
    """, (batch_size,))
    pending = [r[0] for r in cur.fetchall()]

    if not pending:
        conn.close()
        return 0

    from src.engine.risk_engine import assess

    updated = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    for ticker in pending:
        try:
            risk = assess(ticker)
            score = risk.get("score")
            band = risk.get("band", "Unavailable")
            verdict = risk.get("verdict", "")
            cur.execute("""
            UPDATE stock_assessments SET
                score = ?,
                band = ?,
                verdict = ?,
                status = 'completed',
                updated_at = ?
            WHERE ticker = ?
            """, (score, band, verdict, now_iso, ticker))
            conn.commit()
            updated += 1
        except Exception as exc:
            # Mark error so we don't spin on invalid tickers
            cur.execute("""
            UPDATE stock_assessments SET
                status = 'error',
                verdict = ?,
                updated_at = ?
            WHERE ticker = ?
            """, (str(exc)[:200], now_iso, ticker))
            conn.commit()

    conn.close()
    return updated
