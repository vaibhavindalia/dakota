"""Dakota FastAPI backend — real-data investigation build.

Core flow:
    tip -> parser -> NSE/BSE -> indicators -> news -> social -> company -> index
         -> coordination -> explainable available-evidence score

External integrations are credential-gated. Missing credentials are surfaced as
coverage gaps and are never treated as clean evidence.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from src.security.config_guard import (
    get_trusted_origins,
    is_telegram_enabled,
    load_project_env,
)
from src.security.redaction import install_log_redaction, redact_secrets, safe_error_detail

load_project_env()
install_log_redaction()

logger = logging.getLogger(__name__)

import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from src.security.auth import (
    replay_cache,
    require_admin_auth,
    require_api_auth,
    require_authenticated_owner,
)
from src.security.middleware import (
    RequestSizeLimitMiddleware,
    RequestTimeoutMiddleware,
    SlidingWindowRateLimitMiddleware,
)
from src.security.validation import (
    safe_content_disposition,
    validate_exchange,
    validate_identifier,
    validate_outbound_webhook_url,
    validate_ticker,
)

from src.connectors.config import public_status
from src.connectors.telegram import (
    extract_tip_update,
    send_message,
    set_webhook,
    verify_webhook_secret,
)
from src.connectors.whatsapp import extract_messages, send_text, verify_signature, verify_webhook
from src.investigation.tip_investigator import investigate_tip
from src.investigation.universal_investigator import investigate_message
from src.classification.jev_classifier import classify_message_with_feature_flag as classify_message
from src.intake.live_store import load_live_investigations, get_live_investigation
from src.market.exchange_sync import sync_date
from src.market.exchange_sync import latest_weekday
from src.engine.risk_engine import assess
from src.tipcheck.parser import check_tip
from src.campaign.models import CampaignStatus, CampaignTier
from src.campaign.store import campaign_store
from src.campaign.detector import campaign_detector

class CampaignActionRequest(BaseModel):
    note: str = ""

BASE_DIR = Path(__file__).resolve().parents[1]
PORTFOLIO_FILE = BASE_DIR / "data" / "portfolio.json"
UNIVERSE_FILE = BASE_DIR / "config" / "universe.csv"
RAW_DATA_ROOT = BASE_DIR / "data" / "raw"

from contextlib import asynccontextmanager

_bg_monitor_task: asyncio.Task | None = None


async def _background_risk_monitor_loop() -> None:
    logger.info("Dakota background live risk monitor loop initialized.")
    while True:
        try:
            await asyncio.sleep(20)
            if _ACTIVE_MONITORED_TICKERS:
                from src.ingest.market_data import is_indian_market_open
                is_open, _, _ = is_indian_market_open()
                for sym in list(_ACTIVE_MONITORED_TICKERS)[:15]:
                    try:
                        from src.market.universe_manager import get_or_assess_stock
                        ttl = 60 if is_open else 900
                        data = await asyncio.to_thread(get_or_assess_stock, sym, False, ttl)
                        from src.alerts.engine import alert_engine
                        await alert_engine.evaluate_ticker(sym, data)
                    except Exception as err:
                        logger.debug("Background assessment tick error for %s: %s", sym, err)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug("Background monitor loop tick exception: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _bg_monitor_task
    try:
        from src.market.universe_manager import _ensure_schema
        _ensure_schema()
    except Exception as exc:
        logger.warning("Could not pre-init database schema: %s", exc)

    try:
        from src.alerts.store import alert_store
        alert_store.init_db()
    except Exception as exc:
        logger.warning("Could not pre-init alert database: %s", exc)

    try:
        from src.campaign.store import campaign_store
        campaign_store.init_db()
        from src.campaign.detector import campaign_detector
        campaign_detector.rebuild_correlations(lookback_limit=150)
    except Exception as exc:
        logger.warning("Could not pre-init campaign database: %s", exc)

    _bg_monitor_task = asyncio.create_task(_background_risk_monitor_loop())
    try:
        from src.market.auto_sync import market_sync_worker
        await market_sync_worker.start()
    except Exception as exc:
        logger.warning("Could not start market sync worker: %s", exc)
    try:
        from src.market.watchlist_monitor import watchlist_monitor_scheduler
        await watchlist_monitor_scheduler.start()
    except Exception as exc:
        logger.warning("Could not start watchlist monitor scheduler: %s", exc)
    try:
        yield
    finally:
        try:
            from src.market.watchlist_monitor import watchlist_monitor_scheduler
            await watchlist_monitor_scheduler.stop()
        except Exception as exc:
            logger.debug("Error stopping watchlist monitor scheduler: %s", exc)
        try:
            from src.market.auto_sync import market_sync_worker
            await market_sync_worker.stop()
        except Exception as exc:
            logger.debug("Error stopping market sync worker: %s", exc)
        if _bg_monitor_task and not _bg_monitor_task.done():
            _bg_monitor_task.cancel()
            try:
                await _bg_monitor_task
            except asyncio.CancelledError:
                pass


def _clean_ticker(raw: str) -> str:
    try:
        return validate_ticker(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _clean_exchange(raw: str) -> str:
    try:
        return validate_exchange(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _clean_id(raw: str, label: str = "id") -> str:
    try:
        return validate_identifier(raw, label=label)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


app = FastAPI(title="Dakota API", version="0.4.0", lifespan=lifespan)

# ASGI middleware stack (applied innermost -> outermost):
# CORS wraps outside so error responses (401/413/429/504) preserve trusted origin headers.
app.add_middleware(RequestTimeoutMiddleware)
app.add_middleware(SlidingWindowRateLimitMiddleware)
app.add_middleware(RequestSizeLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_trusted_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Dakota-Token", "X-Dakota-Admin-Token"],
)


@app.exception_handler(Exception)
async def _global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    msg = safe_error_detail(
        exc,
        "Internal server error",
        context=f"{request.method} {request.url.path}",
    )
    return JSONResponse(status_code=500, content={"detail": msg})


class TipRequest(BaseModel):
    tip: str = Field(min_length=1, max_length=12000)
    source: str = Field(default="manual", max_length=64)


class HoldingRequest(BaseModel):
    exchange: str = Field(default="NSE", min_length=2, max_length=10)
    ticker: str = Field(min_length=1, max_length=30)
    bse_code: str | None = None
    quantity: float = Field(gt=0)
    average_buy_price: float | None = None
    avg_buy_price: float | None = None
    averagePrice: float | None = None


class WatchlistRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=30)
    notes: str = Field(default="", max_length=500)
    target_price: float | None = Field(default=None, gt=0)
    alert_above: float | None = Field(default=None, gt=0)
    alert_below: float | None = Field(default=None, gt=0)
    cooldown_seconds: int = Field(default=300, ge=0, le=604800)


class NotificationPreferencesRequest(BaseModel):
    monitoring_enabled: bool | None = None
    monitor_interval_seconds: int | None = Field(default=None, ge=30, le=3600)
    in_app_enabled: bool | None = None
    telegram_enabled: bool | None = None
    min_severity: str | None = Field(default=None, pattern="^(info|warning|critical)$")
    notify_price_targets: bool | None = None
    notify_price_moves: bool | None = None
    notify_volume_spikes: bool | None = None
    notify_risk_changes: bool | None = None
    notify_news_events: bool | None = None
    price_move_threshold_pct: float | None = Field(default=None, ge=0.5, le=50.0)
    volume_spike_multiplier: float | None = Field(default=None, ge=1.2, le=20.0)
    cooldown_seconds: int | None = Field(default=None, ge=0, le=604800)


class TelegramWebhookRequest(BaseModel):
    update_id: int | None = None
    message: dict[str, Any] | None = None
    edited_message: dict[str, Any] | None = None
    channel_post: dict[str, Any] | None = None
    edited_channel_post: dict[str, Any] | None = None
    business_message: dict[str, Any] | None = None


def _load_universe_rows() -> list[dict[str, Any]]:
    if not UNIVERSE_FILE.exists():
        return []
    import pandas as pd

    df = pd.read_csv(UNIVERSE_FILE)
    return df.fillna("").to_dict(orient="records")


def _load_portfolio() -> list[dict[str, Any]]:
    if not PORTFOLIO_FILE.exists():
        return []
    try:
        data = json.loads(PORTFOLIO_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        elif isinstance(data, dict):
            return data.get("holdings", [])
        return []
    except (OSError, json.JSONDecodeError):
        return []


def _save_portfolio(items: list[dict[str, Any]]) -> None:
    PORTFOLIO_FILE.parent.mkdir(parents=True, exist_ok=True)
    PORTFOLIO_FILE.write_text(json.dumps(items, indent=2), encoding="utf-8")


def _holding_value(item: dict[str, Any]) -> float:
    qty = float(item.get("quantity", 0) or 0)
    p = item.get("average_buy_price")
    if p is None:
        p = item.get("avg_buy_price", item.get("averagePrice", 0))
    return round(qty * float(p or 0), 2)


def _telegram_secret_valid(header: str | None) -> bool:
    return verify_webhook_secret(header)


def _telegram_reply(result: dict[str, Any]) -> str:
    investigations = result.get("investigations") or []
    if not investigations:
        return str(result.get("message") or "Dakota could not identify a stock ticker in the tip.")

    parts: list[str] = ["DAKOTA INVESTIGATION"]
    for item in investigations[:3]:
        ticker = item.get("ticker", "?")
        risk = item.get("risk") or {}
        score = risk.get("score", "—")
        band = risk.get("band", "Unknown")
        parts.append(f"{ticker}: {score}/100 — {band}")

        reasons = risk.get("reasons") or []
        for reason in reasons[:3]:
            parts.append(f"• {reason}")

    parts.append("Risk indicators only. Not a fraud determination or buy/sell advice.")
    return "\n".join(parts)


@app.get("/")
def root() -> dict[str, str]:
    return {"name": "Dakota API", "status": "ok", "version": "0.4.0"}


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "dakota-api",
        "version": "0.4.0",
    }


@app.get("/api/research/event-dataset/status", dependencies=[Depends(require_api_auth)])
def research_event_dataset_status() -> dict[str, Any]:
    from src.research.event_dataset import dataset_status
    status = dataset_status(BASE_DIR / "data" / "research" / "event_manifest.jsonl")
    status["manifest_path"] = "data/research/event_manifest.jsonl"
    return status


@app.get("/api/connectors/status", dependencies=[Depends(require_api_auth)])
def connector_status() -> dict[str, Any]:
    from src.market.auto_sync import market_sync_worker
    from src.alerts.engine import alert_engine
    from src.market.provenance import make_provenance, utc_now_iso
    ms_status = market_sync_worker.get_status()
    return {
        "status": "ok",
        "connectors": public_status(),
        "market_sync": ms_status,
        "alerts": alert_engine.get_status(),
        "provenance": make_provenance(
            status="available",
            source="dakota_connectors_registry",
            timestamp=ms_status.get("last_sync_timestamp"),
            fetched_at=utc_now_iso(),
            is_synthetic=False,
            data_quality="validated",
        ),
        "notes": {
            "nse_bse": "Automatic bounded polling worker active for live/intraday quotes and indices; daily Bhavcopy via /api/market/sync.",
            "telegram": "Preserved behind TELEGRAM_ENABLED master flag (disabled by default).",
            "whatsapp": "WhatsApp Cloud API webhook only.",
            "reddit": "Official OAuth when credentials exist; RSS fallback otherwise.",
        },
    }


@app.get("/api/market/sync/status", dependencies=[Depends(require_api_auth)])
def market_sync_status() -> dict[str, Any]:
    from src.market.auto_sync import market_sync_worker
    return market_sync_worker.get_status()


@app.post("/api/market/sync/trigger", dependencies=[Depends(require_admin_auth)])
async def market_sync_trigger(background: bool = True) -> dict[str, Any]:
    from src.market.auto_sync import market_sync_worker
    if background:
        asyncio.create_task(market_sync_worker.sync_once(force=True))
        return {
            "status": "accepted",
            "message": "Market synchronization triggered in background",
            "worker_status": market_sync_worker.get_status(),
        }
    res = await market_sync_worker.sync_once(force=True)
    return {
        "status": "completed",
        "result": res,
        "worker_status": market_sync_worker.get_status(),
    }


@app.get("/api/market/indices", dependencies=[Depends(require_api_auth)])
def market_indices() -> dict[str, Any]:
    from src.market.auto_sync import market_sync_worker
    from src.market.provenance import make_provenance, utc_now_iso
    indices = market_sync_worker.get_indices()
    status = market_sync_worker.get_status()
    last_sync = status.get("last_sync_timestamp")
    has_any = any(isinstance(v, dict) and v.get("last_price") is not None for v in (indices or {}).values())
    return {
        "status": "ok",
        "indices": indices,
        "market_open": status.get("is_market_open", False),
        "session_status": status.get("session_status", ""),
        "market_time_ist": status.get("market_time_ist", ""),
        "last_sync_timestamp": last_sync,
        "provenance": make_provenance(
            status="available" if has_any else "unavailable",
            source="yfinance:indices",
            timestamp=last_sync,
            fetched_at=utc_now_iso(),
            is_synthetic=False,
            data_quality="validated" if has_any else "unavailable",
        ),
    }


# ==============================================================================
# ALERTS & INTELLIGENT MONITORING ENDPOINTS
# ==============================================================================

@app.get("/api/alerts", dependencies=[Depends(require_api_auth)])
def get_alerts(
    status: str = "all",
    severity: str = "all",
    ticker: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    clean_ticker = _clean_ticker(ticker) if ticker else None
    from src.alerts.store import alert_store
    records = alert_store.get_alerts(
        status=status,
        severity=severity,
        ticker=clean_ticker,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "ok",
        "alerts": [r.model_dump() for r in records],
        "count": len(records),
    }


@app.get("/api/alerts/summary", dependencies=[Depends(require_api_auth)])
def get_alerts_summary() -> dict[str, Any]:
    from src.alerts.store import alert_store
    return {
        "status": "ok",
        "summary": alert_store.get_summary().model_dump(),
    }


@app.post("/api/alerts/{alert_id}/acknowledge", dependencies=[Depends(require_api_auth)])
def acknowledge_alert(alert_id: str) -> dict[str, Any]:
    clean_id = _clean_id(alert_id, "alert_id")
    from src.alerts.store import alert_store
    from src.alerts.models import AlertStatus
    ok = alert_store.update_alert_status(clean_id, AlertStatus.ACKNOWLEDGED)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Alert {clean_id} not found")
    return {"status": "ok", "alert_id": clean_id, "alert_status": "acknowledged"}


@app.post("/api/alerts/{alert_id}/dismiss", dependencies=[Depends(require_api_auth)])
def dismiss_alert(alert_id: str) -> dict[str, Any]:
    clean_id = _clean_id(alert_id, "alert_id")
    from src.alerts.store import alert_store
    from src.alerts.models import AlertStatus
    ok = alert_store.update_alert_status(clean_id, AlertStatus.DISMISSED)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Alert {clean_id} not found")
    return {"status": "ok", "alert_id": clean_id, "alert_status": "dismissed"}


@app.get("/api/alerts/rules", dependencies=[Depends(require_api_auth)])
def get_alert_rules(enabled_only: bool = False) -> dict[str, Any]:
    from src.alerts.store import alert_store
    rules = alert_store.get_rules(enabled_only=enabled_only)
    return {
        "status": "ok",
        "rules": [r.model_dump() for r in rules],
        "count": len(rules),
    }


@app.post("/api/alerts/rules", dependencies=[Depends(require_admin_auth)])
def save_alert_rule(payload: dict[str, Any]) -> dict[str, Any]:
    import uuid
    from src.alerts.store import alert_store
    from src.alerts.models import AlertRule, AlertRuleType, AlertSeverity
    raw_rule_id = payload.get("rule_id")
    rule_id = _clean_id(str(raw_rule_id), "rule_id") if raw_rule_id else f"rule_{uuid.uuid4().hex[:8]}"
    name = str(payload.get("name") or "Custom Alert Rule")
    raw_ticker = str(payload.get("ticker") or "*").upper().strip()
    ticker = "*" if raw_ticker == "*" else _clean_ticker(raw_ticker)
    scope = payload.get("scope", "portfolio")
    rule_type_val = payload.get("rule_type", "risk_threshold")
    condition = payload.get("condition", ">=")
    threshold = float(payload["threshold"]) if payload.get("threshold") is not None else None
    threshold_str = payload.get("threshold_str")
    severity = payload.get("severity", "warning")
    cooldown = int(payload.get("cooldown_seconds", 300))
    enabled = bool(payload.get("enabled", True))
    notify_terminal = bool(payload.get("notify_terminal", True))
    notify_telegram = bool(payload.get("notify_telegram", False))
    auto_investigate = bool(payload.get("auto_investigate", False))

    rule = AlertRule(
        rule_id=rule_id,
        name=name,
        ticker=ticker,
        scope=scope,
        rule_type=AlertRuleType(rule_type_val),
        condition=condition,
        threshold=threshold,
        threshold_str=threshold_str,
        severity=AlertSeverity(severity),
        enabled=enabled,
        cooldown_seconds=cooldown,
        notify_terminal=notify_terminal,
        notify_telegram=notify_telegram,
        auto_investigate=auto_investigate,
    )
    alert_store.save_rule(rule)
    return {"status": "ok", "rule": rule.model_dump()}


@app.delete("/api/alerts/rules/{rule_id}", dependencies=[Depends(require_admin_auth)])
def delete_alert_rule(rule_id: str) -> dict[str, Any]:
    clean_id = _clean_id(rule_id, "rule_id")
    from src.alerts.store import alert_store
    ok = alert_store.delete_rule(clean_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Rule {clean_id} not found")
    return {"status": "ok", "deleted": True, "rule_id": clean_id}


@app.post("/api/alerts/rules/{rule_id}/toggle", dependencies=[Depends(require_admin_auth)])
def toggle_alert_rule(rule_id: str) -> dict[str, Any]:
    clean_id = _clean_id(rule_id, "rule_id")
    from src.alerts.store import alert_store
    rule = alert_store.get_rule(clean_id)
    if not rule:
        raise HTTPException(status_code=404, detail=f"Rule {clean_id} not found")
    rule.enabled = not rule.enabled
    alert_store.save_rule(rule)
    return {"status": "ok", "rule_id": clean_id, "enabled": rule.enabled}


@app.post("/api/alerts/evaluate", dependencies=[Depends(require_api_auth)])
async def evaluate_alerts(ticker: str | None = None) -> dict[str, Any]:
    from src.alerts.engine import alert_engine
    if ticker:
        clean_ticker = _clean_ticker(ticker)
        alts = await alert_engine.evaluate_ticker(clean_ticker)
        return {
            "status": "completed",
            "ticker": clean_ticker,
            "alerts_generated": len(alts),
            "alerts": [a.model_dump() for a in alts],
        }
    res = await alert_engine.evaluate_all(force=True)
    return res


@app.get("/api/alerts/status", dependencies=[Depends(require_api_auth)])
def alerts_status() -> dict[str, Any]:
    from src.alerts.engine import alert_engine
    return alert_engine.get_status()


@app.post("/api/market/sync", dependencies=[Depends(require_admin_auth)])
def market_sync(trade_date: str | None = None) -> dict[str, Any]:
    try:
        selected = date.fromisoformat(trade_date) if trade_date else latest_weekday()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="trade_date must be YYYY-MM-DD") from exc

    try:
        return sync_date(selected)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Market sync failed", context="market_sync"),
        ) from exc


@app.post("/api/stock/risk", dependencies=[Depends(require_api_auth)])
def stock_risk(payload: dict[str, Any]) -> dict[str, Any]:
    ticker = _clean_ticker(str(payload.get("ticker", "")))
    try:
        return assess(ticker)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Stock risk evaluation failed", context="stock_risk"),
        ) from exc


@app.post("/api/tip/check", dependencies=[Depends(require_api_auth)])
def tip_check(request: TipRequest) -> dict[str, Any]:
    import dataclasses as _dc
    try:
        result = check_tip(request.tip)
        result["source"] = request.source
        # Convert ParsedTip dataclass -> dict for JSON serialization
        if "parsed" in result and _dc.is_dataclass(result["parsed"]) and not isinstance(result["parsed"], type):
            result["parsed"] = _dc.asdict(result["parsed"])
        # Convert tip_reports DataFrame -> list of records
        if "tip_reports" in result and hasattr(result["tip_reports"], "to_dict"):
            result["tip_reports"] = result["tip_reports"].to_dict(orient="records")
        # Convert any stock_verdict ParsedTip objects
        if "stock_verdicts" in result:
            for v in result["stock_verdicts"]:
                if isinstance(v, dict) and "parsed" in v and _dc.is_dataclass(v.get("parsed")):
                    v["parsed"] = _dc.asdict(v["parsed"])
        # --- SCAM MARKER SCORE BOOST ---
        # Enforce minimum score based on scam markers detected in tip
        if "parsed" in result and isinstance(result["parsed"], dict):
            _markers = result["parsed"].get("n_scam_markers", 0) or 0
            for _v in result.get("stock_verdicts", []):
                _cur = float(_v.get("score", 0) or 0)
                if _markers >= 4:
                    _v["score"] = max(_cur, 75.0)
                    _v["band"] = "High"
                    _v["verdict"] = "HIGH RISK: Strong scam indicators in tip"
                    _reasons = _v.get("reasons", [])
                    _boost_msg = f"Blatant scam language detected ({int(_markers)} markers: guaranteed returns, VIP funnel, urgency)"
                    if _boost_msg not in _reasons:
                        _v["reasons"] = [_boost_msg] + _reasons
                elif _markers >= 2:
                    _v["score"] = max(_cur, 45.0)
                    _v["band"] = "Elevated"
                    _v["verdict"] = "ELEVATED RISK: Suspicious tip language detected"
                    _reasons = _v.get("reasons", [])
                    _boost_msg = f"Suspicious tip patterns ({int(_markers)} markers)"
                    if _boost_msg not in _reasons:
                        _v["reasons"] = [_boost_msg] + _reasons
        # Attach market snapshot to each verdict
        try:
            from src.market.indicators import latest_indicator_snapshot
            from src.market.history import load_history
            if "stock_verdicts" in result:
                for v in result["stock_verdicts"]:
                    ticker = v.get("ticker", "")
                    try:
                        hist = load_history(ticker)
                        if hist is not None and not hist.empty:
                            snap = latest_indicator_snapshot(hist)
                            if snap:
                                v["market"] = {
                                    "rsi": round(snap.get("rsi", 0), 1) if snap.get("rsi") else None,
                                    "vol_ratio": round(snap.get("vol_ratio", 1), 2) if snap.get("vol_ratio") else None,
                                    "trend": snap.get("trend", "unknown"),
                                    "above_200dma": snap.get("above_200dma", None),
                                    "chart": hist.tail(30)[["date", "close"]].rename(columns={"date": "date", "close": "close"}).to_dict(orient="records") if "date" in hist.columns and "close" in hist.columns else [],
                                }
                    except Exception:
                        pass
        except ImportError:
            pass
        return result
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Tip verification failed", context="tip_check"),
        ) from exc


@app.post("/api/investigate", dependencies=[Depends(require_api_auth)])
def investigate(request: TipRequest) -> dict[str, Any]:
    from src.market.provenance import make_provenance, utc_now_iso
    try:
        classification = classify_message(request.tip)
        res = investigate_message(
            request.tip,
            classification,
            data_root=str(RAW_DATA_ROOT),
            source_label=request.source,
        )
        if isinstance(res, dict) and "provenance" not in res:
            res["provenance"] = make_provenance(
                status="available",
                source=request.source or "investigate_pipeline",
                fetched_at=utc_now_iso(),
                is_synthetic=False,
                data_quality="validated",
            )
        return res
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Investigation failed", context="investigate"),
        ) from exc


@app.get("/api/investigations/live", dependencies=[Depends(require_api_auth)])
def live_investigations(limit: int = 50) -> dict[str, Any]:
    items = load_live_investigations(limit=limit)
    return {
        "status": "ok",
        "count": len(items),
        "items": items,
        "disclaimer": "Dakota reports risk indicators from available evidence. It does not determine fraud and does not provide buy/sell advice.",
    }


@app.get("/api/investigations/live/{investigation_id}", dependencies=[Depends(require_api_auth)])
def live_investigation_detail(investigation_id: str) -> dict[str, Any]:
    clean_id = _clean_id(investigation_id, "investigation_id")
    item = get_live_investigation(clean_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    return item


@app.get("/api/campaigns", dependencies=[Depends(require_api_auth)])
def campaigns_overview(
    status: str | None = None,
    tier: str | None = None,
    ticker: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Forensic Cross-Scrip Syndicate Campaigns Overview.
    
    Returns structured persistent multi-scrip campaigns with relationship explanations,
    confidence tiers, linked alerts, and operational summary metrics.
    Also returns legacy channel pattern groups for seamless client compatibility.
    """
    from collections import defaultdict
    clean_ticker = _clean_ticker(ticker) if ticker else None
    items = load_live_investigations(limit=150)

    # 1. Retrieve persistent multi-scrip campaigns
    campaigns = campaign_store.list_campaigns(status=status, tier=tier, ticker=clean_ticker, limit=limit)
    summary = campaign_store.get_summary()

    # 2. Backwards-compatible channel grouping
    channel_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        src = (
            item.get("channel_username")
            or item.get("investigation", {}).get("source")
            or item.get("channel")
            or "unknown_source"
        )
        channel_groups[src].append(item)

    channels_data: list[dict[str, Any]] = []
    total_tips_count = 0

    for ch_key, tips in channel_groups.items():
        if not tips:
            continue
        total_tips_count += len(tips)

        entities_set = set()
        for t in tips:
            tk = t.get("ticker")
            if tk:
                entities_set.add(tk.upper())
            tickers = t.get("tickers") or []
            for t_item in tickers:
                if t_item:
                    entities_set.add(t_item.upper())
            entity = t.get("impact", {}).get("entity")
            if entity:
                entities_set.add(entity.upper())

        entities_touched = sorted(list(entities_set))

        ts_list = [
            t.get("telegram_timestamp") or t.get("captured_at") or t.get("stored_at")
            for t in tips
            if t.get("telegram_timestamp") or t.get("captured_at") or t.get("stored_at")
        ]
        first_seen = min(ts_list) if ts_list else None
        last_seen = max(ts_list) if ts_list else None

        fps = [t.get("fingerprint") for t in tips if t.get("fingerprint")]
        distinct_fps_count = len(set(fps)) if fps else len(tips)
        copy_paste_count = len(fps) - distinct_fps_count if fps else 0
        copy_paste_pct = round((copy_paste_count / len(tips)) * 100, 1) if tips else 0.0

        total_scam_markers = sum(int(t.get("n_scam_markers", 0) or 0) for t in tips)
        urgency_count = sum(1 for t in tips if t.get("urgency"))

        sample = tips[0]
        channel_title = sample.get("channel") or ch_key
        channel_username = sample.get("channel_username") or (ch_key if ch_key.startswith("@") else None)

        formatted_tips = []
        for t in tips:
            formatted_tips.append({
                "investigation_id": t.get("investigation_id"),
                "ticker": t.get("ticker") or (t.get("tickers")[0] if t.get("tickers") else None) or t.get("impact", {}).get("entity"),
                "timestamp": t.get("telegram_timestamp") or t.get("captured_at") or t.get("stored_at"),
                "fingerprint": t.get("fingerprint"),
                "message_type": t.get("classification", {}).get("message_type") or t.get("classification", {}).get("type"),
                "urgency": bool(t.get("urgency")),
                "n_scam_markers": int(t.get("n_scam_markers", 0) or 0),
                "risk": t.get("risk"),
            })

        channels_data.append({
            "channel_id": ch_key,
            "channel_name": ch_key,
            "channel_title": channel_title,
            "channel_username": channel_username,
            "platform": "telegram" if "telegram" in ch_key.lower() or str(ch_key).startswith("@") else "intake",
            "total_tips": len(tips),
            "entities_touched": entities_touched,
            "entities_count": len(entities_touched),
            "first_seen": first_seen,
            "last_seen": last_seen,
            "distinct_text_count": distinct_fps_count,
            "copy_paste_count": copy_paste_count,
            "copy_paste_percentage": copy_paste_pct,
            "distinct_ratio_str": f"{distinct_fps_count} distinct / {len(tips)} tips",
            "scam_markers_total": total_scam_markers,
            "urgency_tips_count": urgency_count,
            "tips": formatted_tips,
        })

    channels_data.sort(key=lambda x: x["total_tips"], reverse=True)
    most_active = channels_data[0]["channel_name"] if channels_data else None

    return {
        "status": "ok",
        "summary": summary.model_dump(),
        "campaigns": [c.to_dict() for c in campaigns],
        "total_campaigns": len(campaigns),
        "total_campaign_channels": len(channels_data),
        "total_tips_analyzed": total_tips_count,
        "most_active_channel": most_active,
        "channels": channels_data,
        "disclaimer": "Dakota correlates available forensic evidence across securities. It does not establish intent or determine legal guilt.",
    }


@app.get("/api/campaigns/summary", dependencies=[Depends(require_api_auth)])
def campaigns_summary_stats() -> dict[str, Any]:
    """Operational summary metrics for Dakota campaigns workspace."""
    summary = campaign_store.get_summary()
    return {"status": "ok", "summary": summary.model_dump()}


@app.get("/api/campaigns/{campaign_id}", dependencies=[Depends(require_api_auth)])
def campaign_detail(campaign_id: str) -> dict[str, Any]:
    """Retrieve complete campaign forensic dossier including chronological event timeline."""
    clean_id = _clean_id(campaign_id, "campaign_id")
    campaign = campaign_store.get_campaign(clean_id, include_events=True)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    
    # Enrich with linked alerts details
    alert_details = []
    from src.alerts.store import alert_store
    for aid in campaign.alert_ids:
        alt = alert_store.get_alert(aid)
        if alt:
            alert_details.append(alt.model_dump())

    res = campaign.to_dict()
    res["events"] = [e.model_dump() for e in campaign.events]
    res["alert_details"] = alert_details
    return res


@app.get("/api/campaigns/{campaign_id}/graph", dependencies=[Depends(require_api_auth)])
def campaign_graph_endpoint(campaign_id: str) -> dict[str, Any]:
    """Retrieve typed, evidence-backed syndicate relationship graph for a campaign."""
    clean_id = _clean_id(campaign_id, "campaign_id")
    campaign = campaign_store.get_campaign(clean_id, include_events=True)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    from src.campaign.graph import build_campaign_graph
    graph = build_campaign_graph(campaign)
    return graph.model_dump()


@app.get("/api/campaigns/{campaign_id}/export.json", dependencies=[Depends(require_api_auth)])
def campaign_export_json_file(campaign_id: str) -> Response:
    """Download verified forensic campaign dossier in canonical JSON format."""
    clean_id = _clean_id(campaign_id, "campaign_id")
    try:
        from src.campaign.dossier import generate_campaign_dossier
        dossier = generate_campaign_dossier(clean_id)
        content = json.dumps(dossier, indent=2, ensure_ascii=False)
        return Response(
            content=content,
            media_type="application/json",
            headers={
                "Content-Disposition": safe_content_disposition("dakota_campaign", clean_id, "json"),
                "Cache-Control": "no-cache",
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Failed generating JSON export", context="campaign_export_json"),
        )


@app.get("/api/campaigns/{campaign_id}/export.pdf", dependencies=[Depends(require_api_auth)])
def campaign_export_pdf_file(campaign_id: str) -> Response:
    """Download verified forensic campaign dossier in publication-quality PDF format."""
    clean_id = _clean_id(campaign_id, "campaign_id")
    try:
        from src.campaign.dossier import generate_campaign_dossier
        from src.campaign.pdf_exporter import render_campaign_pdf
        dossier = generate_campaign_dossier(clean_id)
        pdf_bytes = render_campaign_pdf(dossier)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": safe_content_disposition("dakota_campaign", clean_id, "pdf"),
                "Cache-Control": "no-cache",
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Failed generating PDF export", context="campaign_export_pdf"),
        )


@app.get("/api/campaigns/{campaign_id}/export", dependencies=[Depends(require_api_auth)])
def campaign_export_dispatcher(campaign_id: str, format: str = "json") -> Response:
    """Export dispatcher supporting ?format=pdf or ?format=json."""
    clean_id = _clean_id(campaign_id, "campaign_id")
    if format.lower() == "pdf":
        return campaign_export_pdf_file(clean_id)
    return campaign_export_json_file(clean_id)


@app.post("/api/campaigns/{campaign_id}/acknowledge", dependencies=[Depends(require_api_auth)])
def campaign_acknowledge(campaign_id: str, payload: CampaignActionRequest | None = None) -> dict[str, Any]:
    clean_id = _clean_id(campaign_id, "campaign_id")
    note = payload.note if payload else ""
    ok = campaign_store.update_status(clean_id, CampaignStatus.ACTIVE, note=note)
    if not ok:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return {"status": "ok", "campaign_id": clean_id, "state": "acknowledged"}


@app.post("/api/campaigns/{campaign_id}/dismiss", dependencies=[Depends(require_api_auth)])
def campaign_dismiss(campaign_id: str, payload: CampaignActionRequest | None = None) -> dict[str, Any]:
    clean_id = _clean_id(campaign_id, "campaign_id")
    note = payload.note if payload else ""
    ok = campaign_store.update_status(clean_id, CampaignStatus.DISMISSED, note=note)
    if not ok:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return {"status": "ok", "campaign_id": clean_id, "state": "dismissed"}


@app.post("/api/campaigns/{campaign_id}/monitor", dependencies=[Depends(require_api_auth)])
def campaign_monitor(campaign_id: str, payload: CampaignActionRequest | None = None) -> dict[str, Any]:
    clean_id = _clean_id(campaign_id, "campaign_id")
    note = payload.note if payload else ""
    ok = campaign_store.update_status(clean_id, CampaignStatus.MONITORING, note=note)
    if not ok:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return {"status": "ok", "campaign_id": clean_id, "state": "monitoring"}


@app.post("/api/campaigns/{campaign_id}/resolve", dependencies=[Depends(require_api_auth)])
def campaign_resolve(campaign_id: str, payload: CampaignActionRequest | None = None) -> dict[str, Any]:
    clean_id = _clean_id(campaign_id, "campaign_id")
    note = payload.note if payload else ""
    ok = campaign_store.update_status(clean_id, CampaignStatus.RESOLVED, note=note)
    if not ok:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return {"status": "ok", "campaign_id": clean_id, "state": "resolved"}


@app.post("/api/campaigns/{campaign_id}/notes", dependencies=[Depends(require_api_auth)])
def campaign_add_notes(campaign_id: str, payload: CampaignActionRequest) -> dict[str, Any]:
    clean_id = _clean_id(campaign_id, "campaign_id")
    ok = campaign_store.add_note(clean_id, payload.note)
    if not ok:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return {"status": "ok", "campaign_id": clean_id}


@app.post("/api/campaigns/rebuild", dependencies=[Depends(require_admin_auth)])
def campaign_rebuild_scan() -> dict[str, Any]:
    """Trigger full forensic scan and correlation rebuild across all stored tips and alerts."""
    count = campaign_detector.rebuild_correlations(lookback_limit=200)
    summary = campaign_store.get_summary()
    return {
        "status": "ok",
        "events_correlated": count,
        "summary": summary.model_dump(),
    }


@app.post("/api/connectors/telegram/set-webhook", dependencies=[Depends(require_admin_auth)])
def telegram_set_webhook(webhook_url: str) -> dict[str, Any]:
    if not is_telegram_enabled():
        raise HTTPException(
            status_code=503,
            detail="Telegram integration is disabled (TELEGRAM_ENABLED=false)",
        )
    try:
        validate_outbound_webhook_url(webhook_url)
        return set_webhook(webhook_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Failed to register Telegram webhook", context="tg_set_webhook"),
        ) from exc


@app.post("/api/connectors/telegram/webhook")
async def telegram_webhook(
    payload: TelegramWebhookRequest,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    if not is_telegram_enabled():
        raise HTTPException(
            status_code=503,
            detail="Telegram integration is disabled (TELEGRAM_ENABLED=false)",
        )
    if not _telegram_secret_valid(x_telegram_bot_api_secret_token):
        raise HTTPException(status_code=401, detail="invalid Telegram webhook secret")

    if not replay_cache.check_and_record("telegram", payload.update_id):
        return {"status": "duplicate_ignored", "update_id": payload.update_id}

    update = payload.model_dump(exclude_none=True)
    incoming = extract_tip_update(update)
    if not incoming:
        return {"status": "ignored", "reason": "no text message"}

    result = investigate_tip(
        incoming["tip"],
        data_root=RAW_DATA_ROOT,
        source_label="telegram_bot",
    )

    chat_id = incoming.get("chat_id")
    reply = _telegram_reply(result)
    if chat_id is not None:
        try:
            send_message(chat_id, reply)
        except Exception as exc:
            safe_err = safe_error_detail(exc, "Reply delivery failed", context="telegram_reply")
            return {"status": "investigated_reply_failed", "error": safe_err, "investigation": result}

    return {"status": "investigated", "investigation": result}


@app.get("/api/connectors/whatsapp/webhook", response_class=PlainTextResponse)
def whatsapp_verify(
    request: Request,
    hub_mode: str | None = None,
    hub_verify_token: str | None = None,
    hub_challenge: str | None = None,
) -> PlainTextResponse:
    qp = request.query_params
    mode = qp.get("hub.mode") or hub_mode or ""
    verify_tok = qp.get("hub.verify_token") or hub_verify_token or ""
    chal = qp.get("hub.challenge") or hub_challenge or ""
    challenge = verify_webhook(mode, verify_tok, chal)
    if challenge is None:
        raise HTTPException(status_code=403, detail="WhatsApp verification failed")
    return PlainTextResponse(challenge)


@app.post("/api/connectors/whatsapp/webhook")
async def whatsapp_webhook(request: Request) -> dict[str, Any]:
    raw_body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")
    if not verify_signature(raw_body, signature):
        raise HTTPException(status_code=401, detail="invalid WhatsApp signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON") from exc

    body_digest = hashlib.sha256(raw_body).hexdigest()
    if not replay_cache.check_and_record("whatsapp", body_digest):
        return {"status": "duplicate_ignored"}

    messages = extract_messages(payload)
    responses: list[dict[str, Any]] = []
    for item in messages:
        result = investigate_tip(
            item["tip"],
            data_root=RAW_DATA_ROOT,
            source_label="whatsapp_cloud",
        )
        sender = item.get("sender")
        send_result: dict[str, Any] = {"status": "not_sent"}
        if sender:
            try:
                send_result = send_text(sender, _telegram_reply(result))
            except Exception as exc:
                send_result = {
                    "status": "send_error",
                    "error": safe_error_detail(exc, "Reply delivery failed", context="whatsapp_reply"),
                }
        responses.append({"sender": sender, "investigation": result, "reply": send_result})

    return {"status": "received", "messages": len(messages), "responses": responses}


@app.get("/api/market/{exchange}/{ticker}/analysis", dependencies=[Depends(require_api_auth)])
def market_analysis(exchange: str, ticker: str) -> dict[str, Any]:
    clean_exchange = _clean_exchange(exchange)
    clean_ticker = _clean_ticker(ticker)
    from src.market.history import load_history
    from src.market.indicators import add_indicators, latest_indicator_snapshot, market_signal_reasons
    from src.investigation.tip_investigator import _series_for_chart

    history = load_history(clean_ticker, clean_exchange, data_root=RAW_DATA_ROOT)
    if history.empty:
        raise HTTPException(status_code=404, detail="No local market history found for this ticker/exchange")

    enriched = add_indicators(history)
    snapshot = latest_indicator_snapshot(enriched)
    observations = market_signal_reasons(snapshot)
    return {
        "ticker": clean_ticker,
        "exchange": clean_exchange,
        "data_points": int(len(enriched)),
        "first_date": enriched["date"].min().strftime("%Y-%m-%d"),
        "last_date": enriched["date"].max().strftime("%Y-%m-%d"),
        "snapshot": snapshot,
        "observations": observations,
        "chart": _series_for_chart(enriched),
        "disclaimer": "Market observations are indicators, not a fraud determination or trading advice.",
    }


@app.get("/api/stocks", dependencies=[Depends(require_api_auth)])
def stocks(
    search: str = "",
    segment: str = "",
    band: str = "",
    exchange: str = "",
    min_score: float | None = None,
    max_score: float | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    only_priced: bool = False,
    watchlist_only: bool = False,
    page: int = 1,
    limit: int = 50,
    sort: str = "score_desc",
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    from src.market.universe_manager import query_stocks
    try:
        return query_stocks(
            search=search,
            segment=segment,
            band=band,
            exchange=exchange,
            min_score=min_score,
            max_score=max_score,
            min_price=min_price,
            max_price=max_price,
            only_priced=only_priced,
            watchlist_only=watchlist_only,
            page=page,
            limit=limit,
            sort_by=sort,
            owner_id=owner_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/watchlist", dependencies=[Depends(require_api_auth)])
def get_watchlist(owner_id: str = Depends(require_authenticated_owner)) -> dict[str, Any]:
    """Return user's tracked watchlist enriched with latest equity assessment and market quotes."""
    from src.market.watchlist import list_watchlist
    return list_watchlist(owner_id=owner_id)


@app.get("/api/watchlist/intelligence", dependencies=[Depends(require_api_auth)])
def get_watchlist_intelligence(
    include_news: bool = True,
    max_tickers: int = 15,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Return normalized watchlist intelligence: prices, alerts, risk shifts, monitoring events, and news."""
    from src.alerts.store import alert_store
    from src.market.watchlist_intelligence import build_watchlist_intelligence_context
    from src.market.watchlist_monitor import (
        get_notification_preferences,
        list_monitoring_events,
        watchlist_monitor_scheduler,
    )
    ctx = build_watchlist_intelligence_context(
        include_news=include_news,
        max_tickers=max_tickers,
        owner_id=owner_id,
    )
    ctx["monitoring_status"] = watchlist_monitor_scheduler.get_status(owner_id=owner_id)
    ctx["preferences"] = get_notification_preferences(owner_id)
    ctx["monitoring_events"] = list_monitoring_events(owner_id=owner_id, limit=30)
    ctx["notifications"] = alert_store.get_deliveries(owner_id=owner_id, limit=30)
    return ctx


@app.get("/api/watchlist/monitor/status", dependencies=[Depends(require_api_auth)])
def watchlist_monitor_status(owner_id: str = Depends(require_authenticated_owner)) -> dict[str, Any]:
    """Return watchlist monitoring scheduler and market-session status."""
    from src.market.watchlist_monitor import watchlist_monitor_scheduler
    return watchlist_monitor_scheduler.get_status(owner_id=owner_id)


@app.post("/api/watchlist/monitor/run", dependencies=[Depends(require_api_auth)])
async def run_watchlist_monitor_now(
    include_news: bool = True,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Trigger one bounded monitoring cycle for the authenticated user's watchlist."""
    from src.market.watchlist_monitor import watchlist_monitor_scheduler
    return await watchlist_monitor_scheduler.run_once(owner_id=owner_id, include_news=include_news)


@app.get("/api/watchlist/preferences", dependencies=[Depends(require_api_auth)])
def get_watchlist_preferences(owner_id: str = Depends(require_authenticated_owner)) -> dict[str, Any]:
    """Return authenticated user's watchlist monitoring and notification preferences."""
    from src.market.watchlist_monitor import get_notification_preferences
    return {"status": "ok", "preferences": get_notification_preferences(owner_id)}


@app.put("/api/watchlist/preferences", dependencies=[Depends(require_api_auth)])
def put_watchlist_preferences(
    request: NotificationPreferencesRequest,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Update authenticated user's watchlist monitoring and notification preferences."""
    from src.market.watchlist_monitor import update_notification_preferences
    try:
        prefs = update_notification_preferences(
            owner_id=owner_id,
            **request.model_dump(exclude_none=True),
        )
        return {"status": "ok", "preferences": prefs}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/watchlist/events", dependencies=[Depends(require_api_auth)])
def get_watchlist_events(
    ticker: str | None = None,
    unreviewed_only: bool = False,
    since_last_visit: bool = False,
    limit: int = 40,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """List detected watchlist monitoring events scoped to the authenticated user."""
    from src.market.watchlist_monitor import get_notification_preferences, list_monitoring_events
    clean_tk = _clean_ticker(ticker) if ticker else None
    since_iso = None
    if since_last_visit:
        since_iso = get_notification_preferences(owner_id).get("last_visited_at")
    events = list_monitoring_events(
        owner_id=owner_id,
        ticker=clean_tk,
        unreviewed_only=unreviewed_only,
        since_iso=since_iso,
        limit=limit,
    )
    return {"status": "ok", "count": len(events), "events": events}


@app.post("/api/watchlist/events/{event_id}/review", dependencies=[Depends(require_api_auth)])
def review_watchlist_event(
    event_id: str,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Mark a watchlist monitoring event as reviewed."""
    clean_id = _clean_id(event_id, "event_id")
    from src.market.watchlist_monitor import mark_event_reviewed
    ok = mark_event_reviewed(clean_id, owner_id=owner_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Monitoring event {clean_id} not found")
    return {"status": "ok", "event_id": clean_id, "reviewed": True}


@app.post("/api/watchlist/events/review-all", dependencies=[Depends(require_api_auth)])
def review_all_watchlist_events(owner_id: str = Depends(require_authenticated_owner)) -> dict[str, Any]:
    """Mark all unreviewed watchlist events reviewed and update last_visited_at."""
    from src.market.watchlist_monitor import mark_all_events_reviewed
    count = mark_all_events_reviewed(owner_id=owner_id)
    return {"status": "ok", "reviewed_count": count}


@app.get("/api/watchlist/notifications", dependencies=[Depends(require_api_auth)])
def get_watchlist_notifications(
    ticker: str | None = None,
    limit: int = 50,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Return bounded notification delivery history for the authenticated user."""
    from src.alerts.store import alert_store
    clean_tk = _clean_ticker(ticker) if ticker else None
    deliveries = alert_store.get_deliveries(owner_id=owner_id, ticker=clean_tk, limit=limit)
    return {"status": "ok", "count": len(deliveries), "notifications": deliveries}


@app.post("/api/watchlist/evaluate", dependencies=[Depends(require_api_auth)])
def evaluate_watchlist_targets(
    ticker: str | None = None,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Evaluate price target alerts across the authenticated user's watchlist."""
    from src.alerts.engine import alert_engine
    if ticker:
        clean_ticker = _clean_ticker(ticker)
        alerts = alert_engine.evaluate_watchlist_alerts(clean_ticker, owner_id=owner_id)
    else:
        alerts = alert_engine.evaluate_all_watchlist_alerts(owner_id=owner_id)
    return {
        "status": "ok",
        "alerts_generated": len(alerts),
        "alerts": [a.model_dump() for a in alerts],
    }


@app.post("/api/watchlist", dependencies=[Depends(require_api_auth)])
def save_watchlist_item(
    request: WatchlistRequest,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Add or update an equity in the user's persistent watchlist."""
    from src.market.watchlist import add_or_update_watchlist
    try:
        item = add_or_update_watchlist(
            request.ticker,
            notes=request.notes,
            target_price=request.target_price,
            alert_above=request.alert_above,
            alert_below=request.alert_below,
            cooldown_seconds=request.cooldown_seconds,
            owner_id=owner_id,
        )
        return {"status": "ok", "item": item}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/watchlist/{ticker}", dependencies=[Depends(require_api_auth)])
def delete_watchlist_item(
    ticker: str,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Remove an equity from the user's persistent watchlist."""
    from src.market.watchlist import remove_from_watchlist
    try:
        return remove_from_watchlist(ticker, owner_id=owner_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


_ACTIVE_MONITORED_TICKERS: set[str] = set()


@app.get("/api/stocks/{ticker}", dependencies=[Depends(require_api_auth)])
def stock_detail(
    ticker: str,
    force_refresh: bool = False,
    max_age_seconds: int | None = None,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    ticker_clean = _clean_ticker(ticker)
    from src.market.universe_manager import get_or_assess_stock
    data = get_or_assess_stock(
        ticker_clean,
        force_refresh=force_refresh,
        max_age_seconds=max_age_seconds,
    )
    if data.get("status") == "not_found":
        raise HTTPException(status_code=404, detail=f"Stock {ticker_clean} not found")

    _ACTIVE_MONITORED_TICKERS.add(ticker_clean)
    try:
        from src.market.auto_sync import market_sync_worker
        market_sync_worker.register_monitored_ticker(ticker_clean)
    except Exception:
        pass
    meta = {
        "name": data.get("name", ""),
        "exchange": data.get("exchange", "NSE"),
        "segment": data.get("segment", "main"),
        "role": data.get("role", "control"),
    }
    from src.engine.risk_engine import WEIGHTS, GROUP_LABELS

    contributions = data.get("contributions", {})
    reasons = data.get("reasons", [])

    # If contributions or score not in DB dict, assess once
    if not contributions or data.get("score") is None:
        try:
            from src.engine.risk_engine import assess
            assessed = assess(ticker_clean)
            contributions = assessed.get("contributions", {})
            reasons = assessed.get("reasons", reasons)
            if data.get("score") is None:
                data["score"] = assessed.get("score")
                data["band"] = assessed.get("band", "Unavailable")
                data["verdict"] = assessed.get("verdict", "")
        except Exception:
            contributions = {}

    risk = {
        "score": data.get("score"),
        "band": data.get("band", "Unavailable"),
        "verdict": data.get("verdict", ""),
        "reasons": reasons,
        "contributions": contributions,
        "contribution_labels": GROUP_LABELS,
        "weights": WEIGHTS,
        "calculated_at": data.get("calculated_at"),
        "market_data_as_of": data.get("market_data_as_of"),
        "data_freshness": data.get("data_freshness", "cached"),
        "previous_score": data.get("previous_score"),
        "score_change": data.get("score_change", 0.0),
        "change_reason": data.get("change_reason", ""),
    }

    decision = None
    try:
        from src.market.decision_engine import evaluate_investment_stance
        decision = evaluate_investment_stance(ticker_clean, risk_data=risk)
    except Exception:
        pass

    from src.market.provenance import make_provenance, utc_now_iso
    df_fresh = data.get("data_freshness", "cached")
    mkt_ts = data.get("market_data_as_of")
    prov = make_provenance(
        status="stale" if df_fresh == "stale" else ("unavailable" if df_fresh == "unavailable" else "available"),
        source=data.get("data_source") or "yfinance",
        timestamp=mkt_ts,
        fetched_at=data.get("calculated_at") or utc_now_iso(),
        is_synthetic=False,
        data_quality="validated" if df_fresh != "unavailable" else "incomplete",
    )

    in_watchlist = False
    try:
        from src.market.watchlist import is_in_watchlist
        in_watchlist = is_in_watchlist(ticker_clean, owner_id=owner_id)
    except Exception:
        pass

    return {
        "ticker": ticker_clean,
        "meta": meta,
        "risk": risk,
        "decision": decision,
        "provenance": prov,
        "in_watchlist": in_watchlist,
        **data,
    }


@app.get("/api/stocks/{ticker}/risk", dependencies=[Depends(require_api_auth)])
def stock_risk_status(
    ticker: str,
    force_refresh: bool = False,
    max_age_seconds: int | None = None,
) -> dict[str, Any]:
    """Dedicated lightweight endpoint for frontend live risk auto-polling."""
    ticker_clean = _clean_ticker(ticker)
    from src.market.universe_manager import get_or_assess_stock
    data = get_or_assess_stock(
        ticker_clean,
        force_refresh=force_refresh,
        max_age_seconds=max_age_seconds,
    )
    if data.get("status") == "not_found":
        raise HTTPException(status_code=404, detail=f"Stock {ticker_clean} not found")

    _ACTIVE_MONITORED_TICKERS.add(ticker_clean)
    try:
        from src.market.auto_sync import market_sync_worker
        market_sync_worker.register_monitored_ticker(ticker_clean)
    except Exception:
        pass

    from src.engine.risk_engine import WEIGHTS, GROUP_LABELS

    contributions = data.get("contributions", {})
    reasons = data.get("reasons", [])

    if not contributions:
        try:
            from src.engine.risk_engine import assess
            assessed = assess(ticker_clean)
            contributions = assessed.get("contributions", {})
            reasons = assessed.get("reasons", reasons)
        except Exception:
            contributions = {}

    return {
        "ticker": ticker_clean,
        "score": data.get("score"),
        "band": data.get("band", "Unavailable"),
        "verdict": data.get("verdict", ""),
        "reasons": reasons,
        "contributions": contributions,
        "contribution_labels": GROUP_LABELS,
        "weights": WEIGHTS,
        "calculated_at": data.get("calculated_at"),
        "market_data_as_of": data.get("market_data_as_of"),
        "data_freshness": data.get("data_freshness", "cached"),
        "previous_score": data.get("previous_score"),
        "score_change": data.get("score_change", 0.0),
        "change_reason": data.get("change_reason", ""),
        "status": data.get("status", "completed"),
    }


@app.get("/api/stocks/{ticker}/risk/history", dependencies=[Depends(require_api_auth)])
def stock_risk_history_endpoint(ticker: str, limit: int = 20) -> dict[str, Any]:
    """Retrieve historical risk assessments and score change timeline."""
    ticker_clean = _clean_ticker(ticker)
    from src.market.universe_manager import get_stock_risk_history
    history = get_stock_risk_history(ticker_clean, limit=limit)
    return {
        "ticker": ticker_clean,
        "count": len(history),
        "history": history,
    }


@app.get("/api/stocks/{ticker}/decision", dependencies=[Depends(require_api_auth)])
def stock_decision(ticker: str) -> dict[str, Any]:
    ticker = _clean_ticker(ticker)
    try:
        from src.market.decision_engine import evaluate_investment_stance
        return evaluate_investment_stance(ticker)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Decision engine evaluation failed", context="stock_decision"),
        ) from exc


@app.post("/api/stocks/sync-batch", dependencies=[Depends(require_admin_auth)])
def sync_stock_batch(limit: int = 10) -> dict[str, Any]:
    from src.market.universe_manager import sync_pending_batch, query_stocks
    updated = sync_pending_batch(batch_size=limit)
    stats = query_stocks(limit=1)
    return {
        "updated": updated,
        "global_total": stats.get("global_total", 0),
        "global_assessed": stats.get("global_assessed", 0),
    }


@app.get("/api/stocks/{ticker}/chart", dependencies=[Depends(require_api_auth)])
def stock_chart(ticker: str, period: str = "3m", interval: str = "5m") -> dict[str, Any]:
    from src.market.provenance import make_provenance, utc_now_iso
    ticker = _clean_ticker(ticker)
    is_intraday = period.lower() in ("1d", "today", "live")
    fallback_reason: str | None = None

    if is_intraday:
        try:
            from src.ingest.market_data import load_intraday_ohlcv, load_ohlcv
            df, meta = load_intraday_ohlcv(ticker, interval=interval, allow_synthetic=False)
            if df is not None and not df.empty:
                df = df.sort_values("datetime").reset_index(drop=True)
                # Compute indicator overlays for intraday chart
                df["ema_20"] = df["close"].ewm(span=20, adjust=False).mean()
                df["sma_50"] = df["close"].rolling(50, min_periods=1).mean()
                df["sma_200"] = df["close"].rolling(200, min_periods=1).mean()

                # Bollinger Bands (20, 2)
                df["bb_mid"] = df["close"].rolling(20, min_periods=1).mean()
                bb_std = df["close"].rolling(20, min_periods=1).std(ddof=0)
                df["bb_upper"] = df["bb_mid"] + 2 * bb_std
                df["bb_lower"] = df["bb_mid"] - 2 * bb_std

                # Supertrend (10, 3)
                from src.market.technical_analyzer import compute_supertrend
                st_vals, st_dirs = compute_supertrend(df, length=10, mult=3.0)
                df["supertrend"] = st_vals
                df["supertrend_dir"] = st_dirs

                points = []
                for _, row in df.iterrows():
                    time_str = str(row.get("date", ""))
                    c = round(float(row["close"]), 2) if row.get("close") is not None else 0.0
                    o = round(float(row.get("open", c)), 2)
                    h = round(float(row.get("high", c)), 2)
                    l = round(float(row.get("low", c)), 2)
                    v = int(row.get("volume", 0)) if row.get("volume") is not None else 0
                    ema20_val = round(float(row["ema_20"]), 2) if pd.notna(row.get("ema_20")) else None
                    sma50_val = round(float(row["sma_50"]), 2) if pd.notna(row.get("sma_50")) else None
                    sma200_val = round(float(row["sma_200"]), 2) if pd.notna(row.get("sma_200")) else None
                    bb_up_val = round(float(row["bb_upper"]), 2) if pd.notna(row.get("bb_upper")) else None
                    bb_mid_val = round(float(row["bb_mid"]), 2) if pd.notna(row.get("bb_mid")) else None
                    bb_low_val = round(float(row["bb_lower"]), 2) if pd.notna(row.get("bb_lower")) else None
                    st_val = round(float(row["supertrend"]), 2) if pd.notna(row.get("supertrend")) else None
                    st_dir = int(row["supertrend_dir"]) if pd.notna(row.get("supertrend_dir")) else 1

                    points.append({
                        "date": time_str,
                        "timestamp": str(row.get("timestamp", "")),
                        "close": c,
                        "open": o,
                        "high": h,
                        "low": l,
                        "volume": v,
                        "is_up": c >= o,
                        "ema_20": ema20_val,
                        "sma_50": sma50_val,
                        "sma_200": sma200_val,
                        "bb_upper": bb_up_val,
                        "bb_mid": bb_mid_val,
                        "bb_lower": bb_low_val,
                        "supertrend": st_val,
                        "supertrend_dir": st_dir,
                        "supertrend_bull": st_val if st_dir == 1 else None,
                        "supertrend_bear": st_val if st_dir == -1 else None,
                    })

                latest = points[-1] if points else None
                first_pt = points[0] if points else None
                prev_close = meta.get("previous_close")
                if not prev_close or prev_close <= 0:
                    prev_close = first_pt["open"] if first_pt else (latest["close"] if latest else None)

                change = round(latest["close"] - prev_close, 2) if (latest and prev_close) else None
                change_pct = round((change / prev_close) * 100, 2) if (change is not None and prev_close) else None

                day_high = round(float(meta.get("day_high") or df["high"].max()), 2) if not df.empty else None
                day_low = round(float(meta.get("day_low") or df["low"].min()), 2) if not df.empty else None
                day_vol = int(meta.get("day_volume") or df["volume"].sum()) if not df.empty else 0
                day_open = round(float(meta.get("day_open") or (first_pt["open"] if first_pt else 0)), 2) if first_pt else None

                high_52w, low_52w, avg_vol = None, None, 0
                try:
                    daily_df = load_ohlcv(ticker, start="2023-01-01", allow_synthetic=False, include_live_session=False)
                    if daily_df is not None and not daily_df.empty:
                        year_df = daily_df.tail(252)
                        high_52w = round(float(year_df["high"].max()), 2) if "high" in year_df else None
                        low_52w = round(float(year_df["low"].min()), 2) if "low" in year_df else None
                        avg_vol = int(year_df["volume"].mean()) if "volume" in year_df else 0
                except Exception:
                    pass

                overlays_latest = {
                    "ema_20": latest.get("ema_20") if latest else None,
                    "sma_50": latest.get("sma_50") if latest else None,
                    "sma_200": latest.get("sma_200") if latest else None,
                    "bb_upper": latest.get("bb_upper") if latest else None,
                    "bb_mid": latest.get("bb_mid") if latest else None,
                    "bb_lower": latest.get("bb_lower") if latest else None,
                    "supertrend": latest.get("supertrend") if latest else None,
                    "supertrend_dir": latest.get("supertrend_dir") if latest else 1,
                }

                ret_at = meta.get("fetched_at") or meta.get("retrieved_at") or utc_now_iso()
                prov = make_provenance(
                    status="available",
                    source=meta.get("source") or "yfinance",
                    timestamp=meta.get("last_traded_at"),
                    fetched_at=ret_at,
                    is_synthetic=False,
                    data_quality="validated",
                )
                return {
                    "ticker": ticker,
                    "period": "1d",
                    "interval": interval,
                    "is_intraday": True,
                    "is_synthetic": False,
                    "status": "available",
                    "is_market_open": meta.get("is_market_open", False),
                    "session_status": meta.get("session_status", ""),
                    "market_time_ist": meta.get("market_time_ist", ""),
                    "last_traded_at": meta.get("last_traded_at"),
                    "session_date": meta.get("session_date"),
                    "latest_price": latest["close"] if latest else None,
                    "prev_close": round(prev_close, 2) if prev_close else None,
                    "day_open": day_open,
                    "day_high": day_high,
                    "day_low": day_low,
                    "day_volume": day_vol,
                    "change": change,
                    "change_pct": change_pct,
                    "high_52w": high_52w,
                    "low_52w": low_52w,
                    "avg_volume": avg_vol,
                    "overlays_latest": overlays_latest,
                    "points": points,
                    "data_freshness": "live" if meta.get("is_market_open") else "cached",
                    "retrieved_at": ret_at,
                    "provider": meta.get("source") or "yfinance",
                    "provenance": prov,
                }
        except Exception as exc:
            logger.warning("Intraday chart unavailable for %s (%s); falling back to real daily sessions", ticker, exc)
            fallback_reason = str(exc)

    try:
        from src.ingest.market_data import get_daily_cache_status, load_ohlcv
        df = load_ohlcv(ticker, start="2023-01-01", allow_synthetic=False, include_live_session=False)
        if df is None or df.empty:
            raise RuntimeError(f"No historical sessions available for {ticker}")

        df = df.sort_values("date").reset_index(drop=True)
        # Compute indicator overlays for chart on full history
        df["ema_20"] = df["close"].ewm(span=20, adjust=False).mean()
        df["sma_50"] = df["close"].rolling(50, min_periods=1).mean()
        df["sma_200"] = df["close"].rolling(200, min_periods=1).mean()

        # Bollinger Bands (20, 2)
        df["bb_mid"] = df["close"].rolling(20, min_periods=1).mean()
        bb_std = df["close"].rolling(20, min_periods=1).std(ddof=0)
        df["bb_upper"] = df["bb_mid"] + 2 * bb_std
        df["bb_lower"] = df["bb_mid"] - 2 * bb_std

        # Supertrend (10, 3)
        from src.market.technical_analyzer import compute_supertrend
        st_vals, st_dirs = compute_supertrend(df, length=10, mult=3.0)
        df["supertrend"] = st_vals
        df["supertrend_dir"] = st_dirs

        period_days = {"1m": 30, "3m": 90, "6m": 180, "1y": 365, "all": len(df), "1d": 30}
        limit = period_days.get(period.lower(), 90)
        sliced = df.tail(limit)

        points = []
        for _, row in sliced.iterrows():
            d_str = str(row["date"])[:10]
            c = round(float(row["close"]), 2) if row.get("close") is not None else 0.0
            o = round(float(row.get("open", c)), 2)
            h = round(float(row.get("high", c)), 2)
            l = round(float(row.get("low", c)), 2)
            v = int(row.get("volume", 0)) if row.get("volume") is not None else 0
            ema20_val = round(float(row["ema_20"]), 2) if pd.notna(row.get("ema_20")) else None
            sma50_val = round(float(row["sma_50"]), 2) if pd.notna(row.get("sma_50")) else None
            sma200_val = round(float(row["sma_200"]), 2) if pd.notna(row.get("sma_200")) else None
            bb_up_val = round(float(row["bb_upper"]), 2) if pd.notna(row.get("bb_upper")) else None
            bb_mid_val = round(float(row["bb_mid"]), 2) if pd.notna(row.get("bb_mid")) else None
            bb_low_val = round(float(row["bb_lower"]), 2) if pd.notna(row.get("bb_lower")) else None
            st_val = round(float(row["supertrend"]), 2) if pd.notna(row.get("supertrend")) else None
            st_dir = int(row["supertrend_dir"]) if pd.notna(row.get("supertrend_dir")) else 1

            points.append({
                "date": d_str,
                "close": c,
                "open": o,
                "high": h,
                "low": l,
                "volume": v,
                "is_up": c >= o,
                "ema_20": ema20_val,
                "sma_50": sma50_val,
                "sma_200": sma200_val,
                "bb_upper": bb_up_val,
                "bb_mid": bb_mid_val,
                "bb_lower": bb_low_val,
                "supertrend": st_val,
                "supertrend_dir": st_dir,
                "supertrend_bull": st_val if st_dir == 1 else None,
                "supertrend_bear": st_val if st_dir == -1 else None,
            })

        latest = points[-1] if points else None
        prev = points[-2] if len(points) >= 2 else latest
        change = round(latest["close"] - prev["close"], 2) if latest and prev else None
        change_pct = round((change / prev["close"]) * 100, 2) if (change is not None and prev and prev["close"]) else None

        year_df = df.tail(252)
        high_52w = round(float(year_df["high"].max()), 2) if not year_df.empty and "high" in year_df else None
        low_52w = round(float(year_df["low"].min()), 2) if not year_df.empty and "low" in year_df else None
        avg_vol = int(year_df["volume"].mean()) if not year_df.empty and "volume" in year_df else 0

        overlays_latest = {
            "ema_20": latest.get("ema_20") if latest else None,
            "sma_50": latest.get("sma_50") if latest else None,
            "sma_200": latest.get("sma_200") if latest else None,
            "bb_upper": latest.get("bb_upper") if latest else None,
            "bb_mid": latest.get("bb_mid") if latest else None,
            "bb_lower": latest.get("bb_lower") if latest else None,
            "supertrend": latest.get("supertrend") if latest else None,
            "supertrend_dir": latest.get("supertrend_dir") if latest else 1,
        }

        cache_stat = get_daily_cache_status(ticker)
        freshness_status = cache_stat.get("status", "cached")
        meta_info = cache_stat.get("meta", {})
        retrieved_at = meta_info.get("retrieved_at") or utc_now_iso()
        prov = getattr(df, "attrs", {}).get("provenance") or make_provenance(
            status="stale" if freshness_status == "stale" else "available",
            source=meta_info.get("source", "yfinance"),
            timestamp=latest["date"] if latest else None,
            fetched_at=retrieved_at,
            is_synthetic=False,
            data_quality="validated",
            error=fallback_reason,
        )

        session_note = (
            "Intraday feed unavailable — showing latest verified daily sessions"
            if is_intraday
            else "Historical Daily Sessions"
        )
        return {
            "ticker": ticker,
            "period": period,
            "is_intraday": False,
            "is_synthetic": False,
            "status": "available",
            "fallback_reason": "intraday_unavailable" if is_intraday else None,
            "session_status": session_note,
            "last_traded_at": f"{latest['date']} (Daily Close)" if latest else None,
            "session_date": latest["date"] if latest else None,
            "latest_price": latest["close"] if latest else None,
            "change": change,
            "change_pct": change_pct,
            "high_52w": high_52w,
            "low_52w": low_52w,
            "avg_volume": avg_vol,
            "overlays_latest": overlays_latest,
            "points": points,
            "data_freshness": freshness_status,
            "retrieved_at": retrieved_at,
            "provider": meta_info.get("provider", "yfinance"),
            "provenance": prov,
        }
    except Exception as exc:
        logger.warning("No real OHLCV chart data available for %s: %s", ticker, exc)
        return {
            "ticker": ticker,
            "period": period,
            "is_intraday": False,
            "is_synthetic": False,
            "status": "unavailable",
            "session_status": "Market Data Unavailable (Delisted / Suspended / Provider Offline)",
            "last_traded_at": None,
            "session_date": None,
            "points": [],
            "latest_price": None,
            "change": None,
            "change_pct": None,
            "high_52w": None,
            "low_52w": None,
            "avg_volume": None,
            "data_freshness": "unavailable",
            "retrieved_at": utc_now_iso(),
            "provider": None,
            "error": "Historical and intraday market data are currently unavailable for this symbol.",
            "provenance": make_provenance(
                status="unavailable",
                source="market_data_unavailable",
                is_synthetic=False,
                data_quality="unavailable",
                error=str(exc),
            ),
        }


@app.get("/api/stocks/{ticker}/technicals", dependencies=[Depends(require_api_auth)])
def stock_technicals(ticker: str, tip_markers: int = 0) -> dict[str, Any]:
    from src.market.provenance import make_provenance, utc_now_iso
    ticker = _clean_ticker(ticker)
    try:
        from src.ingest.market_data import load_ohlcv
        from src.market.technical_analyzer import analyze_technicals, evaluate_tip_divergence
        df = load_ohlcv(ticker, start="2023-01-01", allow_synthetic=False)
        analysis = analyze_technicals(df, ticker)
        divergence = evaluate_tip_divergence(ticker, analysis, tip_markers=tip_markers)
        prov = getattr(df, "attrs", {}).get("provenance") or make_provenance(
            status="available",
            source="market_data",
            timestamp=str(df["date"].max())[:19] if not df.empty and "date" in df.columns else None,
            is_synthetic=False,
            data_quality="validated",
        )
        return {**analysis, "divergence": divergence, "provenance": prov}
    except Exception as exc:
        logger.warning("Technical analysis unavailable for %s: %s", ticker, exc)
        return {
            "ticker": ticker,
            "status": "unavailable",
            "verdict": "UNAVAILABLE",
            "score": None,
            "counts": {"buy": 0, "neutral": 0, "sell": 0, "total": 0},
            "moving_averages": {"verdict": "UNAVAILABLE", "counts": {"buy": 0, "neutral": 0, "sell": 0}, "indicators": []},
            "oscillators": {"verdict": "UNAVAILABLE", "counts": {"buy": 0, "neutral": 0, "sell": 0}, "indicators": []},
            "summary_text": "Market history unavailable for technical computation.",
            "divergence": {
                "divergence_risk": "UNKNOWN",
                "technical_verdict": "UNAVAILABLE",
                "technical_score": None,
                "rationale": "Historical price series unavailable.",
            },
            "provenance": make_provenance(
                status="unavailable",
                source="market_data_unavailable",
                fetched_at=utc_now_iso(),
                is_synthetic=False,
                data_quality="unavailable",
                error=str(exc),
            ),
        }


@app.get("/api/portfolio", dependencies=[Depends(require_api_auth)])
def portfolio(refresh: bool = False) -> dict[str, Any]:
    holdings = _load_portfolio()
    try:
        from src.portfolio.valuation import enrich_and_value_portfolio
        return enrich_and_value_portfolio(holdings, risk_assessor=assess, force_refresh=refresh)
    except Exception as exc:
        logger.error("Error valuing portfolio: %s", exc)
        # Fallback to safe structure if error occurs
        enriched: list[dict[str, Any]] = []
        for item in holdings:
            rec = dict(item)
            rec["invested_value"] = _holding_value(rec)
            try:
                rec["risk"] = assess(str(rec.get("ticker", "")).upper())
            except Exception:
                rec["risk"] = {"score": None, "band": "Unavailable", "verdict": ""}
            enriched.append(rec)
        return {
            "holdings": enriched,
            "count": len(enriched),
            "total_positions": len(enriched),
            "total_invested": sum(h.get("invested_value", 0.0) for h in enriched),
            "total_actual_cost": sum(h.get("invested_value", 0.0) for h in enriched),
            "total_estimated_cost": 0.0,
            "total_market_value": 0.0,
            "total_unrealized_pnl": None,
            "total_unrealized_return_pct": None,
            "unpriced_count": len(enriched),
            "is_partial_valuation": True,
        }


@app.get("/api/portfolio/analytics", dependencies=[Depends(require_api_auth)])
def portfolio_analytics(refresh: bool = False) -> dict[str, Any]:
    """Return institutional portfolio analytics, concentration ratios, HHI, and stress scenarios."""
    holdings = _load_portfolio()
    try:
        from src.portfolio.valuation import enrich_and_value_portfolio
        from src.portfolio.analytics import run_portfolio_analytics
        valued = enrich_and_value_portfolio(holdings, risk_assessor=assess, force_refresh=refresh)
        analytics = valued.get("analytics")
        if not analytics:
            analytics = run_portfolio_analytics(valued.get("holdings", []), valued.get("summary", {}))
        return {
            "status": "ok",
            "summary": valued.get("summary", {}),
            "analytics": analytics,
        }
    except Exception as exc:
        logger.error("Error generating portfolio analytics: %s", exc)
        raise HTTPException(status_code=500, detail=f"Failed generating portfolio analytics: {exc}")


@app.post("/api/portfolio/holdings", dependencies=[Depends(require_api_auth)])
def add_holding(request: HoldingRequest) -> dict[str, Any]:
    items = _load_portfolio()
    ticker = _clean_ticker(request.ticker)
    exchange = _clean_exchange(request.exchange)

    buy_price: float | None = None
    for cand in [request.average_buy_price, request.avg_buy_price, request.averagePrice]:
        if cand is not None:
            try:
                val = float(cand)
                if val > 0:
                    buy_price = round(val, 2)
            except (ValueError, TypeError):
                pass
            break

    item = {
        "exchange": exchange,
        "ticker": ticker,
        "bse_code": request.bse_code,
        "quantity": float(request.quantity),
        "average_buy_price": buy_price,
        "avg_buy_price": buy_price,
    }
    replaced = False
    for idx, existing in enumerate(items):
        if str(existing.get("ticker", "")).upper() == ticker and str(existing.get("exchange", "")).upper() == exchange:
            items[idx] = item
            replaced = True
            break
    if not replaced:
        items.append(item)
    _save_portfolio(items)

    try:
        from src.portfolio.valuation import enrich_and_value_portfolio
        enriched = enrich_and_value_portfolio([item], risk_assessor=assess, force_refresh=True)
        if enriched.get("holdings"):
            return enriched["holdings"][0]
    except Exception as exc:
        logger.debug("Failed enriching newly added holding: %s", exc)

    return item


@app.delete("/api/portfolio/holdings/{ticker}", dependencies=[Depends(require_admin_auth)])
def delete_holding(ticker: str, exchange: str | None = None) -> dict[str, Any]:
    clean_ticker = _clean_ticker(ticker)
    clean_ex = _clean_exchange(exchange) if exchange else None
    items = _load_portfolio()
    new_items = [
        item
        for item in items
        if not (
            str(item.get("ticker", "")).upper() == clean_ticker
            and (clean_ex is None or str(item.get("exchange", "NSE")).upper() == clean_ex)
        )
    ]
    if len(new_items) == len(items):
        raise HTTPException(status_code=404, detail="Holding not found")
    _save_portfolio(new_items)
    return {"deleted": clean_ticker, "exchange": clean_ex, "count": len(new_items)}


# ==============================================================================
# DAKOTA INTELLIGENCE CORE API ROUTES
# ==============================================================================

from starlette.responses import StreamingResponse, HTMLResponse
from src.intelligence.engine import IntelligenceEngine
from src.intelligence.models import IntelligenceQuery, SearchFilter, FeedbackItem
from src.intelligence.search import search_cross_module
from src.intelligence.reporter import ReportGenerator
from src.intelligence.conversations import (
    create_conversation,
    list_conversations,
    get_conversation_history,
    delete_conversation,
    record_feedback,
)
from src.intelligence.provider import get_ai_provider, test_provider_connectivity

_intelligence_engine = IntelligenceEngine()
_report_generator = ReportGenerator()


@app.get("/api/intelligence/status", dependencies=[Depends(require_api_auth)])
def intelligence_status() -> dict[str, Any]:
    """Return Intelligence Core provider, model, and operational status."""
    provider = get_ai_provider()
    return {
        "status": "online",
        "provider": provider.get_status(),
        "capabilities": [
            "grounded_retrieval",
            "citation_attribution",
            "cross_module_search",
            "multi_format_reports",
            "streaming_copilot",
            "prompt_injection_guard",
        ],
    }


@app.get("/api/intelligence/test-provider", dependencies=[Depends(require_admin_auth)])
def intelligence_test_provider() -> dict[str, Any]:
    """Run real-time diagnostics on local Qwen GPU and external AI providers."""
    return test_provider_connectivity()


@app.post("/api/intelligence/warmup", dependencies=[Depends(require_admin_auth)])
def intelligence_warmup_local_ai() -> dict[str, Any]:
    """Pre-load local Qwen3.5-9B 4-bit weights into RTX 4060 GPU VRAM cleanly."""
    from src.intelligence.jev.qwen_runtime import LocalQwenRuntime

    LocalQwenRuntime.ensure_loaded()
    return {
        "status": "loaded",
        "runtime": LocalQwenRuntime.get_status(),
    }


@app.post("/api/intelligence/query", dependencies=[Depends(require_api_auth)])
def intelligence_query(
    request: IntelligenceQuery,
    owner_id: str = Depends(require_authenticated_owner),
) -> dict[str, Any]:
    """Execute grounded question-answering with citation binding."""
    try:
        sanitized_ctx = dict(request.active_context or {})
        sanitized_ctx.pop("watchlist_owner_id", None)
        sanitized_ctx.pop("requested_owner_id", None)
        sanitized_ctx["authorized_owner_id"] = owner_id
        sanitized_ctx["watchlist_authorized"] = True
        scoped_req = request.model_copy(update={"active_context": sanitized_ctx})
        answer = _intelligence_engine.process_query(scoped_req)
        return answer.model_dump()
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Intelligence Core request failed", context="intelligence_query"),
        ) from exc


@app.get("/api/intelligence/query/stream", dependencies=[Depends(require_api_auth)])
def intelligence_query_stream(
    query: str,
    conversation_id: str | None = None,
    ticker: str | None = None,
    investigation_id: str | None = None,
    owner_id: str = Depends(require_authenticated_owner),
) -> StreamingResponse:
    """Stream AI Copilot response using Server-Sent Events (SSE)."""
    if not query.strip():
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    ctx: dict[str, Any] = {
        "authorized_owner_id": owner_id,
        "watchlist_authorized": True,
    }
    if ticker:
        ctx["ticker"] = _clean_ticker(ticker)
    if investigation_id:
        ctx["investigation_id"] = _clean_id(investigation_id, "investigation_id")
    clean_conv_id = _clean_id(conversation_id, "conversation_id") if conversation_id else None

    req = IntelligenceQuery(
        query=query,
        conversation_id=clean_conv_id,
        active_context=ctx,
        stream=True,
    )

    def event_stream():
        try:
            for event_chunk in _intelligence_engine.stream_query(req):
                yield event_chunk
        except Exception as exc:
            safe_err = safe_error_detail(exc, "Streaming query failed", context="intelligence_stream")
            yield f"data: {json.dumps({'type': 'error', 'error': safe_err})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/intelligence/search", dependencies=[Depends(require_api_auth)])
def intelligence_search(
    search: str = "",
    entity: str = "",
    band: str = "",
    types: str = "",
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """Unified search across Stocks, Live Investigations, Campaigns, and Portfolio."""
    source_list = [t.strip().lower() for t in types.split(",") if t.strip()] if types else []
    filters = SearchFilter(
        search=search,
        entity=entity,
        risk_band=band,
        source_types=source_list,
        page=page,
        limit=limit,
    )
    return search_cross_module(filters)


@app.get("/api/intelligence/conversations", dependencies=[Depends(require_api_auth)])
def intelligence_list_conversations(limit: int = 30) -> dict[str, Any]:
    """List recent conversation sessions."""
    return {"conversations": list_conversations(limit=limit)}


@app.post("/api/intelligence/conversations", dependencies=[Depends(require_api_auth)])
def intelligence_create_conversation(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Create a new conversational intelligence session."""
    payload = payload or {}
    title = str(payload.get("title") or "New Investigation Session")
    context = payload.get("context")
    return create_conversation(title=title, context=context)


@app.get("/api/intelligence/conversations/{conversation_id}", dependencies=[Depends(require_api_auth)])
def intelligence_get_conversation(conversation_id: str) -> dict[str, Any]:
    """Get full message history and citations for a conversation."""
    clean_id = _clean_id(conversation_id, "conversation_id")
    history = get_conversation_history(clean_id)
    return {"conversation_id": clean_id, "messages": history}


@app.delete("/api/intelligence/conversations/{conversation_id}", dependencies=[Depends(require_admin_auth)])
def intelligence_delete_conversation(conversation_id: str) -> dict[str, Any]:
    """Delete a conversation session."""
    clean_id = _clean_id(conversation_id, "conversation_id")
    deleted = delete_conversation(clean_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"deleted": clean_id}


@app.post("/api/intelligence/report", dependencies=[Depends(require_api_auth)])
def intelligence_generate_report(payload: dict[str, Any]) -> dict[str, Any]:
    """Generate structured intelligence brief."""
    raw_ticker = payload.get("ticker")
    ticker = _clean_ticker(str(raw_ticker)) if raw_ticker else None
    raw_inv_id = payload.get("investigation_id")
    inv_id = _clean_id(str(raw_inv_id), "investigation_id") if raw_inv_id else None
    rep_type = str(payload.get("report_type") or "company_brief")
    custom_title = payload.get("title")

    rep = _report_generator.generate_report(
        report_type=rep_type,
        ticker=ticker,
        investigation_id=inv_id,
        custom_title=custom_title,
    )
    md_content = _report_generator.render_markdown(rep)
    html_content = _report_generator.render_html(rep)

    return {
        "report": rep.model_dump(),
        "markdown": md_content,
        "html": html_content,
    }


@app.get("/api/intelligence/report/{report_id}/export", dependencies=[Depends(require_api_auth)])
def intelligence_export_report(
    report_id: str,
    ticker: str | None = None,
    format: str = "html",
) -> Any:
    """Export report as institutional PDF, printable HTML, or Markdown."""
    clean_report_id = _clean_id(report_id, "report_id")
    target_ticker = _clean_ticker(ticker) if ticker else _clean_ticker(clean_report_id)
    if format.lower() == "pdf":
        from src.intelligence.research_orchestrator import research_orchestrator, ResearchRequest
        from src.intelligence.research_pdf import render_research_pdf
        req = ResearchRequest(
            ticker=target_ticker,
            query=f"Generate institutional research dossier for {target_ticker}",
            include_qn=True,
            include_jav=False,
            include_risk_engine=True,
            include_regulatory_evidence=True,
        )
        res = research_orchestrator.execute_research(req)
        pdf_bytes = render_research_pdf(res)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": safe_content_disposition("Dakota_Report", f"{target_ticker}_{res.research_id}", "pdf"),
                "Content-Type": "application/pdf",
            },
        )

    rep = _report_generator.generate_report(ticker=target_ticker)
    if format.lower() == "markdown":
        return PlainTextResponse(_report_generator.render_markdown(rep), media_type="text/markdown")
    return HTMLResponse(_report_generator.render_html(rep))


@app.post("/api/intelligence/research", dependencies=[Depends(require_api_auth)])
def intelligence_run_research(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute unified multi-model research across QN, JAV, Risk Engine, and Regulatory Evidence."""
    from src.intelligence.research_orchestrator import research_orchestrator, ResearchRequest
    sanitized_payload = dict(payload)
    if sanitized_payload.get("ticker"):
        sanitized_payload["ticker"] = _clean_ticker(str(sanitized_payload["ticker"]))
    try:
        req = ResearchRequest(**sanitized_payload)
        res = research_orchestrator.execute_research(req)
        return res.model_dump()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(exc, "Research orchestration failed", context="intelligence_research"),
        ) from exc


@app.get("/api/intelligence/research/{research_id}", dependencies=[Depends(require_api_auth)])
def intelligence_get_research(research_id: str) -> dict[str, Any]:
    """Retrieve cached unified research result by ID."""
    clean_id = _clean_id(research_id, "research_id")
    from src.intelligence.research_orchestrator import research_orchestrator
    res = research_orchestrator.get_research_by_id(clean_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"Research dossier '{clean_id}' not found")
    return res.model_dump()


@app.get("/api/intelligence/research/{research_id}/export.pdf", dependencies=[Depends(require_api_auth)])
def intelligence_export_research_pdf(research_id: str) -> Response:
    """Download institutional research report as a formatted PDF."""
    clean_id = _clean_id(research_id, "research_id")
    from src.intelligence.research_orchestrator import research_orchestrator
    from src.intelligence.research_pdf import render_research_pdf
    res = research_orchestrator.get_research_by_id(clean_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"Research dossier '{clean_id}' not found")
    pdf_bytes = render_research_pdf(res)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": safe_content_disposition("Dakota_Research", f"{res.ticker}_{res.research_id}", "pdf"),
            "Content-Type": "application/pdf",
        },
    )


@app.post("/api/intelligence/feedback", dependencies=[Depends(require_api_auth)])
def intelligence_submit_feedback(request: FeedbackItem) -> dict[str, Any]:
    """Submit user feedback or flag citation inaccuracies."""
    record_feedback(
        answer_id=request.answer_id,
        query=request.query,
        feedback_type=request.feedback_type,
        notes=request.notes,
    )
    return {"status": "recorded"}


# --- JEV Financial Intelligence Subsystem ---
try:
    from src.intelligence.jev.api import router as jev_router
    app.include_router(jev_router)
    logger.info("Mounted JEV intelligence subsystem router at /api/intelligence/jev")
except Exception as exc:
    logger.warning("Could not mount JEV intelligence router: %s", exc)


# --- QN & JAV Quantitative Surveillance Subsystem ---
try:
    from src.surveillance.api import router as surveillance_router
    app.include_router(surveillance_router)
    logger.info("Mounted QN & JAV quantitative surveillance router at /api/surveillance/qn")
except Exception as exc:
    logger.warning("Could not mount surveillance router: %s", exc)



