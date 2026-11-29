"""Unit and regression tests for Dakota Institutional Portfolio Analytics & Stress Testing Engine.

Covers:
- Position weighting & capital allocation
- Concentration metrics & HHI calculation
- Sector & industry exposure breakdown
- Capital-weighted forensic risk scoring
- Parametric 95% VaR (1-day & 30-day)
- Stress testing scenarios & drawdown simulation
- Explainable natural language diagnostics
- Edge cases (empty portfolio, unpriced assets, single stock)
- Backend endpoint integration (/api/portfolio/analytics and /api/portfolio)
"""
from __future__ import annotations

import pytest
from pathlib import Path
from typing import Any

from src.portfolio.analytics import (
    compute_holding_weights,
    compute_concentration_metrics,
    compute_sector_allocation,
    compute_capital_weighted_risk,
    compute_parametric_risk_metrics,
    compute_stress_test_scenarios,
    generate_portfolio_diagnostics,
    resolve_sector_and_industry,
    run_portfolio_analytics,
)
from src.portfolio.valuation import (
    calculate_holding_metrics,
    enrich_and_value_portfolio,
)


def test_sector_and_industry_resolution():
    """Verify sector and industry mappings for prominent Indian equities and SME cases."""
    sec, ind = resolve_sector_and_industry("TCS")
    assert sec == "Information Technology"
    assert "IT Services" in ind

    sec, ind = resolve_sector_and_industry("HDFCBANK")
    assert sec == "Financial Services"
    assert "Bank" in ind

    sec, ind = resolve_sector_and_industry("TATAMOTORS")
    assert sec == "Automobile"

    sec, ind = resolve_sector_and_industry("RELIANCE")
    assert sec == "Energy"

    sec, ind = resolve_sector_and_industry("CLOUD")
    assert sec == "Emerging & SME"

    # Fallback
    sec, ind = resolve_sector_and_industry("UNKNOWN_CORP")
    assert sec == "Other / Diversified"


def test_single_holding_concentration():
    """Verify single stock portfolio produces 100% Top1 weight and 10,000 HHI."""
    holdings = [
        {"ticker": "INFY", "current_value": 50000.0, "quantity": 30.0}
    ]
    enriched = compute_holding_weights(holdings, 50000.0)
    assert enriched[0]["weight_pct"] == 100.0
    assert enriched[0]["is_priced"] is True

    conc = compute_concentration_metrics(enriched, 50000.0)
    assert conc["top1_weight_pct"] == 100.0
    assert conc["top3_weight_pct"] == 100.0
    assert conc["hhi"] == 10000.0
    assert conc["concentration_tier"] == "HIGH_CONCENTRATION"
    assert conc["diversification_score"] == 0
    assert conc["effective_n"] == 1.0


def test_multi_holding_weights_and_concentration():
    """Verify diversified portfolio calculates accurate weights, HHI, and tiers."""
    holdings = [
        {"ticker": "TCS", "current_value": 40000.0, "quantity": 10.0},
        {"ticker": "HDFCBANK", "current_value": 30000.0, "quantity": 20.0},
        {"ticker": "RELIANCE", "current_value": 20000.0, "quantity": 8.0},
        {"ticker": "ITC", "current_value": 10000.0, "quantity": 25.0},
    ]
    total_val = 100000.0
    enriched = compute_holding_weights(holdings, total_val)

    weights = {h["ticker"]: h["weight_pct"] for h in enriched}
    assert weights["TCS"] == 40.0
    assert weights["HDFCBANK"] == 30.0
    assert weights["RELIANCE"] == 20.0
    assert weights["ITC"] == 10.0

    conc = compute_concentration_metrics(enriched, total_val)
    assert conc["top1_weight_pct"] == 40.0
    assert conc["top3_weight_pct"] == 90.0  # 40 + 30 + 20
    # HHI = 40^2 + 30^2 + 20^2 + 10^2 = 1600 + 900 + 400 + 100 = 3000
    assert conc["hhi"] == 3000.0
    assert conc["concentration_tier"] == "HIGH_CONCENTRATION"


def test_sector_allocation_breakdown():
    """Verify aggregation of portfolio capital across economic sectors."""
    holdings = [
        {"ticker": "TCS", "current_value": 50000.0, "sector": "Information Technology"},
        {"ticker": "INFY", "current_value": 30000.0, "sector": "Information Technology"},
        {"ticker": "HDFCBANK", "current_value": 20000.0, "sector": "Financial Services"},
    ]
    sectors = compute_sector_allocation(holdings, 100000.0)

    assert len(sectors) == 2
    it_sec = next(s for s in sectors if s["sector"] == "Information Technology")
    assert it_sec["market_value"] == 80000.0
    assert it_sec["weight_pct"] == 80.0
    assert it_sec["positions_count"] == 2
    assert "TCS" in it_sec["tickers"] and "INFY" in it_sec["tickers"]

    fin_sec = next(s for s in sectors if s["sector"] == "Financial Services")
    assert fin_sec["market_value"] == 20000.0
    assert fin_sec["weight_pct"] == 20.0


def test_capital_weighted_forensic_risk():
    """Verify that portfolio risk is weighted by rupee capital, not naive position count."""
    # Portfolio A: 95% in Safe Stock (score 0), 5% in High Risk Scam (score 90)
    portfolio_a = [
        {"ticker": "TCS", "current_value": 95000.0, "risk": {"score": 0.0, "band": "Low"}},
        {"ticker": "CLOUD", "current_value": 5000.0, "risk": {"score": 90.0, "band": "High"}},
    ]
    risk_a = compute_capital_weighted_risk(portfolio_a, 100000.0)
    # Weighted score: (0 * 95000 + 90 * 5000) / 100000 = 450000 / 100000 = 4.5
    assert risk_a["weighted_risk_score"] == 4.5
    assert risk_a["capital_at_risk_high"] == 5000.0
    assert risk_a["capital_at_risk_high_pct"] == 5.0
    assert risk_a["risk_tier"] == "CONTROLLED_RISK"

    # Portfolio B: 10% in Safe Stock (score 0), 90% in High Risk Scam (score 90)
    portfolio_b = [
        {"ticker": "TCS", "current_value": 10000.0, "risk": {"score": 0.0, "band": "Low"}},
        {"ticker": "CLOUD", "current_value": 90000.0, "risk": {"score": 90.0, "band": "High"}},
    ]
    risk_b = compute_capital_weighted_risk(portfolio_b, 100000.0)
    # Weighted score: (0 * 10000 + 90 * 90000) / 100000 = 81.0
    assert risk_b["weighted_risk_score"] == 81.0
    assert risk_b["capital_at_risk_high"] == 90000.0
    assert risk_b["capital_at_risk_high_pct"] == 90.0
    assert risk_b["risk_tier"] == "CRITICAL_EXPOSURE"


def test_parametric_var_metrics():
    """Verify 95% 1-day and 30-day Value-at-Risk computation."""
    holdings = [
        {"ticker": "TCS", "current_value": 100000.0, "risk": {"band": "Low"}, "sector": "Information Technology"}
    ]
    var_res = compute_parametric_risk_metrics(holdings, 100000.0)
    assert var_res["status"] == "computed"
    assert var_res["daily_volatility_pct"] > 0
    assert var_res["var_95_1day_inr"] > 0
    assert var_res["var_95_1day_pct"] > 0
    assert var_res["var_95_30day_inr"] > var_res["var_95_1day_inr"]


def test_stress_testing_scenarios():
    """Verify simulation of institutional stress tests (SEBI crackdown, Broad market crash, etc.)."""
    holdings = [
        {"ticker": "TCS", "current_value": 80000.0, "risk": {"band": "Low"}, "sector": "Information Technology"},
        {"ticker": "CLOUD", "current_value": 20000.0, "risk": {"band": "High"}, "sector": "Emerging & SME"},
    ]
    total_val = 100000.0
    scenarios = compute_stress_test_scenarios(holdings, total_val)

    assert len(scenarios) == 4
    sebi_sc = next(s for s in scenarios if s["scenario_id"] == "sebi_crackdown")
    # In sebi_crackdown: CLOUD drops 40% (loss 8000), TCS drops 0% (loss 0) -> total loss = 8000 (8%)
    assert sebi_sc["loss_inr"] == 8000.0
    assert sebi_sc["drawdown_pct"] == 8.0
    assert sebi_sc["shocked_market_value"] == 92000.0

    market_sc = next(s for s in scenarios if s["scenario_id"] == "market_correction")
    assert market_sc["loss_inr"] > 0
    assert market_sc["drawdown_pct"] > 0


def test_empty_and_unpriced_portfolio_graceful():
    """Verify engine never crashes on empty or entirely unpriced portfolios."""
    res_empty = run_portfolio_analytics([], {"total_market_value": 0.0})
    assert res_empty["total_market_value"] == 0.0
    assert res_empty["concentration"]["top1_weight_pct"] == 0.0
    assert res_empty["sector_allocation"] == []
    assert res_empty["stress_scenarios"] == []

    unpriced_holdings = [
        {"ticker": "UNKNOWN", "current_value": None, "quantity": 10}
    ]
    res_unpriced = run_portfolio_analytics(unpriced_holdings, {"total_market_value": 0.0})
    assert res_unpriced["total_market_value"] == 0.0
    assert res_unpriced["concentration"]["hhi"] == 0.0


def test_diagnostics_generation():
    """Verify explainable natural language insights are synthesized."""
    conc = {"concentration_tier": "HIGH_CONCENTRATION", "top1_weight_pct": 55.0, "top3_weight_pct": 85.0}
    car = {"risk_tier": "CRITICAL_EXPOSURE", "capital_at_risk_high": 25000.0, "capital_at_risk_high_pct": 45.0, "total_capital_at_risk_pct": 45.0}
    var = {"var_95_1day_inr": 1200.0, "var_95_1day_pct": 2.4}

    diag = generate_portfolio_diagnostics([], conc, car, var)
    assert len(diag) >= 3
    cats = [d["category"] for d in diag]
    assert "CONCENTRATION" in cats
    assert "FORENSIC_RISK" in cats
    assert "VOLATILITY_VAR" in cats


def test_fastapi_portfolio_analytics_integration(monkeypatch):
    """Verify /api/portfolio/analytics endpoint returns valid structured analytics."""
    from fastapi.testclient import TestClient
    import backend.main as bmain

    # Mock _load_portfolio to return a known 2-stock portfolio
    mock_holdings = [
        {"ticker": "TCS", "exchange": "NSE", "quantity": 10, "average_buy_price": 3500.0},
        {"ticker": "WIPRO", "exchange": "NSE", "quantity": 20, "average_buy_price": 450.0},
    ]
    monkeypatch.setattr(bmain, "_load_portfolio", lambda: mock_holdings)

    # Mock get_holding_quote to return fixed prices
    from src.portfolio import valuation
    def mock_quote(ticker, exchange="NSE", force_refresh=False):
        prices = {"TCS": 3800.0, "WIPRO": 480.0}
        p = prices.get(ticker, 100.0)
        return {"current_price": p, "change": 10.0, "change_pct": 1.5, "quote_status": "fresh", "last_traded_at": "2026-11-28"}

    monkeypatch.setattr(valuation, "get_holding_quote", mock_quote)

    from src.security.config_guard import get_api_token
    client = TestClient(bmain.app)
    headers = {"Authorization": f"Bearer {get_api_token()}"}
    response = client.get("/api/portfolio/analytics", headers=headers)
    assert response.status_code == 200
    data = response.json()

    assert data["status"] == "ok"
    assert "analytics" in data
    analytics = data["analytics"]
    assert "concentration" in analytics
    assert "sector_allocation" in analytics
    assert "capital_risk" in analytics
    assert "stress_scenarios" in analytics
    assert "diagnostics" in analytics
    assert analytics["total_market_value"] == (10 * 3800.0 + 20 * 480.0)  # 38000 + 9600 = 47600
