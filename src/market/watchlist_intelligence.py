"""Watchlist Event Intelligence Engine for Dakota.

Collects and normalizes bounded, provenance-preserving intelligence across all
tracked watchlist equities:
- Latest validated price, daily movement, and target proximity
- Recent risk-score changes and forensic audit trail
- Alert status and persisted alert history
- Available company news and official regulatory/corporate events
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from src.market.provenance import make_provenance, utc_now_iso

logger = logging.getLogger(__name__)

_NEWS_CACHE_LOCK = threading.Lock()
_NEWS_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_NEWS_CACHE_TTL_SEC = 120.0
_NEWS_CACHE_MAX_ITEMS = 64


def clear_watchlist_intelligence_cache() -> None:
    """Clear the bounded per-ticker news cache (primarily for tests/refresh)."""
    with _NEWS_CACHE_LOCK:
        _NEWS_CACHE.clear()


def _get_cached_news(ticker: str) -> dict[str, Any]:
    now_mono = time.monotonic()
    with _NEWS_CACHE_LOCK:
        cached = _NEWS_CACHE.get(ticker)
        if cached and (now_mono - cached[0]) < _NEWS_CACHE_TTL_SEC:
            _NEWS_CACHE.move_to_end(ticker)
            return dict(cached[1])

    articles: list[dict[str, Any]] = []
    any_error = False
    try:
        from src.evidence import news_analyzer

        def _fetch_y() -> tuple[list[dict[str, Any]], bool]:
            try:
                return (news_analyzer.fetch_yahoo_news(ticker, max_items=2) or []), False
            except Exception as exc:
                logger.debug("Yahoo news fetch failed for %s: %s", ticker, exc)
                return [], True

        def _fetch_g() -> tuple[list[dict[str, Any]], bool]:
            try:
                return (news_analyzer.fetch_google_news(ticker, max_items=2) or []), False
            except Exception as exc:
                logger.debug("Google news fetch failed for %s: %s", ticker, exc)
                return [], True

        with ThreadPoolExecutor(max_workers=2) as pool:
            fy = pool.submit(_fetch_y)
            fg = pool.submit(_fetch_g)
            y_items, y_err = fy.result()
            g_items, g_err = fg.result()

        any_error = y_err or g_err
        for a in y_items:
            articles.append({
                "headline": a.get("headline", ""),
                "source": f"Yahoo Finance ({a.get('source', 'Yahoo')})",
                "published_at": a.get("published_at"),
                "link": a.get("link"),
                "data_freshness": "live_rss",
            })

        seen = {a["headline"].strip().lower() for a in articles if a.get("headline")}
        for a in g_items:
            hl = str(a.get("headline", "")).strip()
            if hl and hl.lower() not in seen:
                seen.add(hl.lower())
                articles.append({
                    "headline": hl,
                    "source": f"Google News ({a.get('source', 'Google')})",
                    "published_at": a.get("published_at"),
                    "link": a.get("link"),
                    "data_freshness": "live_rss",
                })
    except Exception as exc:
        any_error = True
        logger.debug("News analyzer import failed: %s", exc)

    status = "available" if articles else ("unavailable" if any_error else "empty")
    result = {"news_status": status, "articles": articles[:3]}

    with _NEWS_CACHE_LOCK:
        _NEWS_CACHE[ticker] = (now_mono, result)
        _NEWS_CACHE.move_to_end(ticker)
        while len(_NEWS_CACHE) > _NEWS_CACHE_MAX_ITEMS:
            _NEWS_CACHE.popitem(last=False)

    return result


def _compute_target_proximity(item: dict[str, Any]) -> dict[str, Any]:
    price = item.get("latest_price")
    target = item.get("target_price")
    above = item.get("alert_above")
    below = item.get("alert_below")

    def _dist_pct(th: float | None) -> float | None:
        if price is None or th is None or float(price) <= 0:
            return None
        return round(((float(th) - float(price)) / float(price)) * 100.0, 2)

    t_dist = _dist_pct(target)
    a_dist = _dist_pct(above)
    b_dist = _dist_pct(below)

    approaching = False
    for d in (t_dist, a_dist, b_dist):
        if d is not None and abs(d) <= 3.0:
            approaching = True
            break

    return {
        "target_distance_pct": t_dist,
        "alert_above_distance_pct": a_dist,
        "alert_below_distance_pct": b_dist,
        "approaching": approaching,
    }


def build_watchlist_intelligence_context(
    *,
    include_news: bool = True,
    max_tickers: int = 15,
    owner_id: str = "default",
) -> dict[str, Any]:
    """Build normalized, provenance-tagged intelligence across the authorized owner's watchlist."""
    from src.alerts.store import alert_store
    from src.market.universe_manager import get_stock_risk_history_batch
    from src.market.watchlist import list_watchlist

    wl = list_watchlist(owner_id=owner_id)
    raw_items = wl.get("items", [])[:max(1, min(max_tickers, 25))]
    now_iso = utc_now_iso()

    if not raw_items:
        return {
            "status": "ok",
            "owner_id": wl.get("owner_id", owner_id),
            "count": 0,
            "items": [],
            "events": [],
            "alerts": [],
            "freshness_summary": {"fresh": 0, "cached": 0, "stale": 0, "unavailable": 0},
            "as_of": now_iso,
            "provenance": make_provenance(
                status="available",
                source="dakota:watchlist_intelligence",
                is_synthetic=False,
                data_quality="validated",
            ),
        }

    enriched_items: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    all_alerts: list[dict[str, Any]] = []
    freshness_counts = {"fresh": 0, "cached": 0, "stale": 0, "unavailable": 0}

    tickers_list = [str(it.get("ticker", "")).upper().strip() for it in raw_items if str(it.get("ticker", "")).strip()]

    # Batch load risk history & alerts across all watchlist tickers (eliminates 2N SQLite roundtrips)
    try:
        risk_history_map = get_stock_risk_history_batch(tickers_list, limit_per_ticker=3)
    except Exception:
        risk_history_map = {}

    try:
        alerts_map = alert_store.get_alerts_for_tickers(tickers_list, limit_per_ticker=8)
    except Exception:
        alerts_map = {}

    # Pre-fetch news concurrently across the first 8 tickers when requested
    news_map: dict[str, dict[str, Any]] = {}
    if include_news:
        news_targets = [
            str(it.get("ticker", "")).upper().strip()
            for it in raw_items[:8]
            if str(it.get("ticker", "")).strip()
        ]
        if len(news_targets) > 1:
            with ThreadPoolExecutor(max_workers=min(6, len(news_targets))) as pool:
                futs = {tk: pool.submit(_get_cached_news, tk) for tk in news_targets}
                for tk, fut in futs.items():
                    try:
                        news_map[tk] = fut.result()
                    except Exception:
                        news_map[tk] = {"news_status": "unavailable", "articles": []}
        elif len(news_targets) == 1:
            news_map[news_targets[0]] = _get_cached_news(news_targets[0])

    for idx, item in enumerate(raw_items):
        ticker = str(item.get("ticker", "")).upper().strip()
        freshness = str(item.get("data_freshness") or "cached").lower()
        if freshness in freshness_counts:
            freshness_counts[freshness] += 1
        elif freshness in ("missing",):
            freshness_counts["unavailable"] += 1
        else:
            freshness_counts["cached"] += 1

        mkt_ts = item.get("market_data_as_of") or item.get("market_updated_at") or item.get("updated_at")
        proximity = _compute_target_proximity(item)

        # 1. Risk history (from batch query)
        risk_history = risk_history_map.get(ticker, [])

        score_change = item.get("score_change")
        if (score_change is None or score_change == 0.0) and risk_history:
            latest_rh = risk_history[0]
            if latest_rh.get("score_change"):
                score_change = latest_rh.get("score_change")

        # 2. Recent alerts from AlertStore (from batch query, scoped to this owner)
        ticker_alerts: list[dict[str, Any]] = []
        try:
            recs = alerts_map.get(ticker, [])
            for rec in recs:
                ev_owner = (rec.evidence_context or {}).get("owner_id")
                if ev_owner is not None and ev_owner != owner_id:
                    continue
                d = rec.model_dump()
                ticker_alerts.append(d)
                all_alerts.append(d)
                events.append({
                    "ticker": ticker,
                    "source": f"Dakota Alert Engine ({rec.rule_type})",
                    "timestamp": rec.created_at,
                    "data_freshness": rec.data_freshness,
                    "event_type": "price_alert",
                    "title": rec.title,
                    "summary": rec.message,
                    "supporting_evidence": {
                        "alert_id": rec.alert_id,
                        "status": rec.status.value if hasattr(rec.status, "value") else str(rec.status),
                        "trigger_value": rec.trigger_value,
                        "threshold_value": rec.threshold_value,
                    },
                })
        except Exception as exc:
            logger.debug("Alert lookup failed for %s: %s", ticker, exc)

        # 3. Significant price move event
        chg = item.get("change_pct")
        price = item.get("latest_price")
        if price is not None and chg is not None and abs(float(chg)) >= 2.0:
            events.append({
                "ticker": ticker,
                "source": "Dakota Market Cache (NSE/BSE)",
                "timestamp": mkt_ts,
                "data_freshness": freshness,
                "event_type": "price_move",
                "title": f"{ticker} Moved {float(chg):+.2f}% (₹{float(price):,.2f})",
                "summary": f"Latest validated price is ₹{float(price):,.2f} with a {float(chg):+.2f}% session move.",
                "supporting_evidence": {"latest_price": price, "change_pct": chg, "volume": item.get("volume")},
            })

        # 4. Risk score change event
        if score_change is not None and abs(float(score_change)) >= 5.0:
            reason = item.get("change_reason") or (risk_history[0].get("change_reason") if risk_history else "") or "Risk factor update"
            events.append({
                "ticker": ticker,
                "source": "Dakota 5-Pillar Forensic Risk Engine",
                "timestamp": (risk_history[0].get("calculated_at") if risk_history else None) or mkt_ts,
                "data_freshness": freshness,
                "event_type": "risk_change",
                "title": f"{ticker} Risk Score Shifted {float(score_change):+.1f} pts ({item.get('score')}/100 {item.get('band')})",
                "summary": f"Forensic risk score changed by {float(score_change):+.1f} points. Reason: {reason}.",
                "supporting_evidence": {
                    "score": item.get("score"),
                    "previous_score": item.get("previous_score"),
                    "score_change": score_change,
                    "band": item.get("band"),
                },
            })

        # 5. News (bounded to first 8 items, prefetched concurrently above)
        news_articles: list[dict[str, Any]] = []
        news_status = "skipped"
        if include_news and idx < 8:
            news_res = news_map.get(ticker) or _get_cached_news(ticker)
            news_status = news_res["news_status"]
            news_articles = news_res["articles"]
            for art in news_articles:
                events.append({
                    "ticker": ticker,
                    "source": art.get("source") or "Market News RSS",
                    "timestamp": art.get("published_at"),
                    "data_freshness": art.get("data_freshness", "live_rss"),
                    "event_type": "news",
                    "title": art.get("headline", ""),
                    "summary": art.get("headline", ""),
                    "supporting_evidence": {"url": art.get("link")},
                })

        # 6. Official regulatory/corporate events
        reg_events: list[dict[str, Any]] = []
        try:
            from src.surveillance.evidence import evidence_registry
            for ev in evidence_registry.get_events_for_ticker(ticker)[:2]:
                ev_dict = ev.to_dict()
                reg_events.append(ev_dict)
                events.append({
                    "ticker": ticker,
                    "source": f"Official Archive ({ev.regulator_or_authority})",
                    "timestamp": ev.start_date or ev.end_date,
                    "data_freshness": "verified_archive",
                    "event_type": "regulatory_event",
                    "title": f"{ticker}: {ev.regulator_or_authority} Finding ({ev.label.value})",
                    "summary": ev.summary,
                    "supporting_evidence": {"order_reference": ev.order_reference, "url": ev.source_url_or_id},
                })
        except Exception:
            pass

        enriched_items.append({
            **item,
            "score_change": score_change,
            "target_proximity": proximity,
            "recent_alerts": ticker_alerts,
            "active_alert_count": sum(1 for a in ticker_alerts if a.get("status") == "active"),
            "risk_history": risk_history,
            "news": news_articles,
            "news_status": news_status,
            "regulatory_events": reg_events,
        })

    # Sort events chronologically descending (best-effort ISO sort)
    events.sort(key=lambda e: str(e.get("timestamp") or ""), reverse=True)
    all_alerts.sort(key=lambda a: str(a.get("created_at") or ""), reverse=True)

    return {
        "status": "ok",
        "owner_id": wl.get("owner_id", owner_id),
        "count": len(enriched_items),
        "items": enriched_items,
        "events": events[:40],
        "alerts": all_alerts[:30],
        "freshness_summary": freshness_counts,
        "as_of": now_iso,
        "provenance": make_provenance(
            status="available",
            source="dakota:watchlist_intelligence",
            is_synthetic=False,
            data_quality="validated",
        ),
    }
