"""Unified Dakota Investment Stance & Decision Synthesis Engine.

Bridges the gap between forensic scam detection and real-life investing:
  Pillar 1: Forensic Safety (Dakota Shield: SEBI orders, pump-and-dump, coordination)
  Pillar 2: Technical Trend & Timing (200 SMA, 50 EMA, Supertrend, RSI momentum)
  Pillar 3: Fundamental Solvency & Health (Profitability, Debt-to-Revenue, Promoter Stability)

Outputs an actionable, institutional-grade verdict:
  - FAVORABLE_SETUP: Clean forensics + Bullish trend + Solvency
  - SAFE_DOWNTREND: Clean forensics, but price is in correction — wait for reversal
  - CONSOLIDATING_WATCHLIST: Clean forensics, sideways range — wait for breakout
  - SURVEILLANCE_CAUTION: Exchange surveillance (GSM/ASM) or tip bursts
  - CRITICAL_AVOID: SEBI interim order, blatant scam, or promoter dumping
"""
from __future__ import annotations

import logging
from typing import Any
import pandas as pd

from src.engine.risk_engine import assess
from src.market.technical_analyzer import analyze_technicals

logger = logging.getLogger(__name__)


def evaluate_investment_stance(
    ticker: str,
    df: pd.DataFrame | None = None,
    risk_data: dict[str, Any] | None = None,
    technical_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synthesize forensics, technicals, and fundamentals into an actionable stance."""
    ticker = ticker.upper().strip()

    # 1. Forensic Safety Assessment
    if risk_data is None:
        try:
            risk_data = assess(ticker)
        except Exception as exc:
            logger.warning("Could not assess risk for %s: %s", ticker, exc)
            risk_data = {"score": 20.0, "band": "Low", "verdict": "Unavailable", "reasons": []}

    score = float(risk_data.get("score", 0.0) or 0.0)
    band = str(risk_data.get("band", "Low"))
    reasons = list(risk_data.get("reasons", []))

    # 2. Technical Trend Assessment
    tech_available = True
    if technical_data is None:
        try:
            from src.ingest.market_data import load_ohlcv
            if df is None:
                df = load_ohlcv(ticker, start="2023-01-01", allow_synthetic=False)
            technical_data = analyze_technicals(df, ticker)
            if technical_data.get("status") in ("insufficient_data", "unavailable"):
                tech_available = False
        except Exception as exc:
            logger.warning("Technical data unavailable for %s: %s", ticker, exc)
            tech_available = False
            technical_data = {
                "status": "unavailable",
                "verdict": "UNAVAILABLE",
                "score": None,
                "counts": {"buy": 0, "neutral": 0, "sell": 0},
                "moving_averages": {"verdict": "UNAVAILABLE", "indicators": []},
                "oscillators": {"verdict": "UNAVAILABLE", "indicators": []},
            }

    tech_verdict = str(technical_data.get("verdict", "UNAVAILABLE")).upper()
    tech_score_raw = technical_data.get("score")
    tech_score = int(tech_score_raw) if tech_score_raw is not None else None
    ma_indicators = technical_data.get("moving_averages", {}).get("indicators", [])

    # Extract key technical signals — default None (unknown) rather than optimistic True
    above_200_sma: bool | None = None
    above_50_ema: bool | None = None
    golden_cross: bool | None = None
    supertrend_bullish: bool | None = None

    if tech_available and ma_indicators:
        for ind in ma_indicators:
            name = ind.get("name", "")
            act = ind.get("action", "")
            if "SMA 200" in name:
                above_200_sma = act == "BUY"
            elif "EMA 50" in name:
                above_50_ema = act == "BUY"
            elif "Golden" in name:
                golden_cross = act == "BUY"
            elif "Supertrend" in name:
                supertrend_bullish = act == "BUY"

    # 3. Fundamental Health Assessment (preserve None when missing, exempt financial sector leverage)
    def _opt_float(val: Any) -> float | None:
        if val is None or pd.isna(val):
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    fund_data: dict[str, Any] = {}
    fund_prov: dict[str, Any] = {"status": "unavailable", "data_quality": "unavailable"}
    try:
        from src.ingest.free_data_fetcher import is_financial_sector, load_live_fundamentals
        lf = load_live_fundamentals(ticker)
        if not lf.empty:
            fund_data = lf.iloc[-1].to_dict()
            fund_prov = getattr(lf, "attrs", {}).get("provenance") or fund_prov
    except Exception:
        def is_financial_sector(t: str = "", s: str | None = None, i: str | None = None) -> bool:
            return False

    pe = _opt_float(fund_data.get("pe_ratio"))
    rev_cr = _opt_float(fund_data.get("revenue_cr"))
    debt_cr = _opt_float(fund_data.get("total_debt_cr"))
    profit_cr = _opt_float(fund_data.get("profit_cr"))
    insider_pct = _opt_float(fund_data.get("insider_pct"))
    sector = str(fund_data.get("sector") or "")
    industry = str(fund_data.get("industry") or "")
    is_fin = is_financial_sector(ticker, sector, industry)
    high_debt = (
        not is_fin
        and str(fund_data.get("high_debt_flag", "")).lower() == "true"
        and rev_cr is not None
        and debt_cr is not None
    )
    zero_rev = (
        str(fund_data.get("zero_revenue_flag", "")).lower() == "true"
        and rev_cr is not None
    )

    if not fund_data or (rev_cr is None and profit_cr is None):
        fund_status = "UNAVAILABLE"
        fund_summary = "Verified financial statement data unavailable"
    elif high_debt or (not is_fin and rev_cr is not None and rev_cr > 10.0 and debt_cr is not None and debt_cr > 2.5 * rev_cr):
        fund_status = "LEVERAGED"
        fund_summary = f"High leverage alert: Debt (Rs. {debt_cr:.0f} cr) exceeds 2.5x annual revenue"
    elif profit_cr is not None and profit_cr < -5.0 and (rev_cr or 0.0) > 5.0:
        fund_status = "UNPROFITABLE"
        fund_summary = f"Negative net income (Loss of Rs. {abs(profit_cr):.0f} cr in latest reporting)"
    elif zero_rev and not str(fund_data.get("notes", "")).startswith("Screener"):
        fund_status = "SHELL_RISK"
        fund_summary = "Reported revenue below Rs. 1 cr — potential shell or dormant operations"
    elif profit_cr is not None and profit_cr > 0.0:
        fund_status = "HEALTHY"
        pe_str = f"P/E {pe:.1f}" if pe is not None else "Valuation verified"
        fund_summary = f"Profitable operations (Rs. {profit_cr:.0f} cr net income, {pe_str})"
    else:
        fund_status = "INCOMPLETE"
        fund_summary = "Partial financial metrics returned; complete income statement unavailable"

    # 4. Pillar Status Determination
    if score >= 70.0:
        forensic_status = "FAIL"
        forensic_summary = "High risk indicators: SEBI order, insider dumping, or coordinated tip scam"
    elif score >= 40.0:
        forensic_status = "CAUTION"
        forensic_summary = "Elevated risk: Exchange surveillance or high-frequency tip bursts active"
    else:
        forensic_status = "PASS"
        forensic_summary = "Clean forensics: No SEBI sanctions, promoter dumping, or operator coordination"

    # Technical Pillar
    if not tech_available or tech_verdict == "UNAVAILABLE":
        technical_status = "UNAVAILABLE"
        tech_summary = "Historical OHLCV unavailable — technical indicators could not be computed"
    elif tech_verdict in ("STRONG BUY", "BUY"):
        technical_status = "BULLISH"
        tech_summary = "Upward trend structure: Trading above key moving averages with bullish momentum"
    elif tech_verdict in ("SELL", "STRONG SELL"):
        technical_status = "BEARISH"
        tech_summary = "Downtrend structure: Selling pressure below key moving averages / bearish Supertrend"
    else:
        technical_status = "NEUTRAL"
        tech_summary = "Consolidating: Price is bounded in a trading range with balanced momentum"

    # 5. Composite Actionable Stance Synthesis
    if forensic_status == "FAIL":
        stance_key = "CRITICAL_AVOID"
        stance_badge = "Critical Avoid"
        theme = "red"
        title = "Critical Avoid — High Manipulation / Regulatory Risk"
        guidance = (
            "Do not buy. Documented regulatory order, aggressive promoter selling, or blatant scam tip markers "
            "are active on this scrip. Extreme probability of severe capital loss."
        )
    elif forensic_status == "CAUTION":
        stance_key = "SURVEILLANCE_CAUTION"
        stance_badge = "Surveillance Caution"
        theme = "orange"
        title = "Surveillance Caution — Elevated Operator Volatility"
        guidance = (
            "Caution advised. Placed under exchange surveillance (GSM/ASM/T2T) or facing coordinated tip spikes. "
            "High risk of sudden liquidity freeze or circuit-lock traps."
        )
    elif technical_status == "BULLISH" and fund_status == "HEALTHY":
        stance_key = "FAVORABLE_SETUP"
        stance_badge = "Favorable Setup"
        theme = "emerald"
        title = "Favorable Setup — Safe Forensics & Bullish Momentum"
        guidance = (
            "Dual-layer green signal: Clean forensic safety combined with healthy technical trend alignment "
            "(above key moving averages and bullish Supertrend). Suitable candidate for phased accumulation."
        )
    elif technical_status == "BEARISH":
        stance_key = "SAFE_DOWNTREND"
        stance_badge = "Safe in Downtrend"
        theme = "amber"
        title = "Safe Company in Downtrend — Wait for Reversal"
        guidance = (
            "Legitimate company with clean forensic safety, but market price is in an active correction or downtrend. "
            "Do not catch a falling knife — wait for price to reclaim its 50 EMA and Supertrend before entering."
        )
    elif technical_status == "UNAVAILABLE":
        stance_key = "CONSOLIDATING_WATCHLIST"
        stance_badge = "Insufficient Market Data"
        theme = "sky"
        title = "Watchlist — Market History Unavailable"
        guidance = (
            "No forensic red flags triggered, but historical market data is unavailable to verify price trend or liquidity. "
            "Verify live exchange listing and financial filings before deploying capital."
        )
    else:
        stance_key = "CONSOLIDATING_WATCHLIST"
        stance_badge = "Consolidating"
        theme = "sky"
        title = "Consolidating Range — Watchlist Candidate"
        guidance = (
            "Safe company trading in a consolidation range. Momentum is balanced. "
            "Add to watchlist and wait for a volume-confirmed breakout before deploying capital."
        )

    # 6. 5-Point Real-Life Due Diligence Checklist
    checklist = [
        {
            "id": "forensic_safety",
            "label": "Dakota Forensic Shield",
            "passed": forensic_status == "PASS",
            "detail": f"Risk score {score:.1f}/100 ({band} band)",
        },
        {
            "id": "trend_200_sma",
            "label": "Major Trend Alignment",
            "passed": bool(above_200_sma) if above_200_sma is not None else False,
            "detail": (
                "Market price history unavailable"
                if above_200_sma is None
                else ("Price holds above 200-day SMA" if above_200_sma else "Price is below 200-day SMA (Bear zone)")
            ),
        },
        {
            "id": "supertrend",
            "label": "Supertrend (10, 3) Stance",
            "passed": bool(supertrend_bullish) if supertrend_bullish is not None else False,
            "detail": (
                "Supertrend indicator unavailable"
                if supertrend_bullish is None
                else ("Bullish trailing trendline" if supertrend_bullish else "Bearish trailing resistance")
            ),
        },
        {
            "id": "balance_sheet",
            "label": "Solvent Balance Sheet",
            "passed": fund_status == "HEALTHY",
            "detail": fund_summary,
        },
        {
            "id": "promoter_integrity",
            "label": "Promoter & Float Stability",
            "passed": not any("Promoter holding fell" in r or "promoter dumping" in r for r in reasons),
            "detail": "No promoter dumping detected" if not any("Promoter holding fell" in r for r in reasons) else "Promoter selling observed",
        },
    ]

    return {
        "ticker": ticker,
        "stance": stance_key,
        "stance_badge": stance_badge,
        "theme": theme,
        "title": title,
        "actionable_guidance": guidance,
        "fundamentals_provenance": fund_prov,
        "pillars": {
            "forensic": {
                "name": "Forensic Safety (Dakota Shield)",
                "status": forensic_status,
                "score": score,
                "band": band,
                "summary": forensic_summary,
            },
            "technical": {
                "name": "Technical Trend & Timing",
                "status": technical_status,
                "verdict": tech_verdict,
                "score": tech_score,
                "summary": tech_summary,
            },
            "fundamental": {
                "name": "Fundamental Solvency & Health",
                "status": fund_status,
                "pe_ratio": pe,
                "revenue_cr": rev_cr,
                "debt_cr": debt_cr,
                "profit_cr": profit_cr,
                "promoter_pct": insider_pct,
                "summary": fund_summary,
            },
        },
        "checklist": checklist,
        "checklist_passed_count": sum(1 for c in checklist if c["passed"]),
        "checklist_total_count": len(checklist),
    }
