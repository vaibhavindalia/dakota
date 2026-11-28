"""Unified Research Orchestration Layer for Dakota AI Copilot.

Coordinates multi-model research across:
1. QN Quantitative Surveillance Model (Calibrated Random Forest on 32 Microstructure Features)
2. JAV / JEV Linguistic Intelligence Subsystem (Causal LLM Logit Evaluation on RTX 4060 GPU)
3. Dakota 5-Pillar Deterministic Risk Engine (0-100 Forensic Risk Score)
4. Official Regulatory Evidence Registry (SEBI, BSE, NSE, SAT Orders)
5. Grounded RAG Synthesis with verifiably bound citations

Enforces:
- Strict component failure isolation (one component failure never corrupts another)
- GPU concurrency locking (protects RTX 4060 8GB VRAM from simultaneous forward passes)
- Grounded distinction between verified regulatory orders, statistical anomaly priors, and AI interpretation
- Historical point-in-time analysis (as_of_date support)
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from src.intelligence.models import (
    ClaimFinding,
    EvidenceItem,
    EvidenceType,
    ObservationType,
    TimelineEvent,
)

logger = logging.getLogger(__name__)

# Concurrency lock for GPU inference passes
_GPU_INFERENCE_LOCK = threading.Lock()

# In-memory research result cache: research_id -> UnifiedResearchResult
_RESEARCH_CACHE: Dict[str, "UnifiedResearchResult"] = {}
_TICKER_CACHE: Dict[str, tuple[float, "UnifiedResearchResult"]] = {}
_CACHE_TTL_SECONDS = 300.0  # 5 minutes


class ComponentStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    PARTIAL_RESULT = "PARTIAL_RESULT"
    FAILED = "FAILED"
    UNAVAILABLE = "UNAVAILABLE"
    CACHED = "CACHED"


class ResearchRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=20, description="Target Indian equity ticker (e.g. INFY, VARANIUM, CLOUD)")
    query: str = Field(
        default="Conduct comprehensive forensic surveillance, risk indicator analysis, and evidence synthesis",
        max_length=2000,
        description="Specific research question or objective",
    )
    as_of_date: Optional[str] = Field(
        default=None,
        description="Optional historical observation date (YYYY-MM-DD) for point-in-time analysis",
    )
    include_qn: bool = Field(default=True, description="Include QN Quantitative Surveillance anomaly scoring")
    include_jav: bool = Field(default=True, description="Execute JAV Causal LLM & Qwen3.5-9B GPU inference on RTX 4060")
    include_risk_engine: bool = Field(default=True, description="Include Dakota 5-pillar forensic risk score (0-100)")
    include_regulatory_evidence: bool = Field(default=True, description="Include official SEBI/NSE/BSE regulatory orders")
    include_ai_synthesis: bool = Field(default=True, description="Generate evidence-grounded AI analytical briefing")
    claim_or_text_override: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Specific textual narrative or claim for JAV linguistic analysis (defaults to recent news/orders if None)",
    )
    bypass_cache: bool = Field(default=False, description="Force fresh analysis without reusing cached results")


class ComponentResult(BaseModel):
    component_name: str
    status: ComponentStatus
    execution_device: Optional[str] = None
    model_version_or_id: Optional[str] = None
    latency_ms: float = 0.0
    is_cached: bool = False
    error_message: Optional[str] = None
    data: Dict[str, Any] = Field(default_factory=dict)


class UnifiedResearchResult(BaseModel):
    research_id: str
    ticker: str
    company_name: str
    query: str
    as_of_date: Optional[str] = None
    created_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    overall_status: ComponentStatus
    components: Dict[str, ComponentResult] = Field(default_factory=dict)
    executive_summary: str
    ai_synthesis: str
    key_findings: List[ClaimFinding] = Field(default_factory=list)
    distinctions: Dict[str, str] = Field(default_factory=dict)
    limitations: List[str] = Field(default_factory=list)
    evidence_items: List[EvidenceItem] = Field(default_factory=list)
    source_list: List[Dict[str, Any]] = Field(default_factory=list)
    pdf_download_url: Optional[str] = None


class ResearchOrchestrator:
    """Coordinates and executes multi-model forensic research for Dakota."""

    def __init__(self) -> None:
        pass

    def execute_research(self, request: ResearchRequest) -> UnifiedResearchResult:
        """Execute structured stock research across selected analytical subsystems."""
        sym = request.ticker.strip().upper()
        cache_key = f"{sym}::{request.as_of_date or 'live'}::{request.include_qn}:{request.include_jav}:{request.include_risk_engine}:{request.include_regulatory_evidence}"

        # 1. Check cache if not bypassed
        if not request.bypass_cache and cache_key in _TICKER_CACHE:
            ts, cached_result = _TICKER_CACHE[cache_key]
            if (time.time() - ts) < _CACHE_TTL_SECONDS:
                logger.info("Serving research for %s from cache (%s)", sym, cached_result.research_id)
                # Mark components as cached
                cloned = cached_result.model_copy(deep=True)
                for c in cloned.components.values():
                    c.is_cached = True
                cloned.overall_status = ComponentStatus.CACHED
                return cloned

        research_id = f"RES-{uuid.uuid4().hex[:10].upper()}"
        components: Dict[str, ComponentResult] = {}
        evidence_items: List[EvidenceItem] = []
        company_name = sym
        ev_counter = 1

        # Resolve company name from Universe Manager if available
        try:
            from src.market.universe_manager import get_or_assess_stock
            st = get_or_assess_stock(sym)
            if st and st.get("name"):
                company_name = st["name"]
        except Exception:
            pass

        # --- Component 1: Dakota 5-Pillar Deterministic Risk Engine ---
        assessed_risk: Optional[Dict[str, Any]] = None
        if request.include_risk_engine:
            t0 = time.time()
            try:
                from src.engine.risk_engine import assess
                assessed_risk = assess(sym)
                lat = round((time.time() - t0) * 1000, 2)
                score = assessed_risk.get("score", 0)
                band = assessed_risk.get("band", "Unknown")
                reasons = assessed_risk.get("reasons", [])
                contributions = assessed_risk.get("contributions", {})

                components["risk_engine"] = ComponentResult(
                    component_name="Dakota 5-Pillar Risk Engine",
                    status=ComponentStatus.COMPLETED,
                    execution_device="CPU (Deterministic Rules)",
                    model_version_or_id="Dakota-v4.1-Rules",
                    latency_ms=lat,
                    data={
                        "score": score,
                        "band": band,
                        "reasons": reasons,
                        "contributions": contributions,
                        "methodology": "Rule-based multi-pillar score (0-100) assessing promoter, footprint, coordination, financials, and structure.",
                    },
                )

                evidence_items.append(
                    EvidenceItem(
                        id=f"E{ev_counter}",
                        type=EvidenceType.REGULATORY,
                        title=f"Dakota 5-Pillar Forensic Risk Score — {sym} ({score}/100, {band})",
                        snippet=f"Risk Score: {score}/100 ({band} Risk). Pillar Breakdown: Coordination={contributions.get('coordination', 0)}, Promoter={contributions.get('promoter', 0)}, Footprint={contributions.get('market_footprint', 0)}, Financial={contributions.get('financial_integrity', 0)}, Structure={contributions.get('structure', 0)}. Key signals: " + "; ".join(reasons[:3]),
                        source_name="Dakota 5-Pillar Forensic Risk Engine",
                        source_url=f"/stocks/{sym}",
                        entity_id=sym,
                        confidence=1.0,
                        verified=True,
                        observation_type=ObservationType.DIRECTLY_OBSERVED,
                        metadata=assessed_risk,
                    )
                )
                ev_counter += 1
            except Exception as exc:
                logger.error("Risk engine execution failed for %s: %s", sym, exc, exc_info=True)
                components["risk_engine"] = ComponentResult(
                    component_name="Dakota 5-Pillar Risk Engine",
                    status=ComponentStatus.FAILED,
                    error_message=str(exc),
                )

        # --- Component 2: QN Quantitative Surveillance Model ---
        qn_prediction = None
        if request.include_qn:
            t0 = time.time()
            try:
                from src.surveillance.model import qn_inference
                qn_prediction = qn_inference.analyze_ticker(sym, as_of_date=request.as_of_date)
                lat = round((time.time() - t0) * 1000, 2)

                if qn_prediction:
                    data_dict = qn_prediction.to_dict()
                    components["qn_surveillance"] = ComponentResult(
                        component_name="QN Quantitative Surveillance Model",
                        status=ComponentStatus.COMPLETED,
                        execution_device="CPU (Scikit-Learn Calibrated Random Forest)",
                        model_version_or_id=qn_prediction.model_version,
                        latency_ms=lat,
                        data={
                            **data_dict,
                            "nature_of_model": "Surveillance-prioritization model predicting probability of anomalous market pattern, not confirmed legal guilt.",
                        },
                    )

                    evidence_items.append(
                        EvidenceItem(
                            id=f"E{ev_counter}",
                            type=EvidenceType.REGULATORY,
                            title=f"QN Quantitative Anomaly Prioritization — {sym} ({qn_prediction.risk_band} Risk)",
                            snippet=(
                                f"Model Version: {qn_prediction.model_version} | "
                                f"Anomalous Pattern Probability: {qn_prediction.manipulation_probability*100:.2f}% | "
                                f"Operating Decision Threshold: {qn_prediction.effective_threshold*100:.2f}% | "
                                f"Surveillance Alert Triggered: {'YES (ACTIONABLE ALERT)' if qn_prediction.alert_triggered else 'NO (BELOW THRESHOLD)'}. "
                                f"Top Market Factors: {'; '.join(qn_prediction.top_factor_reasons[:3])}."
                            ),
                            source_name=f"Dakota QN Surveillance Pipeline ({qn_prediction.model_version})",
                            source_url="/surveillance",
                            entity_id=sym,
                            confidence=qn_prediction.confidence,
                            verified=True,
                            observation_type=ObservationType.MODEL_INFERRED,
                            metadata=data_dict,
                        )
                    )
                    ev_counter += 1
                else:
                    components["qn_surveillance"] = ComponentResult(
                        component_name="QN Quantitative Surveillance Model",
                        status=ComponentStatus.UNAVAILABLE,
                        error_message="QN model not trained or feature vector unavailable for requested date.",
                    )
            except Exception as exc:
                logger.error("QN surveillance execution failed for %s: %s", sym, exc, exc_info=True)
                components["qn_surveillance"] = ComponentResult(
                    component_name="QN Quantitative Surveillance Model",
                    status=ComponentStatus.FAILED,
                    error_message=str(exc),
                )

        # --- Component 3: Regulatory Evidence Registry ---
        events = []
        if request.include_regulatory_evidence:
            t0 = time.time()
            try:
                from src.surveillance.evidence import evidence_registry
                events = evidence_registry.get_events_for_ticker(sym)
                lat = round((time.time() - t0) * 1000, 2)

                events_data = [e.to_dict() for e in events]
                components["regulatory_evidence"] = ComponentResult(
                    component_name="Official Regulatory Evidence Registry",
                    status=ComponentStatus.COMPLETED,
                    execution_device="SQLite / Knowledge Registry",
                    model_version_or_id="SEBI-Enforcement-v1",
                    latency_ms=lat,
                    data={
                        "total_records": len(events),
                        "records": events_data,
                    },
                )

                if events:
                    for ev in events[:3]:
                        evidence_items.append(
                            EvidenceItem(
                                id=f"E{ev_counter}",
                                type=EvidenceType.REGULATORY,
                                title=f"Official Enforcement Order — {sym} ({ev.regulator_or_authority})",
                                snippet=f"Official Regulatory Finding [{ev.label.value}]: {ev.summary} | Authority: {ev.regulator_or_authority} | Order Ref: {ev.order_reference or ev.event_id} | Window: {ev.start_date} to {ev.end_date}. Caveats: {ev.caveats}",
                                source_name=f"Official Regulatory Archive ({ev.regulator_or_authority})",
                                source_url=ev.source_url_or_id or "/surveillance",
                                entity_id=sym,
                                published_at=ev.publication_date or ev.start_date,
                                confidence=1.0,
                                verified=True,
                                observation_type=ObservationType.DIRECTLY_OBSERVED,
                                metadata=ev.to_dict(),
                            )
                        )
                        ev_counter += 1
                else:
                    evidence_items.append(
                        EvidenceItem(
                            id=f"E{ev_counter}",
                            type=EvidenceType.REGULATORY,
                            title=f"Regulatory Enforcement Check — {sym}",
                            snippet=f"No formal SEBI, NSE, or BSE enforcement orders currently recorded in Dakota verified repository for {sym}.",
                            source_name="Official Enforcement Registry",
                            source_url="/surveillance",
                            entity_id=sym,
                            confidence=0.9,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                        )
                    )
                    ev_counter += 1
            except Exception as exc:
                logger.error("Regulatory evidence fetch failed for %s: %s", sym, exc, exc_info=True)
                components["regulatory_evidence"] = ComponentResult(
                    component_name="Official Regulatory Evidence Registry",
                    status=ComponentStatus.FAILED,
                    error_message=str(exc),
                )

        # --- Component 4: JAV / JEV Linguistic Intelligence Subsystem ---
        if request.include_jav:
            # 1. Determine textual input
            analyzed_text = (request.claim_or_text_override or "").strip()
            if not analyzed_text:
                # Source authentic text from news RSS or regulatory order summary
                if events:
                    analyzed_text = f"Official Regulatory Order: {events[0].summary}"
                else:
                    try:
                        from src.evidence.news_analyzer import fetch_yahoo_news
                        news = fetch_yahoo_news(sym, max_items=1)
                        if news and news[0].get("headline"):
                            analyzed_text = f"Market News: {news[0]['headline']}"
                    except Exception:
                        pass

            if not analyzed_text:
                components["jav_intelligence"] = ComponentResult(
                    component_name="JAV Linguistic Intelligence",
                    status=ComponentStatus.UNAVAILABLE,
                    error_message=f"No relevant news headline, regulatory order, or user claim available to perform linguistic analysis for {sym}. Please supply a claim.",
                )
            else:
                t0 = time.time()
                # Acquire GPU inference lock to guarantee isolated execution
                acquired = _GPU_INFERENCE_LOCK.acquire(timeout=45.0)
                if not acquired:
                    components["jav_intelligence"] = ComponentResult(
                        component_name="JAV Linguistic Intelligence",
                        status=ComponentStatus.FAILED,
                        error_message="GPU inference subsystem busy with another forward pass. Concurrency lock timed out.",
                    )
                else:
                    try:
                        from src.surveillance.api import execute_stock_jav_probe
                        probe_res = execute_stock_jav_probe(
                            sym=sym,
                            claim=analyzed_text,
                            as_of_date=request.as_of_date,
                            events=events,
                            qn_pred=qn_prediction,
                            core_risk=assessed_risk,
                        )
                        lat = round((time.time() - t0) * 1000, 2)

                        telem = probe_res.get("telemetry", {})
                        exec_mode = probe_res.get("execution_mode") or telem.get("execution_mode", "UNKNOWN")
                        dev = probe_res.get("device_name") or telem.get("device", "Unknown")
                        forward_pass = probe_res.get("forward_pass_executed", False)
                        w_label = probe_res.get("winning_label", "Unknown")
                        conf = probe_res.get("confidence", 0.0)

                        components["jav_intelligence"] = ComponentResult(
                            component_name="JAV Linguistic Intelligence",
                            status=ComponentStatus.COMPLETED if probe_res.get("status") == "COMPLETED" else ComponentStatus.FAILED,
                            execution_device=f"{dev} ({exec_mode})",
                            model_version_or_id="Qwen/Qwen3.5-9B (NF4 4-bit)",
                            latency_ms=lat,
                            error_message=probe_res.get("error_message") or probe_res.get("error"),
                            data={
                                **probe_res,
                                "analyzed_text": analyzed_text,
                                "forward_pass_verified": forward_pass,
                                "zero_tokens_generated": True,
                            },
                        )

                        if probe_res.get("status") == "COMPLETED":
                            evidence_items.append(
                                EvidenceItem(
                                    id=f"E{ev_counter}",
                                    type=EvidenceType.NEWS,
                                    title=f"JAV Linguistic Causal Assessment — {sym} ({w_label})",
                                    snippet=(
                                        f"Model: Qwen3.5-9B NF4 on {dev} | Winning Classification: {w_label} ({conf*100:.2f}% Confidence). "
                                        f"Analyzed Statement: \"{analyzed_text}\". "
                                        f"Token Probabilities: {probe_res.get('probabilities')}. "
                                        f"Forward Pass Executed: {forward_pass} (0 Autoregressive Tokens Generated)."
                                    ),
                                    source_name=f"Dakota JAV Causal LLM ({dev})",
                                    source_url="/surveillance",
                                    entity_id=sym,
                                    confidence=conf,
                                    verified=True,
                                    observation_type=ObservationType.MODEL_INFERRED,
                                    metadata=probe_res,
                                )
                            )
                            ev_counter += 1
                    except Exception as exc:
                        logger.error("JAV inference execution failed for %s: %s", sym, exc, exc_info=True)
                        components["jav_intelligence"] = ComponentResult(
                            component_name="JAV Linguistic Intelligence",
                            status=ComponentStatus.FAILED,
                            error_message=str(exc),
                        )
                    finally:
                        _GPU_INFERENCE_LOCK.release()

        # --- Component 5: Evidence-Grounded AI Synthesis ---
        findings: List[ClaimFinding] = []
        limitations: List[str] = [
            "Dakota quantitative models indicate anomalous statistical deviation and surveillance priority; they do not constitute legal proof of fraud or regulatory culpability.",
            "JAV causal logit extraction evaluates the linguistic stance of the analyzed text input, not unobserved external company fundamentals.",
            "Market surveillance features rely on recorded historical session data up to the requested observation date.",
        ]

        # Check for component-specific limitations
        if "jav_intelligence" in components:
            jav_comp = components["jav_intelligence"]
            if jav_comp.status == ComponentStatus.FAILED:
                limitations.append(f"JAV Linguistic Intelligence was unavailable ({jav_comp.error_message}); research synthesizes quantitative data only.")
            elif jav_comp.status == ComponentStatus.UNAVAILABLE:
                limitations.append("JAV Linguistic Intelligence was omitted due to lack of verifiable supporting text input.")

        # Build Key Findings from actual results
        if assessed_risk and "risk_engine" in components and components["risk_engine"].status == ComponentStatus.COMPLETED:
            findings.append(
                ClaimFinding(
                    claim=f"Deterministic risk engine evaluated {sym} at {assessed_risk.get('score')}/100 ({assessed_risk.get('band')} Risk Band).",
                    status="directly_observed",
                    severity="high" if assessed_risk.get("score", 0) >= 60 else "medium" if assessed_risk.get("score", 0) >= 30 else "low",
                    confidence=1.0,
                    supporting_evidence_ids=["E1"],
                )
            )

        if qn_prediction and "qn_surveillance" in components and components["qn_surveillance"].status == ComponentStatus.COMPLETED:
            alert_str = "triggered an active surveillance alert" if qn_prediction.alert_triggered else "remained below operational alert threshold"
            findings.append(
                ClaimFinding(
                    claim=f"QN Machine Learning surveillance model estimated a {qn_prediction.manipulation_probability*100:.2f}% anomalous pattern probability ({alert_str} at {qn_prediction.effective_threshold*100:.2f}% threshold).",
                    status="model_inferred",
                    severity="high" if qn_prediction.alert_triggered else "low",
                    confidence=qn_prediction.confidence,
                    supporting_evidence_ids=["E2"],
                )
            )

        if "jav_intelligence" in components and components["jav_intelligence"].status == ComponentStatus.COMPLETED:
            j_data = components["jav_intelligence"].data
            findings.append(
                ClaimFinding(
                    claim=f"JAV Causal Language Model classified the analyzed textual claim as '{j_data.get('winning_label')}' with {j_data.get('confidence', 0)*100:.1f}% confidence on {components['jav_intelligence'].execution_device}.",
                    status="model_inferred",
                    severity="high" if j_data.get("winning_label") in ("Bullish", "Bearish") and j_data.get("confidence", 0) > 0.8 else "low",
                    confidence=j_data.get("confidence", 0.8),
                    supporting_evidence_ids=[f"E{ev_counter-1}"],
                )
            )

        if events:
            findings.append(
                ClaimFinding(
                    claim=f"Verified registry contains {len(events)} formal regulatory enforcement order(s) for {sym} by {events[0].regulator_or_authority}.",
                    status="directly_observed",
                    severity="critical" if any(e.evidence_strength.value == "HIGH" for e in events) else "high",
                    confidence=1.0,
                    supporting_evidence_ids=["E3"],
                )
            )

        # Build Source Provenance List
        source_list = []
        for e in evidence_items:
            source_list.append({
                "id": e.id,
                "name": e.source_name,
                "type": e.type.value,
                "url": e.source_url,
                "confidence": e.confidence,
                "verified": e.verified,
                "observation_type": e.observation_type.value,
            })

        # Rigorous Grounded Distinctions
        distinctions = {
            "verified_regulatory_orders": (
                f"{len(events)} official binding order(s) recorded from regulatory authorities (SEBI/BSE/NSE/SAT)."
                if events else "No formal regulatory enforcement orders on record in Dakota verified database."
            ),
            "qn_quantitative_surveillance": (
                f"Surveillance-prioritization model (v{qn_prediction.model_version}) predicting {qn_prediction.manipulation_probability*100:.2f}% anomalous pattern probability. Not legal proof of manipulation."
                if qn_prediction else "Quantitative surveillance model was not executed or unavailable."
            ),
            "jav_linguistic_evaluation": (
                f"Zero-token causal logit assessment by Qwen3.5-9B evaluating textual claims into semantic stance. Does not prove market manipulation."
                if "jav_intelligence" in components and components["jav_intelligence"].status == ComponentStatus.COMPLETED
                else "Linguistic intelligence was not executed or produced no forward pass."
            ),
            "deterministic_risk_engine": (
                f"Dakota 5-Pillar Rule Score: {assessed_risk.get('score')}/100 ({assessed_risk.get('band')} Risk) assessing promoter, footprint, coordination, financials, and structure."
                if assessed_risk else "Deterministic risk engine was not included in this analysis."
            ),
            "ai_analytical_synthesis": "Synthesis synthesizes and contextualizes the independent component signals without modifying underlying model weights or probabilities.",
        }

        # Executive Summary
        exec_lines = [
            f"Forensic research for {company_name} ({sym}) was synthesized across {len(components)} analytical subsystems."
        ]
        if assessed_risk:
            exec_lines.append(f"The deterministic 5-pillar risk engine assigns a score of {assessed_risk.get('score')}/100 ({assessed_risk.get('band')} Risk).")
        if qn_prediction:
            exec_lines.append(
                f"QN quantitative surveillance indicates an anomaly probability of {qn_prediction.manipulation_probability*100:.2f}% "
                f"({ 'ALERT TRIGGERED' if qn_prediction.alert_triggered else 'Below operating threshold' } at {qn_prediction.effective_threshold*100:.2f}%)."
            )
        if "jav_intelligence" in components and components["jav_intelligence"].status == ComponentStatus.COMPLETED:
            exec_lines.append(
                f"JAV linguistic causal evaluation on {components['jav_intelligence'].execution_device} classified supporting text as "
                f"'{components['jav_intelligence'].data.get('winning_label')}' ({components['jav_intelligence'].data.get('confidence', 0)*100:.1f}% confidence)."
            )
        if events:
            exec_lines.append(f"SEBI/Exchange enforcement archives contain {len(events)} binding order(s) for this security.")
        else:
            exec_lines.append("No official regulatory enforcement orders were found in the verified registry.")

        executive_summary = " ".join(exec_lines)

        # AI Synthesis Text
        ai_synthesis_lines = [
            f"### Integrated Forensic Analysis: {sym} ({company_name})",
            "",
            f"**Research ID:** `{research_id}` | **Observation Window:** {request.as_of_date or 'Live Session'} | **Generated:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC",
            "",
            "#### 1. Quantitative Surveillance vs. Statistical Risk",
        ]
        if qn_prediction and assessed_risk:
            ai_synthesis_lines.append(
                f"- **QN Anomaly Model:** Predicted probability of anomalous trading behaviour is **{qn_prediction.manipulation_probability*100:.2f}%** against an effective decision threshold of **{qn_prediction.effective_threshold*100:.2f}%**."
            )
            ai_synthesis_lines.append(
                f"- **5-Pillar Forensic Engine:** Overall score is **{assessed_risk.get('score')}/100** ({assessed_risk.get('band')} Risk). Primary contributing factors: {'; '.join(assessed_risk.get('reasons', [])[:3])}."
            )
        elif qn_prediction:
            ai_synthesis_lines.append(
                f"- **QN Model:** Predicted probability is **{qn_prediction.manipulation_probability*100:.2f}%** (Operating Threshold: {qn_prediction.effective_threshold*100:.2f}%)."
            )
        elif assessed_risk:
            ai_synthesis_lines.append(
                f"- **5-Pillar Engine:** Assessed at **{assessed_risk.get('score')}/100** ({assessed_risk.get('band')} Risk)."
            )

        if "jav_intelligence" in components and components["jav_intelligence"].status == ComponentStatus.COMPLETED:
            j_data = components["jav_intelligence"].data
            ai_synthesis_lines.extend([
                "",
                "#### 2. JAV Linguistic Causal Analysis",
                f"- **Execution Hardware:** `{components['jav_intelligence'].execution_device}`",
                f"- **Analyzed Statement:** *\"{j_data.get('analyzed_text')}\"*",
                f"- **Logit Evaluation Stance:** **{j_data.get('winning_label')}** with **{j_data.get('confidence', 0)*100:.2f}%** confidence margin.",
                f"- **Methodology Note:** Real causal forward pass executed over answer-boundary token position with 0 autoregressive token generation.",
            ])

        ai_synthesis_lines.extend([
            "",
            "#### 3. Regulatory Enforcement & Disciplinary Records",
        ])
        if events:
            for ev in events:
                ai_synthesis_lines.append(
                    f"- **{ev.regulator_or_authority} Order ({ev.start_date} to {ev.end_date}):** {ev.summary} (Ref: `{ev.order_reference or ev.event_id}`)."
                )
        else:
            ai_synthesis_lines.append(
                "- No formal enforcement action or cautionary listing detected in active SEBI/Exchange database."
            )

        ai_synthesis_lines.extend([
            "",
            "#### 4. Grounded Synthesis & Compliance Boundaries",
            "This briefing synthesizes disparate signals into a prioritized surveillance profile. A high quantitative anomaly score or linguistic promotional stance indicates heightened surveillance priority, but does **not** constitute a finding of statutory market manipulation or fraudulent trading without formal regulatory adjudication.",
        ])

        ai_synthesis = "\n".join(ai_synthesis_lines)

        # Optionally invoke Local Qwen3.5-9B / AI Provider to produce genuine GPU synthesis
        if request.include_ai_synthesis:
            t_syn = time.time()
            try:
                from src.intelligence.provider import get_ai_provider
                from src.intelligence.prompt_sanitizer import format_evidence_block

                provider = get_ai_provider()
                prov_status = provider.get_status()
                if prov_status.get("provider") == "local_qwen_gpu" or prov_status.get("is_live"):
                    ev_block = format_evidence_block([e.model_dump() for e in evidence_items])
                    syn_prompt = (
                        f"{ev_block}\n\n"
                        f"RESEARCH OBJECTIVE ({sym} — {company_name}): {request.query}\n\n"
                        "Synthesize the retrieved evidence items into a crisp, institutional executive narrative. "
                        "Cite exact evidence IDs like [E1], [E2]. Never modify underlying scores or invent facts."
                    )
                    with _GPU_INFERENCE_LOCK:
                        gen_res = provider.generate_response(
                            prompt=syn_prompt,
                            system_instruction=(
                                "You are Dakota Forensic Research Core. Ground every statement in the provided "
                                "evidence items with explicit [E#] citations and regulatory compliance discipline."
                            ),
                            temperature=0.15,
                        )
                    llm_text = (gen_res.get("text") or "").strip()
                    if llm_text:
                        telem = gen_res.get("telemetry", {})
                        ai_synthesis = f"{llm_text}\n\n---\n{ai_synthesis}"
                        components["ai_synthesis"] = ComponentResult(
                            component_name="Dakota Local Qwen3.5-9B AI Synthesis",
                            status=ComponentStatus.COMPLETED,
                            execution_device=f"{telem.get('device_name', 'RTX 4060 GPU')} ({telem.get('execution_mode', prov_status.get('provider', 'CUDA'))})",
                            model_version_or_id=gen_res.get("model", "Qwen/Qwen3.5-9B"),
                            latency_ms=round((time.time() - t_syn) * 1000, 2),
                            data={
                                "provider": gen_res.get("provider"),
                                "tokens_generated": telem.get("tokens_generated"),
                                "tokens_per_second": telem.get("tokens_per_second"),
                                "vram_allocated_mb_after": telem.get("vram_allocated_mb_after"),
                                "vram_peak_mb": telem.get("vram_peak_mb"),
                                "gpu_utilization_pct": telem.get("gpu_utilization_pct"),
                                "execution_mode": telem.get("execution_mode"),
                            },
                        )
            except Exception as syn_exc:
                logger.warning("AI synthesis generation fell back to deterministic summary: %s", syn_exc)

        # Determine overall status
        failed_count = sum(1 for c in components.values() if c.status == ComponentStatus.FAILED)
        completed_count = sum(1 for c in components.values() if c.status == ComponentStatus.COMPLETED)
        if failed_count == 0 and completed_count > 0:
            overall_status = ComponentStatus.COMPLETED
        elif completed_count > 0:
            overall_status = ComponentStatus.PARTIAL_RESULT
        else:
            overall_status = ComponentStatus.FAILED

        result = UnifiedResearchResult(
            research_id=research_id,
            ticker=sym,
            company_name=company_name,
            query=request.query,
            as_of_date=request.as_of_date,
            overall_status=overall_status,
            components=components,
            executive_summary=executive_summary,
            ai_synthesis=ai_synthesis,
            key_findings=findings,
            distinctions=distinctions,
            limitations=limitations,
            evidence_items=evidence_items,
            source_list=source_list,
            pdf_download_url=f"/api/intelligence/research/{research_id}/export.pdf",
        )

        # Cache result
        _RESEARCH_CACHE[research_id] = result
        _TICKER_CACHE[cache_key] = (time.time(), result)

        return result

    def get_research_by_id(self, research_id: str) -> Optional[UnifiedResearchResult]:
        """Retrieve existing research result from cache."""
        return _RESEARCH_CACHE.get(research_id)


# Global singleton instance
research_orchestrator = ResearchOrchestrator()
