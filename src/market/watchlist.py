"""Persistent SQLite Watchlist Engine for Dakota.

Stores user-tracked Indian equities in `data/dakota.db` (table `watchlist`),
enriched with real-time assessment, alert crossing state, and market cache fields.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from src.market.provenance import make_provenance, utc_now_iso
from src.market.universe_manager import _get_connection, _is_known_equity_symbol
from src.security.validation import validate_ticker


def _validate_positive_price(value: float | None, field_name: str) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid number") from exc
    if not math.isfinite(num) or num <= 0:
        raise ValueError(f"{field_name} must be a positive finite number")
    return round(num, 2)


def _validate_cooldown(value: int | None) -> int:
    if value is None:
        return 300
    try:
        cd = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("cooldown_seconds must be an integer") from exc
    if cd < 0 or cd > 86400 * 7:
        raise ValueError("cooldown_seconds must be between 0 and 604800")
    return cd


def _normalize_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["in_watchlist"] = True
    item["above_triggered"] = bool(item.get("above_triggered"))
    item["below_triggered"] = bool(item.get("below_triggered"))
    return item


def _fetch_enriched_item(conn: Any, ticker: str) -> dict[str, Any] | None:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT w.ticker, w.notes, w.target_price, w.alert_above, w.alert_below,
               w.baseline_price, w.above_triggered, w.below_triggered,
               w.above_last_triggered_at, w.below_last_triggered_at, w.cooldown_seconds,
               w.added_at, w.updated_at,
               s.name, s.exchange, s.segment, s.score, s.band, s.verdict,
               s.latest_price, s.change_pct, s.high_52w, s.low_52w, s.volume,
               s.is_surveillance, s.data_freshness, s.market_data_as_of,
               s.previous_score, s.score_change, s.change_reason,
               s.updated_at AS market_updated_at
        FROM watchlist w
        LEFT JOIN stock_assessments s ON w.ticker = s.ticker
        WHERE w.ticker = ?
        """,
        (ticker,),
    )
    row = cur.fetchone()
    return _normalize_row(row) if row else None


def is_in_watchlist(ticker: str) -> bool:
    """Return True if ticker is currently tracked in the watchlist."""
    clean = validate_ticker(ticker)
    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM watchlist WHERE ticker = ?", (clean,))
        return cur.fetchone() is not None
    finally:
        conn.close()


def get_watchlist_entry(ticker: str) -> dict[str, Any] | None:
    """Fetch a single enriched watchlist entry or None if not tracked."""
    clean = validate_ticker(ticker)
    conn = _get_connection()
    try:
        return _fetch_enriched_item(conn, clean)
    finally:
        conn.close()


def list_watchlist() -> dict[str, Any]:
    """Return all watchlisted equities joined with latest assessment and market fields."""
    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT w.ticker, w.notes, w.target_price, w.alert_above, w.alert_below,
                   w.baseline_price, w.above_triggered, w.below_triggered,
                   w.above_last_triggered_at, w.below_last_triggered_at, w.cooldown_seconds,
                   w.added_at, w.updated_at,
                   s.name, s.exchange, s.segment, s.score, s.band, s.verdict,
                   s.latest_price, s.change_pct, s.high_52w, s.low_52w, s.volume,
                   s.is_surveillance, s.data_freshness, s.market_data_as_of,
                   s.previous_score, s.score_change, s.change_reason,
                   s.updated_at AS market_updated_at
            FROM watchlist w
            LEFT JOIN stock_assessments s ON w.ticker = s.ticker
            ORDER BY w.added_at DESC, w.ticker ASC
            """
        )
        items = [_normalize_row(raw) for raw in cur.fetchall()]
        return {
            "status": "ok",
            "count": len(items),
            "items": items,
            "as_of": utc_now_iso(),
            "provenance": make_provenance(
                status="available",
                source="sqlite:dakota.db:watchlist",
                is_synthetic=False,
                data_quality="validated",
            ),
        }
    finally:
        conn.close()


def add_or_update_watchlist(
    ticker: str,
    *,
    notes: str = "",
    target_price: float | None = None,
    alert_above: float | None = None,
    alert_below: float | None = None,
    cooldown_seconds: int = 300,
) -> dict[str, Any]:
    """Add or update an equity on the user's persistent watchlist.

    Captures current validated market price as baseline_price when thresholds are
    initially armed or changed so an equity already beyond its threshold does not
    spuriously fire an immediate crossing alert.
    """
    clean = validate_ticker(ticker)
    clean_target = _validate_positive_price(target_price, "target_price")
    clean_above = _validate_positive_price(alert_above, "alert_above")
    clean_below = _validate_positive_price(alert_below, "alert_below")
    clean_cooldown = _validate_cooldown(cooldown_seconds)
    clean_notes = str(notes or "").strip()[:500]

    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT latest_price, data_freshness FROM stock_assessments WHERE ticker = ?",
            (clean,),
        )
        stock_row = cur.fetchone()
        if stock_row is None and not _is_known_equity_symbol(clean):
            raise ValueError(f"Unknown equity symbol: {clean}")

        current_valid_price: float | None = None
        if stock_row is not None:
            raw_price = stock_row["latest_price"]
            freshness = str(stock_row["data_freshness"] or "cached").lower()
            if raw_price is not None and float(raw_price) > 0 and freshness not in ("stale", "unavailable", "missing"):
                current_valid_price = float(raw_price)

        now_iso = datetime.now(timezone.utc).isoformat()
        cur.execute(
            """
            SELECT added_at, alert_above, alert_below, baseline_price,
                   above_triggered, below_triggered,
                   above_last_triggered_at, below_last_triggered_at
            FROM watchlist WHERE ticker = ?
            """,
            (clean,),
        )
        existing = cur.fetchone()
        if existing:
            added_at = existing["added_at"]
            above_changed = existing["alert_above"] != clean_above
            below_changed = existing["alert_below"] != clean_below
            baseline_price = (
                current_valid_price
                if (above_changed or below_changed or existing["baseline_price"] is None)
                else existing["baseline_price"]
            )
            above_triggered = 0 if above_changed else int(existing["above_triggered"] or 0)
            below_triggered = 0 if below_changed else int(existing["below_triggered"] or 0)
            above_last = existing["above_last_triggered_at"]
            below_last = existing["below_last_triggered_at"]
        else:
            added_at = now_iso
            baseline_price = current_valid_price
            above_triggered = 0
            below_triggered = 0
            above_last = None
            below_last = None

        cur.execute(
            """
            INSERT INTO watchlist (
                ticker, notes, target_price, alert_above, alert_below,
                baseline_price, above_triggered, below_triggered,
                above_last_triggered_at, below_last_triggered_at, cooldown_seconds,
                added_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                notes = excluded.notes,
                target_price = excluded.target_price,
                alert_above = excluded.alert_above,
                alert_below = excluded.alert_below,
                baseline_price = excluded.baseline_price,
                above_triggered = excluded.above_triggered,
                below_triggered = excluded.below_triggered,
                above_last_triggered_at = excluded.above_last_triggered_at,
                below_last_triggered_at = excluded.below_last_triggered_at,
                cooldown_seconds = excluded.cooldown_seconds,
                updated_at = excluded.updated_at
            """,
            (
                clean, clean_notes, clean_target, clean_above, clean_below,
                baseline_price, above_triggered, below_triggered,
                above_last, below_last, clean_cooldown,
                added_at, now_iso,
            ),
        )
        conn.commit()
        enriched = _fetch_enriched_item(conn, clean)
        assert enriched is not None
        return enriched
    finally:
        conn.close()


def update_watchlist_alert_state(
    ticker: str,
    *,
    baseline_price: float | None = None,
    above_triggered: bool | None = None,
    below_triggered: bool | None = None,
    above_last_triggered_at: str | None = None,
    below_last_triggered_at: str | None = None,
) -> None:
    """Persist crossing baseline and armed/triggered state for a watchlisted ticker."""
    clean = validate_ticker(ticker)
    updates: list[str] = []
    params: list[Any] = []

    if baseline_price is not None:
        updates.append("baseline_price = ?")
        params.append(float(baseline_price))
    if above_triggered is not None:
        updates.append("above_triggered = ?")
        params.append(1 if above_triggered else 0)
    if below_triggered is not None:
        updates.append("below_triggered = ?")
        params.append(1 if below_triggered else 0)
    if above_last_triggered_at is not None:
        updates.append("above_last_triggered_at = ?")
        params.append(above_last_triggered_at)
    if below_last_triggered_at is not None:
        updates.append("below_last_triggered_at = ?")
        params.append(below_last_triggered_at)

    if not updates:
        return

    updates.append("updated_at = ?")
    params.append(datetime.now(timezone.utc).isoformat())
    params.append(clean)

    conn = _get_connection()
    try:
        conn.execute(f"UPDATE watchlist SET {', '.join(updates)} WHERE ticker = ?", params)
        conn.commit()
    finally:
        conn.close()


def remove_from_watchlist(ticker: str) -> dict[str, Any]:
    """Remove an equity from the persistent watchlist."""
    clean = validate_ticker(ticker)
    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM watchlist WHERE ticker = ?", (clean,))
        removed = cur.rowcount > 0
        conn.commit()
        cur.execute("SELECT COUNT(*) FROM watchlist")
        remaining = cur.fetchone()[0]
        return {
            "status": "ok",
            "deleted": clean,
            "removed": removed,
            "count": remaining,
        }
    finally:
        conn.close()
