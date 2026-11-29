"""Event-Driven Watchlist Monitoring, Notification Dispatch & Scheduler for Dakota.

Monitors tracked equities across authenticated users for:
- Price target crossings (delegated to AlertEngine)
- Significant daily price movements
- Unusual trading volume spikes
- Risk-score changes and band escalations
- Corporate announcements, earnings/results, regulatory findings, and relevant news

All market-data events require validated, non-stale, non-synthetic data.
Notifications respect user preferences, severity gates, per-event toggles, cooldowns,
duplicate suppression, and Telegram's disabled-by-default security configuration.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from src.alerts.models import AlertRecord, AlertSeverity, AlertStatus
from src.market.provenance import make_provenance, utc_now_iso
from src.market.universe_manager import _get_connection
from src.market.watchlist import _clean_owner_id, list_watchlist

logger = logging.getLogger("dakota.watchlist.monitor")

_SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
_CORPORATE_KEYWORDS = (
    "earnings", "q1", "q2", "q3", "q4", "results", "profit", "revenue",
    "dividend", "bonus", "split", "board meeting", "acquisition", "merger",
    "buyback", "sebi", "order", "regulatory", "agm", "ipo", "allotment",
)


def _default_preferences(owner_id: str = "default") -> dict[str, Any]:
    return {
        "owner_id": owner_id,
        "monitoring_enabled": True,
        "monitor_interval_seconds": int(os.getenv("DAKOTA_WATCHLIST_MONITOR_INTERVAL_SEC", "60")),
        "in_app_enabled": True,
        "telegram_enabled": False,
        "min_severity": "info",
        "notify_price_targets": True,
        "notify_price_moves": True,
        "notify_volume_spikes": True,
        "notify_risk_changes": True,
        "notify_news_events": True,
        "price_move_threshold_pct": 3.0,
        "volume_spike_multiplier": 2.0,
        "cooldown_seconds": 300,
        "last_visited_at": None,
        "last_monitor_run_at": None,
        "updated_at": utc_now_iso(),
    }


def _row_to_prefs(row: Any) -> dict[str, Any]:
    d = dict(row)
    for bool_col in (
        "monitoring_enabled",
        "in_app_enabled",
        "telegram_enabled",
        "notify_price_targets",
        "notify_price_moves",
        "notify_volume_spikes",
        "notify_risk_changes",
        "notify_news_events",
    ):
        d[bool_col] = bool(d.get(bool_col))
    return d


def get_notification_preferences(owner_id: str = "default") -> dict[str, Any]:
    """Retrieve notification preferences for an owner (creating defaults lazily if missing)."""
    clean_owner = _clean_owner_id(owner_id)
    conn = _get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM watchlist_notification_preferences WHERE owner_id = ?",
            (clean_owner,),
        ).fetchone()
        if row:
            return _row_to_prefs(row)
        return _default_preferences(clean_owner)
    finally:
        conn.close()


def update_notification_preferences(
    *,
    owner_id: str = "default",
    monitoring_enabled: bool | None = None,
    monitor_interval_seconds: int | None = None,
    in_app_enabled: bool | None = None,
    telegram_enabled: bool | None = None,
    min_severity: str | None = None,
    notify_price_targets: bool | None = None,
    notify_price_moves: bool | None = None,
    notify_volume_spikes: bool | None = None,
    notify_risk_changes: bool | None = None,
    notify_news_events: bool | None = None,
    price_move_threshold_pct: float | None = None,
    volume_spike_multiplier: float | None = None,
    cooldown_seconds: int | None = None,
) -> dict[str, Any]:
    """Validate and persist user notification & monitoring preferences."""
    clean_owner = _clean_owner_id(owner_id)
    current = get_notification_preferences(clean_owner)

    if monitor_interval_seconds is not None:
        iv = int(monitor_interval_seconds)
        if iv < 30 or iv > 3600:
            raise ValueError("monitor_interval_seconds must be between 30 and 3600")
        current["monitor_interval_seconds"] = iv

    if min_severity is not None:
        sev = str(min_severity).strip().lower()
        if sev not in _SEVERITY_RANK:
            raise ValueError("min_severity must be one of: info, warning, critical")
        current["min_severity"] = sev

    if price_move_threshold_pct is not None:
        pm = float(price_move_threshold_pct)
        if not math.isfinite(pm) or pm < 0.5 or pm > 50.0:
            raise ValueError("price_move_threshold_pct must be between 0.5 and 50.0")
        current["price_move_threshold_pct"] = round(pm, 2)

    if volume_spike_multiplier is not None:
        vm = float(volume_spike_multiplier)
        if not math.isfinite(vm) or vm < 1.2 or vm > 20.0:
            raise ValueError("volume_spike_multiplier must be between 1.2 and 20.0")
        current["volume_spike_multiplier"] = round(vm, 2)

    if cooldown_seconds is not None:
        cd = int(cooldown_seconds)
        if cd < 0 or cd > 86400 * 7:
            raise ValueError("cooldown_seconds must be between 0 and 604800")
        current["cooldown_seconds"] = cd

    bool_updates = {
        "monitoring_enabled": monitoring_enabled,
        "in_app_enabled": in_app_enabled,
        "telegram_enabled": telegram_enabled,
        "notify_price_targets": notify_price_targets,
        "notify_price_moves": notify_price_moves,
        "notify_volume_spikes": notify_volume_spikes,
        "notify_risk_changes": notify_risk_changes,
        "notify_news_events": notify_news_events,
    }
    for key, val in bool_updates.items():
        if val is not None:
            current[key] = bool(val)

    now_iso = utc_now_iso()
    current["updated_at"] = now_iso

    conn = _get_connection()
    try:
        conn.execute(
            """
            INSERT INTO watchlist_notification_preferences (
                owner_id, monitoring_enabled, monitor_interval_seconds,
                in_app_enabled, telegram_enabled, min_severity,
                notify_price_targets, notify_price_moves, notify_volume_spikes,
                notify_risk_changes, notify_news_events,
                price_move_threshold_pct, volume_spike_multiplier, cooldown_seconds,
                last_visited_at, last_monitor_run_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id) DO UPDATE SET
                monitoring_enabled = excluded.monitoring_enabled,
                monitor_interval_seconds = excluded.monitor_interval_seconds,
                in_app_enabled = excluded.in_app_enabled,
                telegram_enabled = excluded.telegram_enabled,
                min_severity = excluded.min_severity,
                notify_price_targets = excluded.notify_price_targets,
                notify_price_moves = excluded.notify_price_moves,
                notify_volume_spikes = excluded.notify_volume_spikes,
                notify_risk_changes = excluded.notify_risk_changes,
                notify_news_events = excluded.notify_news_events,
                price_move_threshold_pct = excluded.price_move_threshold_pct,
                volume_spike_multiplier = excluded.volume_spike_multiplier,
                cooldown_seconds = excluded.cooldown_seconds,
                updated_at = excluded.updated_at
            """,
            (
                clean_owner,
                1 if current["monitoring_enabled"] else 0,
                current["monitor_interval_seconds"],
                1 if current["in_app_enabled"] else 0,
                1 if current["telegram_enabled"] else 0,
                current["min_severity"],
                1 if current["notify_price_targets"] else 0,
                1 if current["notify_price_moves"] else 0,
                1 if current["notify_volume_spikes"] else 0,
                1 if current["notify_risk_changes"] else 0,
                1 if current["notify_news_events"] else 0,
                current["price_move_threshold_pct"],
                current["volume_spike_multiplier"],
                current["cooldown_seconds"],
                current.get("last_visited_at"),
                current.get("last_monitor_run_at"),
                now_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_notification_preferences(clean_owner)


def touch_last_visited(owner_id: str = "default") -> str:
    """Record the user's latest review/visit timestamp for 'since last visit' queries."""
    clean_owner = _clean_owner_id(owner_id)
    prefs = get_notification_preferences(clean_owner)
    now_iso = utc_now_iso()
    conn = _get_connection()
    try:
        conn.execute(
            """
            INSERT INTO watchlist_notification_preferences (
                owner_id, monitoring_enabled, monitor_interval_seconds,
                in_app_enabled, telegram_enabled, min_severity,
                notify_price_targets, notify_price_moves, notify_volume_spikes,
                notify_risk_changes, notify_news_events,
                price_move_threshold_pct, volume_spike_multiplier, cooldown_seconds,
                last_visited_at, last_monitor_run_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id) DO UPDATE SET
                last_visited_at = excluded.last_visited_at,
                updated_at = excluded.updated_at
            """,
            (
                clean_owner,
                1 if prefs["monitoring_enabled"] else 0,
                prefs["monitor_interval_seconds"],
                1 if prefs["in_app_enabled"] else 0,
                1 if prefs["telegram_enabled"] else 0,
                prefs["min_severity"],
                1 if prefs["notify_price_targets"] else 0,
                1 if prefs["notify_price_moves"] else 0,
                1 if prefs["notify_volume_spikes"] else 0,
                1 if prefs["notify_risk_changes"] else 0,
                1 if prefs["notify_news_events"] else 0,
                prefs["price_move_threshold_pct"],
                prefs["volume_spike_multiplier"],
                prefs["cooldown_seconds"],
                now_iso,
                prefs.get("last_monitor_run_at"),
                now_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return now_iso


def _record_last_monitor_run(owner_id: str, run_iso: str) -> None:
    clean_owner = _clean_owner_id(owner_id)
    prefs = get_notification_preferences(clean_owner)
    conn = _get_connection()
    try:
        conn.execute(
            """
            INSERT INTO watchlist_notification_preferences (
                owner_id, monitoring_enabled, monitor_interval_seconds,
                in_app_enabled, telegram_enabled, min_severity,
                notify_price_targets, notify_price_moves, notify_volume_spikes,
                notify_risk_changes, notify_news_events,
                price_move_threshold_pct, volume_spike_multiplier, cooldown_seconds,
                last_visited_at, last_monitor_run_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id) DO UPDATE SET
                last_monitor_run_at = excluded.last_monitor_run_at,
                updated_at = excluded.updated_at
            """,
            (
                clean_owner,
                1 if prefs["monitoring_enabled"] else 0,
                prefs["monitor_interval_seconds"],
                1 if prefs["in_app_enabled"] else 0,
                1 if prefs["telegram_enabled"] else 0,
                prefs["min_severity"],
                1 if prefs["notify_price_targets"] else 0,
                1 if prefs["notify_price_moves"] else 0,
                1 if prefs["notify_volume_spikes"] else 0,
                1 if prefs["notify_risk_changes"] else 0,
                1 if prefs["notify_news_events"] else 0,
                prefs["price_move_threshold_pct"],
                prefs["volume_spike_multiplier"],
                prefs["cooldown_seconds"],
                prefs.get("last_visited_at"),
                run_iso,
                run_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _save_monitoring_event(ev: dict[str, Any]) -> bool:
    """Persist monitoring event idempotently by dedup_key. Returns True if newly inserted."""
    conn = _get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT OR IGNORE INTO watchlist_events (
                event_id, owner_id, ticker, event_type, severity, title, explanation,
                previous_value, current_value, source, observation_timestamp,
                detected_at, data_freshness, reviewed, reviewed_at, dedup_key, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)
            """,
            (
                ev["event_id"],
                ev["owner_id"],
                ev["ticker"],
                ev["event_type"],
                ev["severity"],
                ev["title"],
                ev["explanation"],
                ev.get("previous_value"),
                ev.get("current_value"),
                ev["source"],
                ev.get("observation_timestamp"),
                ev["detected_at"],
                ev["data_freshness"],
                ev["dedup_key"],
                json.dumps(ev.get("metadata") or {}),
            ),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_monitoring_events(
    *,
    owner_id: str = "default",
    ticker: str | None = None,
    unreviewed_only: bool = False,
    since_iso: str | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Return bounded monitoring events scoped to owner_id."""
    clean_owner = _clean_owner_id(owner_id)
    bounded_limit = max(1, min(int(limit), 200))
    clauses = ["owner_id = ?"]
    params: list[Any] = [clean_owner]

    if ticker:
        clauses.append("ticker = ?")
        params.append(ticker.upper().strip())
    if unreviewed_only:
        clauses.append("reviewed = 0")
    if since_iso:
        clauses.append("detected_at >= ?")
        params.append(since_iso)

    where_sql = "WHERE " + " AND ".join(clauses)
    conn = _get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT event_id, owner_id, ticker, event_type, severity, title, explanation,
                   previous_value, current_value, source, observation_timestamp,
                   detected_at, data_freshness, reviewed, reviewed_at, dedup_key, metadata_json
            FROM watchlist_events
            {where_sql}
            ORDER BY detected_at DESC, event_id DESC
            LIMIT ?
            """,
            params + [bounded_limit],
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reviewed"] = bool(d.get("reviewed"))
            raw_meta = d.pop("metadata_json", None)
            d["metadata"] = json.loads(raw_meta) if raw_meta else {}
            out.append(d)
        return out
    finally:
        conn.close()


def mark_event_reviewed(event_id: str, *, owner_id: str = "default") -> bool:
    """Mark a single monitoring event reviewed for the authorized owner."""
    clean_owner = _clean_owner_id(owner_id)
    now_iso = utc_now_iso()
    conn = _get_connection()
    try:
        cur = conn.execute(
            "UPDATE watchlist_events SET reviewed = 1, reviewed_at = ? WHERE event_id = ? AND owner_id = ?",
            (now_iso, event_id, clean_owner),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_all_events_reviewed(*, owner_id: str = "default") -> int:
    """Mark all unreviewed events reviewed and update last_visited_at."""
    clean_owner = _clean_owner_id(owner_id)
    now_iso = utc_now_iso()
    conn = _get_connection()
    try:
        cur = conn.execute(
            "UPDATE watchlist_events SET reviewed = 1, reviewed_at = ? WHERE owner_id = ? AND reviewed = 0",
            (now_iso, clean_owner),
        )
        conn.commit()
        count = cur.rowcount
    finally:
        conn.close()
    touch_last_visited(clean_owner)
    return count


def _event_enabled_in_prefs(event_type: str, prefs: dict[str, Any]) -> bool:
    mapping = {
        "price_target": "notify_price_targets",
        "price_move": "notify_price_moves",
        "volume_spike": "notify_volume_spikes",
        "risk_change": "notify_risk_changes",
        "corporate_announcement": "notify_news_events",
        "regulatory_event": "notify_risk_changes",
        "news": "notify_news_events",
    }
    pref_key = mapping.get(event_type, "notify_news_events")
    return bool(prefs.get(pref_key, True))


def _in_cooldown(owner_id: str, ticker: str, event_type: str, cooldown_sec: int) -> bool:
    if cooldown_sec <= 0:
        return False
    from src.alerts.store import alert_store
    recent = alert_store.get_deliveries(owner_id=owner_id, ticker=ticker, limit=10)
    now_ts = datetime.now(timezone.utc).timestamp()
    for d in recent:
        if d.get("event_type") == event_type and d.get("status") == "sent":
            try:
                dt = datetime.fromisoformat(str(d["attempt_timestamp"]).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if (now_ts - dt.timestamp()) < cooldown_sec:
                    return True
            except Exception:
                pass
    return False


def _dispatch_notifications_for_event(ev: dict[str, Any], prefs: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply user preferences, severity gates, cooldowns, and deliver notifications safely."""
    from src.alerts.store import alert_store
    from src.alerts.telegram_notifier import telegram_notifier

    owner_id = ev["owner_id"]
    ticker = ev["ticker"]
    ev_type = ev["event_type"]
    ev_sev = str(ev.get("severity") or "info").lower()
    min_sev = str(prefs.get("min_severity") or "info").lower()

    if not prefs.get("monitoring_enabled", True):
        return []
    if not _event_enabled_in_prefs(ev_type, prefs):
        return []
    if _SEVERITY_RANK.get(ev_sev, 0) < _SEVERITY_RANK.get(min_sev, 0):
        return []

    cooldown = int(prefs.get("cooldown_seconds") or 0)
    if _in_cooldown(owner_id, ticker, ev_type, cooldown):
        alert_store.record_delivery(
            alert_id=ev["event_id"],
            channel="in_app",
            status="suppressed_cooldown",
            owner_id=owner_id,
            ticker=ticker,
            event_id=ev["event_id"],
            event_type=ev_type,
            payload=ev["title"],
            response_or_error=f"Suppressed within {cooldown}s cooldown window",
        )
        return []

    receipts: list[dict[str, Any]] = []
    if prefs.get("in_app_enabled", True):
        alert_store.record_delivery(
            alert_id=ev["event_id"],
            channel="in_app",
            status="sent",
            owner_id=owner_id,
            ticker=ticker,
            event_id=ev["event_id"],
            event_type=ev_type,
            payload=ev["title"],
        )
        receipts.append({"channel": "in_app", "status": "sent", "event_id": ev["event_id"]})

    if prefs.get("telegram_enabled", False):
        alert_obj = AlertRecord(
            alert_id=ev["event_id"],
            rule_id=f"wl_monitor_{owner_id}_{ev_type}",
            rule_name=f"Watchlist {ev_type.replace('_', ' ').title()}",
            rule_type=ev_type,
            ticker=ticker,
            severity=AlertSeverity(ev_sev if ev_sev in _SEVERITY_RANK else "info"),
            status=AlertStatus.ACTIVE,
            title=ev["title"],
            message=ev["explanation"],
            observation_timestamp=ev.get("observation_timestamp"),
            retrieved_at=ev["detected_at"],
            data_freshness=ev["data_freshness"],
            feed_type="watchlist_monitor",
            dedup_key=ev["dedup_key"],
        )
        tg_res = telegram_notifier.dispatch(alert_obj)
        alert_store.record_delivery(
            alert_id=ev["event_id"],
            channel="telegram",
            status=tg_res.get("status", "failed"),
            owner_id=owner_id,
            ticker=ticker,
            event_id=ev["event_id"],
            event_type=ev_type,
            attempt_count=int(tg_res.get("attempt_count") or 1),
            payload=ev["title"],
            response_or_error=tg_res.get("message_id") or tg_res.get("error"),
        )
        receipts.append({"channel": "telegram", "status": tg_res.get("status"), "event_id": ev["event_id"]})

    return receipts


def _is_corporate_announcement(headline: str) -> bool:
    hl = headline.lower()
    return any(kw in hl for kw in _CORPORATE_KEYWORDS)


def run_watchlist_monitoring_cycle(
    *,
    owner_id: str | None = None,
    include_news: bool = True,
    telemetry_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one deterministic event-driven monitoring cycle for one or all watchlist owners."""
    from src.alerts.engine import alert_engine

    now_iso = utc_now_iso()
    conn = _get_connection()
    try:
        if owner_id is not None:
            owners = [_clean_owner_id(owner_id)]
        else:
            rows = conn.execute("SELECT DISTINCT owner_id FROM watchlist").fetchall()
            owners = [str(r["owner_id"]) for r in rows] if rows else []
    finally:
        conn.close()

    total_events: list[dict[str, Any]] = []
    total_notifications: list[dict[str, Any]] = []
    tickers_checked = 0

    for own in owners:
        prefs = get_notification_preferences(own)
        if not prefs.get("monitoring_enabled", True):
            continue

        wl = list_watchlist(owner_id=own)
        for item in wl.get("items", []):
            ticker = item["ticker"]
            tickers_checked += 1
            override = (telemetry_overrides or {}).get(ticker, {})
            merged = {**item, **override}

            freshness = str(merged.get("data_freshness") or "cached").lower()
            is_synthetic = bool(merged.get("is_synthetic", False))
            raw_price = merged.get("latest_price")
            valid_price = (
                not is_synthetic
                and freshness not in ("stale", "unavailable", "missing")
                and raw_price is not None
                and math.isfinite(float(raw_price))
                and float(raw_price) > 0
            )
            obs_ts = merged.get("market_data_as_of") or merged.get("market_updated_at") or merged.get("updated_at") or now_iso
            obs_key = str(obs_ts)[:19]

            candidate_events: list[dict[str, Any]] = []

            # 1. Watchlist Price Target Crossings (only on valid real prices)
            if valid_price and prefs.get("notify_price_targets", True):
                eval_data = {
                    "latest_price": float(raw_price),
                    "change_pct": merged.get("change_pct"),
                    "volume": merged.get("volume"),
                    "data_freshness": freshness,
                    "market_event_timestamp": obs_ts,
                    "retrieved_at": now_iso,
                    "is_synthetic": False,
                }
                fired_alerts = alert_engine.evaluate_watchlist_alerts(ticker, eval_data, owner_id=own)
                for alt in fired_alerts:
                    prev_p = (alt.evidence_context or {}).get("previous_price")
                    candidate_events.append({
                        "event_id": alt.alert_id,
                        "owner_id": own,
                        "ticker": ticker,
                        "event_type": "price_target",
                        "severity": alt.severity.value if hasattr(alt.severity, "value") else str(alt.severity),
                        "title": alt.title,
                        "explanation": alt.message,
                        "previous_value": f"₹{prev_p:,.2f}" if prev_p is not None else None,
                        "current_value": f"₹{alt.trigger_value:,.2f}" if alt.trigger_value is not None else None,
                        "source": "Dakota Watchlist Price Target Engine",
                        "observation_timestamp": obs_ts,
                        "detected_at": now_iso,
                        "data_freshness": freshness,
                        "dedup_key": f"ev_pt:{own}:{alt.dedup_key}",
                        "metadata": {"alert_id": alt.alert_id, "threshold": alt.threshold_value},
                    })

            # 2. Significant Daily Price Movement (validated prices only)
            raw_chg = merged.get("change_pct")
            if valid_price and prefs.get("notify_price_moves", True) and raw_chg is not None:
                chg = float(raw_chg)
                move_th = float(prefs.get("price_move_threshold_pct") or 3.0)
                if math.isfinite(chg) and abs(chg) >= move_th:
                    sev = "warning" if abs(chg) >= 5.0 else "info"
                    direction = "surged" if chg > 0 else "dropped"
                    candidate_events.append({
                        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                        "owner_id": own,
                        "ticker": ticker,
                        "event_type": "price_move",
                        "severity": sev,
                        "title": f"{ticker} {direction} {chg:+.2f}% (₹{float(raw_price):,.2f})",
                        "explanation": (
                            f"{ticker} recorded a {chg:+.2f}% session move to ₹{float(raw_price):,.2f}, "
                            f"exceeding your ±{move_th:.1f}% threshold."
                        ),
                        "previous_value": None,
                        "current_value": f"{chg:+.2f}%",
                        "source": "Dakota Market Telemetry (NSE/BSE)",
                        "observation_timestamp": obs_ts,
                        "detected_at": now_iso,
                        "data_freshness": freshness,
                        "dedup_key": f"ev_move:{own}:{ticker}:{obs_key}:{chg:.1f}",
                        "metadata": {"latest_price": float(raw_price), "change_pct": chg},
                    })

            # 3. Unusual Volume Spike (validated volume only)
            vol = merged.get("volume")
            avg_vol = merged.get("avg_volume")
            if valid_price and prefs.get("notify_volume_spikes", True) and vol is not None and avg_vol is not None:
                if float(avg_vol) > 0 and float(vol) > 0:
                    ratio = round(float(vol) / float(avg_vol), 2)
                    vol_mult = float(prefs.get("volume_spike_multiplier") or 2.0)
                    if ratio >= vol_mult:
                        sev = "warning" if ratio >= 3.5 else "info"
                        candidate_events.append({
                            "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                            "owner_id": own,
                            "ticker": ticker,
                            "event_type": "volume_spike",
                            "severity": sev,
                            "title": f"{ticker} Volume Spike {ratio:.1f}x Average",
                            "explanation": (
                                f"Trading volume on {ticker} reached {int(vol):,} shares ({ratio:.1f}x "
                                f"of 20-day average {int(avg_vol):,})."
                            ),
                            "previous_value": f"{int(avg_vol):,}",
                            "current_value": f"{int(vol):,} ({ratio:.1f}x)",
                            "source": "Dakota Volume Surveillance",
                            "observation_timestamp": obs_ts,
                            "detected_at": now_iso,
                            "data_freshness": freshness,
                            "dedup_key": f"ev_vol:{own}:{ticker}:{obs_key}:{ratio:.1f}",
                            "metadata": {"volume": int(vol), "avg_volume": float(avg_vol), "ratio": ratio},
                        })

            # 4. Risk-Score Changes
            sc_chg = merged.get("score_change")
            if prefs.get("notify_risk_changes", True) and sc_chg is not None and abs(float(sc_chg)) >= 5.0:
                sc_val = merged.get("score")
                prev_sc = merged.get("previous_score")
                band = merged.get("band") or "Unknown"
                sev = "critical" if (band == "High" or float(sc_chg) >= 15.0) else "warning"
                reason = merged.get("change_reason") or "Forensic pillar update"
                candidate_events.append({
                    "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                    "owner_id": own,
                    "ticker": ticker,
                    "event_type": "risk_change",
                    "severity": sev,
                    "title": f"{ticker} Risk Score Shifted {float(sc_chg):+.1f} pts ({band})",
                    "explanation": f"Forensic risk score changed from {prev_sc} to {sc_val}/100 ({band}). Cause: {reason}.",
                    "previous_value": f"{prev_sc}/100" if prev_sc is not None else None,
                    "current_value": f"{sc_val}/100 ({band})",
                    "source": "Dakota 5-Pillar Forensic Risk Engine",
                    "observation_timestamp": obs_ts,
                    "detected_at": now_iso,
                    "data_freshness": freshness,
                    "dedup_key": f"ev_risk:{own}:{ticker}:{sc_val}:{float(sc_chg):.1f}",
                    "metadata": {"score": sc_val, "previous_score": prev_sc, "score_change": float(sc_chg)},
                })

            # 5. Official Regulatory Events
            if prefs.get("notify_risk_changes", True):
                try:
                    from src.surveillance.evidence import evidence_registry
                    for reg_ev in evidence_registry.get_events_for_ticker(ticker)[:2]:
                        candidate_events.append({
                            "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                            "owner_id": own,
                            "ticker": ticker,
                            "event_type": "regulatory_event",
                            "severity": "critical",
                            "title": f"{ticker} Regulatory Action ({reg_ev.regulator_or_authority})",
                            "explanation": reg_ev.summary,
                            "previous_value": None,
                            "current_value": reg_ev.label.value,
                            "source": f"Official Archive ({reg_ev.regulator_or_authority})",
                            "observation_timestamp": reg_ev.start_date or reg_ev.end_date,
                            "detected_at": now_iso,
                            "data_freshness": "verified_archive",
                            "dedup_key": f"ev_reg:{own}:{ticker}:{reg_ev.event_id}",
                            "metadata": {"order_reference": reg_ev.order_reference},
                        })
                except Exception:
                    pass

            # 6. Corporate Announcements, Earnings & Relevant News
            if include_news and prefs.get("notify_news_events", True):
                try:
                    from src.market.watchlist_intelligence import _get_cached_news
                    news_res = _get_cached_news(ticker)
                    for art in news_res.get("articles", [])[:3]:
                        hl = str(art.get("headline") or "").strip()
                        if not hl:
                            continue
                        is_corp = _is_corporate_announcement(hl)
                        hl_hash = hashlib.sha256(hl.lower().encode("utf-8")).hexdigest()[:12]
                        candidate_events.append({
                            "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                            "owner_id": own,
                            "ticker": ticker,
                            "event_type": "corporate_announcement" if is_corp else "news",
                            "severity": "warning" if is_corp else "info",
                            "title": hl[:180],
                            "explanation": f"{'Corporate/earnings announcement' if is_corp else 'Market headline'} reported by {art.get('source', 'News RSS')}: {hl}",
                            "previous_value": None,
                            "current_value": "Announcement" if is_corp else "Headline",
                            "source": str(art.get("source") or "Market News RSS"),
                            "observation_timestamp": art.get("published_at") or now_iso,
                            "detected_at": now_iso,
                            "data_freshness": art.get("data_freshness", "live_rss"),
                            "dedup_key": f"ev_news:{own}:{ticker}:{hl_hash}",
                            "metadata": {"url": art.get("link")},
                        })
                except Exception as news_exc:
                    logger.debug("Watchlist news monitor skipped for %s: %s", ticker, news_exc)

            for ev in candidate_events:
                if _save_monitoring_event(ev):
                    total_events.append(ev)
                    receipts = _dispatch_notifications_for_event(ev, prefs)
                    total_notifications.extend(receipts)

        _record_last_monitor_run(own, now_iso)

    return {
        "status": "completed",
        "detected_at": now_iso,
        "owners_evaluated": len(owners),
        "tickers_checked": tickers_checked,
        "events_detected": len(total_events),
        "notifications_dispatched": len(total_notifications),
        "events": total_events,
    }


class WatchlistMonitorScheduler:
    """Singleton asyncio scheduler driving periodic, market-aware watchlist monitoring."""

    _instance: WatchlistMonitorScheduler | None = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._running = False
        self._bg_task: asyncio.Task | None = None
        self._run_lock = asyncio.Lock()
        self._last_run_at: str | None = None
        self._last_duration_ms: float = 0.0
        self._run_count: int = 0
        self._events_total: int = 0
        self._last_error: str | None = None

    @classmethod
    def get_instance(cls) -> WatchlistMonitorScheduler:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @property
    def is_running(self) -> bool:
        return self._running and self._bg_task is not None and not self._bg_task.done()

    async def start(self) -> None:
        enabled = os.getenv("DAKOTA_WATCHLIST_MONITOR_ENABLED", "1").strip().lower() in ("1", "true", "yes")
        if not enabled:
            logger.info("WatchlistMonitorScheduler disabled by DAKOTA_WATCHLIST_MONITOR_ENABLED=0.")
            return
        if self.is_running:
            logger.info("WatchlistMonitorScheduler already running (duplicate start prevented).")
            return
        self._running = True
        self._bg_task = asyncio.create_task(self._loop(), name="DakotaWatchlistMonitor")
        logger.info("WatchlistMonitorScheduler started.")

    async def stop(self) -> None:
        self._running = False
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        logger.info("WatchlistMonitorScheduler stopped cleanly.")

    async def _loop(self) -> None:
        while self._running:
            try:
                from src.ingest.market_data import is_indian_market_open
                is_open, _, _ = is_indian_market_open()
                prefs = await asyncio.to_thread(get_notification_preferences, "default")
                base_iv = max(30, int(prefs.get("monitor_interval_seconds") or 60))
                sleep_sec = base_iv if is_open else max(base_iv, 900)
                await asyncio.sleep(sleep_sec)
                if not self._running:
                    break
                # Avoid external news polling during closed market hours/holidays
                await self.run_once(include_news=is_open)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("WatchlistMonitorScheduler tick failed: %s", exc)
                await asyncio.sleep(15.0)

    async def run_once(
        self,
        *,
        owner_id: str | None = None,
        include_news: bool = True,
    ) -> dict[str, Any]:
        if self._run_lock.locked():
            return {"status": "skipped", "reason": "monitoring_in_progress"}

        async with self._run_lock:
            t0 = time.perf_counter()
            try:
                res = await asyncio.to_thread(
                    run_watchlist_monitoring_cycle,
                    owner_id=owner_id,
                    include_news=include_news,
                )
                self._last_run_at = res.get("detected_at") or utc_now_iso()
                self._last_duration_ms = round((time.perf_counter() - t0) * 1000, 2)
                self._run_count += 1
                self._events_total += int(res.get("events_detected") or 0)
                self._last_error = None
                return {**res, "duration_ms": self._last_duration_ms}
            except Exception as exc:
                self._last_error = str(exc)
                raise

    def get_status(self, *, owner_id: str = "default") -> dict[str, Any]:
        from src.alerts.telegram_notifier import telegram_notifier
        from src.ingest.market_data import is_indian_market_open

        prefs = get_notification_preferences(owner_id)
        is_open, session_label, _ = is_indian_market_open()
        tg = telegram_notifier.get_diagnostic_status()
        unreviewed_count = len(list_monitoring_events(owner_id=owner_id, unreviewed_only=True, limit=200))
        return {
            "status": "running" if self.is_running else "idle",
            "scheduler_running": self.is_running,
            "monitoring_enabled": bool(prefs.get("monitoring_enabled", True)),
            "monitor_interval_seconds": prefs.get("monitor_interval_seconds", 60),
            "is_market_open": is_open,
            "market_session": session_label,
            "last_run_at": self._last_run_at or prefs.get("last_monitor_run_at"),
            "last_duration_ms": self._last_duration_ms,
            "run_count": self._run_count,
            "events_detected_total": self._events_total,
            "unreviewed_events": unreviewed_count,
            "last_error": self._last_error,
            "telegram": tg,
            "provenance": make_provenance(
                status="available",
                source="dakota:watchlist_monitor",
                is_synthetic=False,
                data_quality="validated",
            ),
        }


watchlist_monitor_scheduler = WatchlistMonitorScheduler.get_instance()
