"""FastAPI Router for JEV Financial Intelligence Subsystem.

Exposes endpoints for:
1. POST /api/intelligence/jev/classify — Logit-based structured classification
2. POST /api/intelligence/jev/analyze — Citation-grounded factual analysis
3. GET /api/intelligence/jev/benchmark — Walk-forward comparative benchmark results
4. GET /api/intelligence/jev/models — Model hardware profile and adapter status
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from src.security.auth import require_api_auth
from src.security.redaction import safe_error_detail
from src.security.validation import validate_ticker

from .adapters.base import BaseClassifierAdapter
from .adapters.mock_adapter import MockClassifierAdapter
from .tasks.sentiment import SentimentDivergenceTask
from .analysis_layer import EvidenceGroundedAnalyzer, FactualAnalysisReport
from .schemas import PredictionResult

if TYPE_CHECKING:
    from .evaluation.benchmark import BenchmarkReport

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/intelligence/jev",
    tags=["JEV Intelligence"],
    dependencies=[Depends(require_api_auth)],
)

# Global adapter instance (defaults to deterministic Mock adapter for zero-weight safety)
_ACTIVE_ADAPTER: BaseClassifierAdapter = MockClassifierAdapter(
    model_id="mock-qwen2.5-7b-instruct",
    preset_logits={
        "sentiment_divergence": {
            "A": 0.5,
            "B": 1.2,
            "C": 1.8,
            "D": 4.6,
            "E": 2.1,
            "F": 0.1,
        }
    }
)
_TASK = SentimentDivergenceTask()
_ANALYZER = EvidenceGroundedAnalyzer()
_CACHED_BENCHMARK: Optional[BenchmarkReport] = None


def get_active_adapter() -> BaseClassifierAdapter:
    global _ACTIVE_ADAPTER
    # Use mock ONLY when explicitly requested via DAKOTA_USE_MOCK=1 or DAKOTA_USE_JEV=0
    use_mock = (
        os.environ.get("DAKOTA_USE_MOCK", "0").strip().lower() in ("1", "true", "yes", "on")
        or os.environ.get("DAKOTA_USE_JEV", "1").strip().lower() in ("0", "false", "no", "off")
    )
    if not use_mock:
        if isinstance(_ACTIVE_ADAPTER, MockClassifierAdapter):
            try:
                from .adapters.official_jev_adapter import OfficialSimpleJEVAdapter
                _ACTIVE_ADAPTER = OfficialSimpleJEVAdapter()
            except Exception as e:
                logger.warning("Could not activate OfficialSimpleJEVAdapter: %s", e)
    else:
        if not isinstance(_ACTIVE_ADAPTER, MockClassifierAdapter):
            _ACTIVE_ADAPTER = MockClassifierAdapter(model_id="mock-qwen2.5-7b-instruct")
    return _ACTIVE_ADAPTER



def set_active_adapter(adapter: BaseClassifierAdapter) -> None:
    global _ACTIVE_ADAPTER
    _ACTIVE_ADAPTER = adapter


class ClassifyRequest(BaseModel):
    ticker: Optional[str] = Field(default="CDSL", description="NSE/BSE scrip symbol")
    claim: Optional[str] = Field(
        default="CDSL target ₹1,500 by Friday! Guaranteed returns, join VIP channel.",
        description="Market tip, promotional message, or claim to evaluate"
    )
    sample: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional full market evidence state (price, volume, delivery, technicals, news, social)"
    )


class ModelProfileResponse(BaseModel):
    active_model_id: str
    backend: str
    device: str
    cuda_available: bool
    torch_version: str
    ram_total_gb: Optional[float] = None
    devices: List[Dict[str, Any]] = Field(default_factory=list)
    supported_tasks: List[str] = Field(default_factory=list)


@router.get("/models", response_model=ModelProfileResponse)
def get_model_profile() -> ModelProfileResponse:
    """Return compute profile, active adapter, and supported financial intelligence tasks."""
    adapter = get_active_adapter()
    info = adapter.get_model_info()

    cuda_avail = False
    torch_ver = "unavailable"
    devices = []
    try:
        import torch
        torch_ver = torch.__version__
        cuda_avail = torch.cuda.is_available()
        if cuda_avail:
            for i in range(torch.cuda.device_count()):
                props = torch.cuda.get_device_properties(i)
                devices.append({
                    "id": i,
                    "name": props.name,
                    "total_vram_mb": round(props.total_memory / (1024 * 1024), 2),
                })
    except ImportError:
        pass

    ram_gb = None
    try:
        import psutil
        ram_gb = round(psutil.virtual_memory().total / (1024**3), 2)
    except ImportError:
        pass

    return ModelProfileResponse(
        active_model_id=adapter.model_id,
        backend=info.get("backend", "unknown"),
        device=info.get("device", "cpu"),
        cuda_available=cuda_avail,
        torch_version=torch_ver,
        ram_total_gb=ram_gb,
        devices=devices,
        supported_tasks=["sentiment_divergence", "manipulation_risk", "market_events"],
    )


from .telemetry import InferenceExecutionRecord, jev_telemetry


@router.get("/diagnostics", response_model=Dict[str, Any])
def get_jev_diagnostics() -> Dict[str, Any]:
    """Retrieve non-secret runtime GPU, VRAM, PID, and inference diagnostics."""
    adapter = get_active_adapter()
    return jev_telemetry.get_diagnostics(adapter)


@router.get("/history", response_model=Dict[str, Any])
def get_jev_inference_history(limit: int = Query(default=10, ge=1, le=50)) -> Dict[str, Any]:
    """Retrieve ring-buffer of recent JAV/JEV inference executions."""
    records = jev_telemetry.get_history()
    recent = list(records)[-limit:]
    recent.reverse()
    formatted = []
    for r in recent:
        dump = r.model_dump()
        dump["correlation_id"] = r.request_id
        dump["duration_ms"] = r.latency_ms
        dump["start_timestamp"] = r.start_time
        dump["device_name"] = r.execution_device
        dump["device"] = r.execution_device
        dump["status"] = r.execution_mode
        dump["adapter_name"] = r.model_id
        formatted.append(dump)
    return {
        "history": formatted,
        "total_recorded": len(records),
    }


def _build_real_telemetry_sample(clean_ticker: str, claim: str | None) -> Dict[str, Any]:
    """Hydrate JEV sample payload strictly from verified real market, technical, and risk data."""
    latest_px: float | None = None
    change_pct: float | None = None
    volume: int | None = None
    delivery_pct: float | None = None
    trend_vs_ema20 = "unavailable"
    market_source = "market_data_unavailable"

    try:
        import pandas as pd
        from src.ingest.market_data import load_ohlcv
        from src.market.technical_analyzer import analyze_technicals

        df = load_ohlcv(clean_ticker, start="2023-01-01", allow_synthetic=False, include_live_session=False)
        if df is not None and not df.empty:
            closes = df["close"].dropna()
            if not closes.empty:
                latest_px = round(float(closes.iloc[-1]), 2)
                if len(closes) >= 2 and float(closes.iloc[-2]) > 0:
                    change_pct = round(((float(closes.iloc[-1]) - float(closes.iloc[-2])) / float(closes.iloc[-2])) * 100.0, 2)
            if "volume" in df.columns and pd.notna(df["volume"].iloc[-1]):
                volume = int(df["volume"].iloc[-1])
            if "delivery_pct" in df.columns and pd.notna(df["delivery_pct"].iloc[-1]):
                delivery_pct = round(float(df["delivery_pct"].iloc[-1]), 2)
            if "source" in df.columns and pd.notna(df["source"].iloc[0]):
                market_source = str(df["source"].iloc[0])
            tech = analyze_technicals(df, clean_ticker)
            if tech.get("status") == "ok":
                v_str = str(tech.get("verdict", "")).upper()
                trend_vs_ema20 = "bullish" if "BUY" in v_str else ("bearish" if "SELL" in v_str else "neutral")
    except Exception:
        pass

    risk_score: float | None = None
    risk_band = "Unavailable"
    try:
        from src.engine.risk_engine import assess
        r = assess(clean_ticker)
        risk_score = r.get("score")
        risk_band = r.get("band", "Unavailable")
    except Exception:
        pass

    events = []
    try:
        from src.surveillance.evidence import evidence_registry
        events = evidence_registry.get_events_for_ticker(clean_ticker)
    except Exception:
        pass

    return {
        "ticker": clean_ticker,
        "as_of": datetime.now(timezone.utc).isoformat(),
        "latest_price": latest_px,
        "change_pct": change_pct,
        "volume": volume,
        "delivery_pct": delivery_pct,
        "market_source": market_source,
        "technicals": {"trend_vs_ema20": trend_vs_ema20},
        "risk_score": risk_score,
        "risk_band": risk_band,
        "is_surveillance": bool(events),
        "news_headlines": [e.summary for e in events] if events else [],
        "social_signals": [claim] if claim else [],
        "evidence_ids": [e.event_id for e in events] if events else [],
    }


@router.post("/classify", response_model=Dict[str, Any])
def classify_financial_context(payload: ClassifyRequest) -> Dict[str, Any]:
    """Execute logit-based JEV classification on financial claim and real telemetry."""
    try:
        clean_ticker = validate_ticker(payload.ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    adapter = get_active_adapter()
    info = adapter.get_model_info()

    sample_data = payload.sample or _build_real_telemetry_sample(clean_ticker, payload.claim)

    vram_before = None
    cuda_avail = False
    try:
        import torch
        cuda_avail = torch.cuda.is_available()
        if cuda_avail:
            vram_before = round(torch.cuda.memory_allocated() / (1024 * 1024), 2)
    except Exception:
        pass

    import time
    t0 = time.perf_counter()
    start_iso = datetime.now(timezone.utc).isoformat()

    try:
        result: PredictionResult = _TASK.classify(adapter, sample_data)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        comp_iso = datetime.now(timezone.utc).isoformat()

        vram_after = None
        try:
            import torch
            if torch.cuda.is_available():
                vram_after = round(torch.cuda.memory_allocated() / (1024 * 1024), 2)
        except Exception:
            pass

        is_loaded = getattr(adapter, "is_loaded", lambda: False)()
        backend = info.get("backend", "unknown")
        if "mock" in backend.lower():
            mode = "MOCK"
            forward_pass = False
        elif cuda_avail and is_loaded:
            mode = "CUDA"
            forward_pass = True
        elif is_loaded:
            mode = "CPU"
            forward_pass = True
        else:
            mode = "HEURISTIC"
            forward_pass = False

        rec = InferenceExecutionRecord(
            request_id=f"jev_{int(time.time()*1000)}",
            ticker=payload.ticker,
            task_name=result.task_name,
            model_id=adapter.model_id,
            execution_device=info.get("device", "CPU"),
            execution_mode=mode,
            forward_pass_executed=forward_pass,
            process_id=os.getpid(),
            start_time=start_iso,
            completion_time=comp_iso,
            latency_ms=latency_ms,
            vram_allocated_mb_before=vram_before,
            vram_allocated_mb_after=vram_after,
            winning_label=result.predicted_label,
            confidence=result.confidence,
            margin=result.margin,
            raw_logits=result.raw_logits,
            zero_generated_tokens=True,
        )
        jev_telemetry.record(rec)

        res_dict = result.model_dump()
        res_dict["execution_mode"] = mode
        res_dict["forward_pass_executed"] = forward_pass
        res_dict["confidence_score"] = result.confidence
        res_dict["execution_latency_ms"] = latency_ms
        res_dict["device_name"] = info.get("device", "CPU")
        res_dict["process_id"] = os.getpid()
        res_dict["vram_allocated_mb_after"] = vram_after
        res_dict["telemetry"] = rec.model_dump()
        return res_dict

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(e, "JEV classification failed", context="jev_classify"),
        )


@router.post("/analyze", response_model=Dict[str, Any])
def analyze_financial_context(payload: ClassifyRequest) -> Dict[str, Any]:
    """Run JEV classification and synthesize evidence-grounded factual analysis with citations."""
    try:
        clean_ticker = validate_ticker(payload.ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    adapter = get_active_adapter()

    sample_data = payload.sample or _build_real_telemetry_sample(clean_ticker, payload.claim)

    try:
        prediction = _TASK.classify(adapter, sample_data)
        report: FactualAnalysisReport = _ANALYZER.analyze(prediction, sample_data)
        return {
            "prediction": prediction.model_dump(),
            "analysis": report.model_dump(),
        }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=safe_error_detail(e, "Evidence-grounded analysis failed", context="jev_analyze"),
        )


@router.get("/benchmark", response_model=Dict[str, Any])
def get_benchmark_results(
    refresh: bool = Query(default=False, description="Force re-computation of walk-forward benchmark"),
    n_splits: int = Query(default=2, ge=1, le=5),
    purge_hours: float = Query(default=24.0, ge=0.0),
) -> Dict[str, Any]:
    """Retrieve or execute walk-forward benchmark comparing JEV against baselines and frontier reference."""
    global _CACHED_BENCHMARK
    adapter = get_active_adapter()

    if _CACHED_BENCHMARK is None or refresh:
        from .dataset import get_curated_indian_equity_dataset
        from .evaluation.benchmark import BenchmarkRunner

        dataset = get_curated_indian_equity_dataset()
        runner = BenchmarkRunner(
            samples=dataset,
            n_splits=n_splits,
            purge_window_hours=purge_hours,
        )
        _CACHED_BENCHMARK = runner.run(adapter)

    return {
        "report": _CACHED_BENCHMARK.model_dump(),
        "markdown_table": _CACHED_BENCHMARK.to_markdown_table(),
    }
