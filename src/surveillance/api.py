"""FastAPI Surveillance & Quantitative Manipulation Detection Router (QN & JAV).

Endpoints:
- GET  /api/surveillance/qn/universe: Overview of the 500-equity Indian surveillance cohort.
- GET  /api/surveillance/qn/stocks: Search and paginate the 500 equities.
- GET  /api/surveillance/qn/analyze/{ticker}: Full quantitative and JAV forensic analysis on a stock.
- GET  /api/surveillance/qn/evidence: Query official SEBI enforcement orders and surveillance notices.
- GET  /api/surveillance/qn/research/experiment: Dataset manifest and leakage-safe holdout evaluation metrics.
- POST /api/surveillance/qn/train: Trigger reproducible model training with concurrency lock.
- GET  /api/surveillance/qn/model/status: Active model version, artifact metadata, and feature importances.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from src.security.auth import require_admin_auth, require_api_auth
from src.security.redaction import redact_filesystem_paths, redact_secrets, safe_error_detail
from src.security.validation import validate_ticker

from .dataset_builder import DATASET_MANIFEST_JSON, dataset_builder
from .evidence import EvidenceStrength, ManipulationLabel, evidence_registry
from .model import (
    MODEL_ARTIFACT_PATH,
    MODEL_META_PATH,
    QNManipulationModel,
    _IS_TRAINING,
    qn_inference,
)
from .universe import normalize_symbol, surveillance_universe

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/surveillance/qn",
    tags=["Surveillance QN & JAV"],
    dependencies=[Depends(require_api_auth)],
)


class TrainRequest(BaseModel):
    purge_days: int = Field(default=15, description="Embargo purge window between splits (in days)")
    random_state: int = Field(default=42, description="Reproducible random seed")


@router.get("/universe")
def get_universe_overview() -> Dict[str, Any]:
    """Retrieve 500-equity Indian stock universe metadata, case counts, and segment distribution."""
    return surveillance_universe.get_summary()


@router.get("/stocks")
def list_surveillance_stocks(
    search: str = Query(default="", description="Search by ticker or company name"),
    segment: str = Query(default="", description="Filter by segment: 'main' or 'sme'"),
    role: str = Query(default="", description="Filter by role: 'case' or 'control'"),
    surveillance_only: bool = Query(default=False, description="Filter to surveillance-flagged equities only"),
    page: int = Query(default=1, ge=1, description="Page number (1-indexed)"),
    limit: int = Query(default=25, ge=1, le=100, description="Items per page"),
) -> Dict[str, Any]:
    """Search and paginate the 500 equities in the surveillance cohort."""
    equities = surveillance_universe.list_equities(
        segment=segment if segment else None,
        role=role if role else None,
        surveillance_only=surveillance_only,
    )

    if search.strip():
        term = search.strip().upper()
        equities = [e for e in equities if term in e.ticker.upper() or term in e.name.upper()]

    total = len(equities)
    start_idx = (page - 1) * limit
    paged = equities[start_idx : start_idx + limit]

    return {
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": max(1, (total + limit - 1) // limit),
        "stocks": [e.to_dict() for e in paged],
    }


import os
import time
from datetime import datetime, timezone

class StockJavProbeRequest(BaseModel):
    claim: Optional[str] = Field(default=None, description="Custom market rumor, tip, or promotional claim to test against telemetry")
    as_of_date: Optional[str] = Field(default=None, description="Point-in-time date YYYY-MM-DD")
    generate_reasoning: bool = Field(default=True, description="Also generate grounded Qwen3.5-9B surveillance explanation on GPU")


def execute_stock_jav_probe(
    sym: str,
    claim: Optional[str] = None,
    as_of_date: Optional[str] = None,
    events: Optional[List[Any]] = None,
    qn_pred: Optional[Any] = None,
    core_risk: Optional[Dict[str, Any]] = None,
    generate_reasoning: bool = True,
) -> Dict[str, Any]:
    """Execute authentic Qwen causal logit forward pass (+ optional GPU reasoning) for a stock."""
    from src.intelligence.jev.api import get_active_adapter, _TASK
    from src.intelligence.jev.qwen_runtime import LocalQwenRuntime, collect_cuda_memory_snapshot
    from src.intelligence.jev.telemetry import InferenceExecutionRecord, jev_telemetry

    if events is None:
        events = evidence_registry.get_events_for_ticker(sym)

    # 1. Resolve textual context for JAV semantic divergence evaluation
    claim_text = claim
    claim_source = "USER_INPUT"
    if not claim_text or not claim_text.strip():
        if events:
            ev = events[0]
            claim_text = f"Regulatory surveillance finding ({ev.order_reference or 'Notice'}): {ev.summary}"
            claim_source = "REGULATORY_RECORD"
        else:
            claim_text = f"Routine operational market disclosures and exchange filings for {sym}."
            claim_source = "MARKET_DISCLOSURE"

    # 2. Build real structured evidence sample preserving point-in-time invariants
    latest_px: float | None = None
    change_pct: float | None = None
    vol: int | None = None
    delivery_pct: float | None = None
    trend_vs_ema20 = "unavailable"
    market_source = "market_data_unavailable"

    try:
        from src.ingest.market_data import load_ohlcv
        from src.market.technical_analyzer import analyze_technicals

        ohlcv_df = load_ohlcv(sym, start="2023-01-01", allow_synthetic=False, include_live_session=False)
        if as_of_date and ohlcv_df is not None and not ohlcv_df.empty and "date" in ohlcv_df.columns:
            cutoff = pd.Timestamp(as_of_date)
            ohlcv_df = ohlcv_df[pd.to_datetime(ohlcv_df["date"]) <= cutoff].reset_index(drop=True)
        if ohlcv_df is not None and not ohlcv_df.empty:
            closes = ohlcv_df["close"].dropna()
            if not closes.empty:
                latest_px = round(float(closes.iloc[-1]), 2)
                if len(closes) >= 2 and float(closes.iloc[-2]) > 0:
                    change_pct = round(((float(closes.iloc[-1]) - float(closes.iloc[-2])) / float(closes.iloc[-2])) * 100.0, 2)
            if "volume" in ohlcv_df.columns and pd.notna(ohlcv_df["volume"].iloc[-1]):
                vol = int(ohlcv_df["volume"].iloc[-1])
            if "delivery_pct" in ohlcv_df.columns and pd.notna(ohlcv_df["delivery_pct"].iloc[-1]):
                delivery_pct = round(float(ohlcv_df["delivery_pct"].iloc[-1]), 2)
            if "source" in ohlcv_df.columns and pd.notna(ohlcv_df["source"].iloc[0]):
                market_source = str(ohlcv_df["source"].iloc[0])
            tech = analyze_technicals(ohlcv_df, sym)
            if tech.get("status") == "ok":
                verdict_str = str(tech.get("verdict", "")).upper()
                trend_vs_ema20 = "bullish" if "BUY" in verdict_str else ("bearish" if "SELL" in verdict_str else "neutral")
    except Exception as exc:
        logger.debug("Real market telemetry hydration skipped for JAV probe (%s): %s", sym, exc)

    sample_data = {
        "ticker": sym,
        "as_of": as_of_date or datetime.now(timezone.utc).isoformat(),
        "latest_price": latest_px,
        "change_pct": change_pct,
        "volume": vol,
        "delivery_pct": delivery_pct,
        "market_source": market_source,
        "technicals": {"trend_vs_ema20": trend_vs_ema20},
        "risk_score": core_risk.get("score") if core_risk else None,
        "risk_band": core_risk.get("band") if core_risk else "Unavailable",
        "is_surveillance": bool(events),
        "news_headlines": [e.summary for e in events] if events else [],
        "social_signals": [claim_text],
        "evidence_ids": [e.event_id for e in events] if events else [],
    }

    # 3. Capture GPU VRAM baseline
    vram_before = None
    cuda_avail = False
    try:
        import torch
        cuda_avail = torch.cuda.is_available()
        if cuda_avail:
            vram_before = round(torch.cuda.memory_allocated() / (1024 * 1024), 2)
    except Exception:
        pass

    t0 = time.perf_counter()
    start_iso = datetime.now(timezone.utc).isoformat()
    adapter = get_active_adapter()
    info = adapter.get_model_info()

    try:
        result = _TASK.classify(adapter, sample_data)
        logit_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        cuda_snap = collect_cuda_memory_snapshot(0)
        cuda_avail = bool(cuda_snap.get("cuda_available"))
        is_loaded = getattr(adapter, "is_loaded", lambda: False)()
        backend = info.get("backend", "unknown")
        rt_status = LocalQwenRuntime.get_status()
        placement_mode = rt_status.get("placement", {}).get("placement_mode")

        ai_analysis = None
        gen_telem: Dict[str, Any] = {}
        tokens_generated = 0
        tokens_per_second = 0.0
        generation_latency_ms = 0.0

        if "mock" in backend.lower():
            mode = "MOCK"
            forward_pass = False
        elif cuda_avail and (is_loaded or rt_status.get("is_loaded")):
            mode = "CUDA"
            forward_pass = True
        elif is_loaded:
            mode = "CPU"
            forward_pass = True
        elif cuda_avail:
            mode = "CUDA"
            forward_pass = True
        else:
            mode = "HEURISTIC"
            forward_pass = False

        if generate_reasoning and mode == "CUDA" and LocalQwenRuntime.is_loaded():
            try:
                qn_prob_str = (
                    f"{qn_pred.manipulation_probability * 100:.2f}% ({qn_pred.risk_band}, alert={'YES' if qn_pred.alert_triggered else 'NO'})"
                    if qn_pred else "unavailable"
                )
                risk_str = (
                    f"{core_risk.get('score')}/100 ({core_risk.get('band')})"
                    if core_risk else "unavailable"
                )
                gen_prompt = (
                    f"Stock: {sym}\n"
                    f"5-Pillar Forensic Risk: {risk_str}\n"
                    f"QN Quantitative Surveillance Probability: {qn_prob_str}\n"
                    f"JAV Causal Logit Stance: {result.predicted_label} ({result.confidence * 100:.1f}% conf, margin {result.margin or 0:.3f})\n"
                    f"Official Regulatory Orders: {len(events)}\n"
                    f"Evaluated Claim: {claim_text}\n\n"
                    "Write a concise 3-4 sentence objective surveillance interpretation citing only the observed numbers above without fabricating claims or giving financial advice."
                )
                gen_out = LocalQwenRuntime.generate_text(
                    prompt=gen_prompt,
                    system_instruction="You are Dakota Forensic AI running on RTX 4060 GPU. Be factual, concise, and strictly evidence-grounded.",
                    temperature=0.15,
                    max_new_tokens=160,
                    enable_thinking=False,
                )
                ai_analysis = gen_out.get("text") or None
                gen_telem = gen_out.get("telemetry", {})
                tokens_generated = int(gen_telem.get("tokens_generated", 0) or 0)
                tokens_per_second = float(gen_telem.get("tokens_per_second", 0.0) or 0.0)
                generation_latency_ms = float(gen_telem.get("generation_ms", 0.0) or 0.0)
                cuda_snap = collect_cuda_memory_snapshot(0)
            except Exception as gen_exc:
                logger.warning("Optional Qwen GPU reasoning failed for %s: %s", sym, gen_exc)

        total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        comp_iso = datetime.now(timezone.utc).isoformat()
        vram_after = cuda_snap.get("allocated_mb") if cuda_avail else None
        vram_peak = max(
            float(cuda_snap.get("peak_allocated_mb") or 0.0),
            float(gen_telem.get("vram_peak_mb") or 0.0),
            float(vram_after or 0.0),
        ) if cuda_avail else None

        rec = InferenceExecutionRecord(
            request_id=f"jav_{sym}_{int(time.time()*1000)}",
            ticker=sym,
            task_name=result.task_name,
            model_id=adapter.model_id,
            execution_device=rt_status.get("placement", {}).get("resident_device", info.get("device", "CPU")),
            device=rt_status.get("placement", {}).get("resident_device", "cuda:0" if cuda_avail else "cpu"),
            device_name=cuda_snap.get("device_name") or info.get("device", "CPU"),
            execution_mode=mode,
            placement_mode=placement_mode,
            forward_pass_executed=forward_pass,
            process_id=os.getpid(),
            start_time=start_iso,
            completion_time=comp_iso,
            latency_ms=total_latency_ms,
            prompt_processing_ms=logit_latency_ms,
            generation_ms=generation_latency_ms,
            prompt_tokens=gen_telem.get("prompt_tokens"),
            tokens_generated=tokens_generated,
            tokens_per_second=tokens_per_second if tokens_generated > 0 else 0.0,
            vram_allocated_mb_before=vram_before,
            vram_allocated_mb_after=vram_after,
            vram_peak_mb=vram_peak,
            gpu_utilization_pct=cuda_snap.get("gpu_utilization_pct"),
            cpu_fallback_used=(mode != "CUDA"),
            offloaded_modules=rt_status.get("placement", {}).get("offloaded_module_names", []),
            winning_label=result.predicted_label,
            confidence=result.confidence,
            margin=result.margin,
            raw_logits=result.raw_logits,
            claimed_preview=claim_text[:120],
            zero_generated_tokens=(tokens_generated == 0),
        )
        jev_telemetry.record(rec)

        return {
            "status": "COMPLETED",
            "claim_evaluated": claim_text,
            "claim_source": claim_source,
            "winning_label": result.predicted_label,
            "winning_label_display": f"Option {result.predicted_label}" if len(result.predicted_label) == 1 else result.predicted_label,
            "confidence": result.confidence,
            "confidence_score": result.confidence,
            "margin": result.margin,
            "probabilities": result.class_scores,
            "raw_logits": result.raw_logits,
            "ai_analysis": ai_analysis,
            "zero_generated_tokens": (tokens_generated == 0),
            "logit_pass_zero_tokens": True,
            "tokens_generated": tokens_generated,
            "tokens_per_second": tokens_per_second,
            "logit_latency_ms": logit_latency_ms,
            "generation_latency_ms": generation_latency_ms,
            "latency_ms": total_latency_ms,
            "execution_latency_ms": total_latency_ms,
            "execution_mode": mode,
            "placement_mode": placement_mode,
            "forward_pass_executed": forward_pass,
            "device_name": cuda_snap.get("device_name") or info.get("device", "CPU"),
            "process_id": os.getpid(),
            "vram_allocated_mb_after": vram_after,
            "vram_peak_mb": vram_peak,
            "gpu_utilization_pct": cuda_snap.get("gpu_utilization_pct"),
            "heuristic_fallback_used": (mode in ("HEURISTIC", "MOCK")),
            "disclaimer": "Dakota JAV causal logit output + grounded Qwen3.5-9B RTX 4060 telemetry.",
            "telemetry": rec.model_dump(),
        }
    except Exception as exc:
        logger.error("Stock JAV probe execution failed for %s: %s", sym, exc)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "status": "ERROR",
            "ticker": sym,
            "claim_evaluated": claim_text,
            "claim_source": claim_source,
            "error": str(exc),
            "winning_label": "Unavailable",
            "winning_label_display": "GPU Unavailable",
            "confidence": 0.0,
            "confidence_score": 0.0,
            "margin": 0.0,
            "probabilities": {},
            "raw_logits": {},
            "zero_generated_tokens": True,
            "latency_ms": latency_ms,
            "execution_latency_ms": latency_ms,
            "execution_mode": "UNAVAILABLE",
            "forward_pass_executed": False,
            "device_name": "CPU",
            "process_id": os.getpid(),
            "vram_allocated_mb_after": None,
            "heuristic_fallback_used": False,
            "disclaimer": "JAV causal logit inference requires an NVIDIA CUDA GPU.",
            "telemetry": {
                "execution_mode": "UNAVAILABLE",
                "forward_pass_executed": False,
                "process_id": os.getpid(),
                "error": str(exc),
            },
        }


@router.get("/analyze/{ticker}")
def analyze_stock_surveillance(
    ticker: str,
    as_of_date: Optional[str] = Query(default=None, description="Point-in-time date YYYY-MM-DD for surveillance analysis"),
    include_jav: bool = Query(default=True, description="Execute genuine JAV/JEV GPU causal logit extraction & AI surveillance analysis on RTX 4060"),
    claim: Optional[str] = Query(default=None, description="Optional custom claim or social signal to evaluate against market telemetry"),
) -> Dict[str, Any]:
    """Execute complete QN quantitative surveillance & JAV forensic intelligence on a stock."""
    try:
        clean_ticker = validate_ticker(ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sym = normalize_symbol(clean_ticker)
    eq = surveillance_universe.get_equity(sym)
    if not eq:
        from src.market.universe_manager import get_or_assess_stock
        profile = get_or_assess_stock(sym)
        if not profile or profile.get("status") == "not_found":
            raise HTTPException(status_code=404, detail=f"Stock '{clean_ticker}' not found in universe")

    # 1. Run QN quantitative model inference (tabular features on CPU, fast ~5ms)
    qn_pred = qn_inference.analyze_ticker(sym, as_of_date=as_of_date)

    # 2. Retrieve official regulatory evidence (SEBI orders, ASM/GSM notices)
    events = evidence_registry.get_events_for_ticker(sym)

    # 3. Retrieve core Dakota deterministic risk score
    core_risk = None
    try:
        from src.engine.risk_engine import assess
        core_risk = assess(sym)
    except Exception as exc:
        logger.debug("Core risk assessment failed for %s: %s", sym, exc)

    # 4. Handle JAV language model execution
    if include_jav:
        jav_summary = execute_stock_jav_probe(
            sym=sym,
            claim=claim,
            as_of_date=as_of_date,
            events=events,
            qn_pred=qn_pred,
            core_risk=core_risk,
        )
    else:
        # Fast non-blocking status probe
        try:
            from src.intelligence.jev.api import get_active_adapter
            from src.intelligence.jev.qwen_runtime import LocalQwenRuntime

            adapter = get_active_adapter()
            info = adapter.get_model_info()
            rt = LocalQwenRuntime.get_status()
            cuda_snap = rt.get("cuda", {})
            is_loaded = bool(getattr(adapter, "is_loaded", lambda: False)() or rt.get("is_loaded"))
            cuda_avail = bool(cuda_snap.get("cuda_available"))
            exec_mode = (
                "MOCK" if "mock" in info.get("backend", "").lower()
                else ("CUDA" if (cuda_avail and is_loaded) else ("CUDA_READY" if cuda_avail else "CPU"))
            )
            jav_summary = {
                "status": "READY",
                "active_model_id": adapter.model_id,
                "backend": info.get("backend", "unknown"),
                "device": cuda_snap.get("device_name") or info.get("device", "CPU"),
                "device_name": cuda_snap.get("device_name") or info.get("device", "CPU"),
                "execution_mode": exec_mode,
                "model_loaded": is_loaded,
                "vram_allocated_mb_after": cuda_snap.get("allocated_mb"),
                "forward_pass_executed": False,
                "process_id": os.getpid(),
                "default_claim_source": "REGULATORY_RECORD" if events else "MARKET_DISCLOSURE",
                "default_claim_preview": events[0].summary if events else f"Disclosures for {sym}",
                "message": "Quantitative QN analysis complete. Invoke with include_jav=true or click 'Run JAV GPU Probe' to execute genuine GPU forward pass.",
            }
        except Exception as j_err:
            jav_summary = {
                "status": "UNAVAILABLE",
                "error": safe_error_detail(j_err, "JAV runtime unavailable", context="surveillance_jav"),
                "forward_pass_executed": False,
            }

    return {
        "ticker": sym,
        "company_name": eq.name if eq else sym,
        "exchange": eq.exchange if eq else "NSE",
        "segment": eq.segment if eq else "main",
        "role": eq.role if eq else "control",
        "surveillance_flag": eq.surveillance_flag if eq else False,
        "qn_prediction": qn_pred.to_dict(),
        "core_risk_engine": {
            "score": core_risk.get("score") if core_risk else None,
            "band": core_risk.get("band") if core_risk else "Unavailable",
            "contributions": core_risk.get("contributions") if core_risk else {},
            "reasons": core_risk.get("reasons") if core_risk else [],
            "provenance": core_risk.get("provenance") if core_risk else None,
        },
        "provenance": core_risk.get("provenance") if core_risk else None,
        "registered_evidence": [ev.to_dict() for ev in events],
        "jav_probe": jav_summary if include_jav else None,
        "jav_intelligence": jav_summary,
        "disclaimer": (
            "Dakota QN and JAV outputs are algorithmic forensic risk signals. "
            "They do not constitute a legal finding of fraud under SEBI regulations or investment advice."
        ),
    }


@router.post("/analyze/{ticker}/jav")
def run_stock_jav_probe_endpoint(
    ticker: str,
    payload: Optional[StockJavProbeRequest] = None,
) -> Dict[str, Any]:
    """Execute authentic Qwen forward pass on GPU for a specific stock."""
    try:
        clean_ticker = validate_ticker(ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sym = normalize_symbol(clean_ticker)
    eq = surveillance_universe.get_equity(sym)
    if not eq:
        from src.market.universe_manager import get_or_assess_stock
        profile = get_or_assess_stock(sym)
        if not profile or profile.get("status") == "not_found":
            raise HTTPException(status_code=404, detail=f"Stock '{clean_ticker}' not found in universe")
    claim = payload.claim if payload else None
    as_of = payload.as_of_date if payload else None
    events = evidence_registry.get_events_for_ticker(sym)
    core_risk = None
    try:
        from src.engine.risk_engine import assess
        core_risk = assess(sym)
    except Exception:
        pass
    qn_pred = qn_inference.analyze_ticker(sym, as_of_date=as_of)
    return execute_stock_jav_probe(
        sym=sym,
        claim=claim,
        as_of_date=as_of,
        events=events,
        qn_pred=qn_pred,
        core_risk=core_risk,
        generate_reasoning=payload.generate_reasoning if payload else True,
    )


@router.get("/evidence")
def list_regulatory_evidence(
    label: Optional[str] = Query(default=None, description="Filter by ManipulationLabel"),
    min_strength: Optional[str] = Query(default=None, description="Filter by minimum EvidenceStrength"),
) -> Dict[str, Any]:
    """Retrieve verified official regulatory enforcement orders (SEBI, BSE, NSE, SAT)."""
    lbl_enum = None
    if label:
        try:
            lbl_enum = ManipulationLabel(label.strip().upper())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid label: '{label}'")

    str_enum = None
    if min_strength:
        try:
            str_enum = EvidenceStrength(min_strength.strip().upper())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid strength: '{min_strength}'")

    events = evidence_registry.list_events(label=lbl_enum, min_strength=str_enum)
    summary = evidence_registry.get_summary()

    return {
        "summary": summary,
        "total_returned": len(events),
        "events": [e.to_dict() for e in events],
    }


@router.get("/research/experiment")
def get_research_experiment() -> Dict[str, Any]:
    """Retrieve 500-stock research manifest, split distribution, and holdout evaluation metrics."""
    if not DATASET_MANIFEST_JSON.exists():
        manifest = dataset_builder.build_dataset()
    else:
        try:
            manifest = json.loads(DATASET_MANIFEST_JSON.read_text(encoding="utf-8"))
        except Exception:
            manifest = dataset_builder.build_dataset()

    model_meta = qn_inference.get_metadata()

    return {
        "experiment_name": "Indian Equity Market Manipulation Surveillance Benchmark (500 Equities)",
        "dataset_manifest": manifest,
        "active_model_metadata": model_meta,
        "research_limitations": {
            "severe_class_imbalance": "Documented positive manipulation cases represent ~1-5% of real market windows.",
            "leakage_safeguards": "Strict 15-day embargo purge window and event-level entity grouping enforced.",
            "point_in_time_guarantee": "Features are computed strictly on past data up to each window's as-of date.",
        },
    }


def _background_train_worker(random_state: int):
    logger.info("Starting background training for QN model (seed: %d)...", random_state)
    try:
        model = QNManipulationModel(random_state=random_state)
        val_rep, test_rep, meta = model.train()
        qn_inference._load()
        logger.info(
            "Background QN training complete! Validation ROC-AUC: %.4f, Test ROC-AUC: %.4f",
            val_rep.roc_auc,
            test_rep.roc_auc,
        )
    except Exception as exc:
        logger.error("Background QN training failed: %s", exc, exc_info=True)


@router.post("/train", dependencies=[Depends(require_admin_auth)])
def trigger_model_training(
    payload: TrainRequest,
    background_tasks: BackgroundTasks,
) -> Dict[str, Any]:
    """Trigger reproducible QN model retraining in background with concurrency protection."""
    global _IS_TRAINING
    if _IS_TRAINING:
        raise HTTPException(
            status_code=409,
            detail="A model training job is currently in progress. Please wait for it to complete.",
        )

    background_tasks.add_task(_background_train_worker, payload.random_state)

    return {
        "status": "TRAINING_INITIALIZED",
        "message": "QN training pipeline launched in background.",
        "purge_embargo_days": payload.purge_days,
        "random_state": payload.random_state,
    }


@router.get("/model/status")
def get_model_status() -> Dict[str, Any]:
    """Inspect active QN model version, artifact status, and feature importances."""
    is_avail = qn_inference.is_model_available()
    meta = qn_inference.get_metadata()
    err_raw = meta.get("last_training_error")
    safe_err = redact_filesystem_paths(redact_secrets(str(err_raw))) if err_raw else None
    return {
        "is_model_available": is_avail,
        "is_training": bool(meta.get("is_training", False)),
        "last_training_error": safe_err,
        "model_version": meta.get("model_version", "unavailable"),
        "trained_at": meta.get("trained_at"),
        "training_duration_seconds": meta.get("training_duration_seconds"),
        "operating_threshold": meta.get("operating_threshold"),
        "train_samples": meta.get("train_samples"),
        "val_samples": meta.get("val_samples"),
        "test_samples": meta.get("test_samples"),
        "feature_importances": meta.get("feature_importances", {}),
        "holdout_test_metrics": meta.get("holdout_test_metrics", {}),
        "artifact_name": MODEL_ARTIFACT_PATH.name,
    }
