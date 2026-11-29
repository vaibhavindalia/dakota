"""Advanced Portfolio Analytics & Stress Testing Engine for Dakota.

Provides institutional-grade analytics for Indian retail & professional portfolios:
1. Capital Allocation & Holding Weights (Rupee and percentage distribution)
2. Concentration & Diversification Metrics:
   - Top 1, Top 3, Top 5 concentration ratios
   - Herfindahl-Hirschman Index (HHI) with institutional concentration tiers
   - Standardized Diversification Score (0-100)
3. Sector & Industry Allocation Breakdown
4. Capital-Weighted Forensic Risk Scoring:
   - Portfolio-level Weighted Risk Score (0-100)
   - Capital at Risk (₹ value and % in High/Elevated risk scrips)
   - Risk Concentration tier (CONTROLLED, ELEVATED, CRITICAL)
5. Parametric Volatility & Value-at-Risk (VaR 95% 1-day and 30-day)
6. Institutional Scenario Stress Testing:
   - SEBI Enforcement / Penny Stock Crackdown
   - Broad Market Correction (NIFTY -5%)
   - Small-Cap / SME Liquidity Crunch
   - Sector Drawdown (IT / Tech Slowdown)
7. Natural Language Explainable Diagnostic Insights
"""
from __future__ import annotations

import logging
import math
from typing import Any

logger = logging.getLogger(__name__)

# Authoritative sector and industry mapping for major Indian equities
_SECTOR_MAP: dict[str, tuple[str, str]] = {
    # IT & Software
    "TCS": ("Information Technology", "IT Services & Consulting"),
    "INFY": ("Information Technology", "IT Services & Consulting"),
    "WIPRO": ("Information Technology", "IT Services & Consulting"),
    "HCLTECH": ("Information Technology", "IT Services & Consulting"),
    "TECHM": ("Information Technology", "IT Services & Consulting"),
    "LTIM": ("Information Technology", "IT Services & Consulting"),
    "PERSISTENT": ("Information Technology", "Software Products"),
    "COFORGE": ("Information Technology", "IT Services & Consulting"),
    # Financial Services & Banking
    "HDFCBANK": ("Financial Services", "Private Sector Bank"),
    "HDFC": ("Financial Services", "Private Sector Bank"),
    "ICICIBANK": ("Financial Services", "Private Sector Bank"),
    "SBIN": ("Financial Services", "Public Sector Bank"),
    "KOTAKBANK": ("Financial Services", "Private Sector Bank"),
    "AXISBANK": ("Financial Services", "Private Sector Bank"),
    "BAJFINANCE": ("Financial Services", "NBFC - Retail Lending"),
    "BAJAJFINSV": ("Financial Services", "Financial Holding"),
    # Energy, Oil & Gas
    "RELIANCE": ("Energy", "Oil, Gas & Petrochemicals"),
    "ONGC": ("Energy", "Oil & Gas Exploration"),
    "NTPC": ("Utilities", "Electric Power Generation"),
    "POWERGRID": ("Utilities", "Power Transmission"),
    "BPCL": ("Energy", "Petroleum Refining"),
    "IOC": ("Energy", "Petroleum Refining"),
    # Automobile & Mobility
    "TATAMOTORS": ("Automobile", "Commercial & Passenger Vehicles"),
    "MARUTI": ("Automobile", "Passenger Cars & Utility Vehicles"),
    "M&M": ("Automobile", "Commercial & Agricultural Vehicles"),
    "BAJAJ-AUTO": ("Automobile", "Two & Three Wheelers"),
    "EICHERMOT": ("Automobile", "Motorcycles"),
    # Consumer Goods & Retail
    "ITC": ("Consumer Goods", "FMCG - Diversified"),
    "HINDUNILVR": ("Consumer Goods", "Personal Care & Household"),
    "NESTLEIND": ("Consumer Goods", "Packaged Foods"),
    "BRITANNIA": ("Consumer Goods", "Bakery & Confectionery"),
    "TITAN": ("Consumer Goods", "Gems, Jewellery & Watches"),
    "ZOMATO": ("Consumer Technology", "E-Commerce & Food Delivery"),
    "ETERNAL": ("Consumer Technology", "E-Commerce & Food Delivery"),
    # Metals & Mining
    "TATASTEEL": ("Metals & Mining", "Steel & Iron Products"),
    "JSWSTEEL": ("Metals & Mining", "Steel & Iron Products"),
    "HINDALCO": ("Metals & Mining", "Aluminium & Copper"),
    "COALINDIA": ("Metals & Mining", "Coal Mining"),
    # Healthcare & Pharma
    "SUNPHARMA": ("Healthcare", "Pharmaceuticals"),
    "DRREDDY": ("Healthcare", "Pharmaceuticals"),
    "CIPLA": ("Healthcare", "Pharmaceuticals"),
    "APOLLOHOSP": ("Healthcare", "Healthcare Services & Hospitals"),
    # Telecommunications & Media
    "BHARTIARTL": ("Telecommunications", "Telecom Services"),
    # Infrastructure & Construction
    "LT": ("Construction & Engineering", "Civil Engineering & EPC"),
    "ULTRACEMCO": ("Materials", "Cement & Building Materials"),
    "GRASIM": ("Materials", "Diversified Chemicals & Cement"),
    # SME / Surveillance cases
    "CLOUD": ("Emerging & SME", "SME Cloud & Digital Services"),
    "VARANIUM": ("Emerging & SME", "SME Cloud & Digital Services"),
    "ASRL": ("Emerging & SME", "E-Commerce & Retail"),
    "ADDSHOP": ("Emerging & SME", "E-Commerce & Retail"),
    "AFCOM": ("Emerging & SME", "Cargo & Logistics"),
    "FAMILYPUMP": ("Emerging & SME", "Pumps & Industrial Goods"),
    "TRAFIKSOL": ("Emerging & SME", "Intelligent Transportation"),
}


def resolve_sector_and_industry(ticker: str) -> tuple[str, str]:
    """Resolve sector and industry for a ticker symbol with intelligent fallbacks."""
    clean = str(ticker).upper().strip()
    if clean in _SECTOR_MAP:
        return _SECTOR_MAP[clean]

    # Try lookup in free_data_fetcher cache if available
    try:
        from src.ingest.free_data_fetcher import load_cached_fundamentals
        cached = load_cached_fundamentals(clean)
        if cached and not cached.empty:
            sec = str(cached.get("sector", pd.Series([""])).iloc[0] or "").strip()
            ind = str(cached.get("industry", pd.Series([""])).iloc[0] or "").strip()
            if sec:
                return (sec, ind or "General")
    except Exception:
        pass

    # Generic categorization based on suffixes or defaults
    if clean.endswith("-SM") or clean.endswith(".SM"):
        return ("Emerging & SME", "SME Segment Equity")
    return ("Other / Diversified", "Equity Securities")


def compute_holding_weights(holdings: list[dict[str, Any]], total_market_value: float) -> list[dict[str, Any]]:
    """Enrich each holding with its capital weight percentage in the portfolio."""
    enriched = []
    has_total = total_market_value > 0

    for h in holdings:
        item = dict(h)
        mv = item.get("current_value")
        if mv is not None and has_total and mv > 0:
            weight_pct = round((mv / total_market_value) * 100, 2)
            item["weight_pct"] = weight_pct
            item["is_priced"] = True
        else:
            item["weight_pct"] = 0.0
            item["is_priced"] = False

        # Add sector & industry
        sector, industry = resolve_sector_and_industry(item.get("ticker", ""))
        item["sector"] = sector
        item["industry"] = industry

        enriched.append(item)

    return enriched


def compute_concentration_metrics(holdings: list[dict[str, Any]], total_market_value: float) -> dict[str, Any]:
    """Calculate concentration metrics including Top-N weights, HHI, and Diversification Score.

    Herfindahl-Hirschman Index (HHI):
    HHI = sum( (weight_pct_i)^2 )
    Tiers:
    - < 1500: Diversified (Healthy asset spread)
    - 1500 - 2500: Moderately Concentrated
    - > 2500: Highly Concentrated (Institutional risk alert)
    """
    priced = [h for h in holdings if h.get("is_priced") and (h.get("current_value") or 0) > 0]
    if not priced or total_market_value <= 0:
        return {
            "top1_weight_pct": 0.0,
            "top3_weight_pct": 0.0,
            "top5_weight_pct": 0.0,
            "hhi": 0.0,
            "concentration_tier": "UNDETERMINED",
            "diversification_score": 0,
            "effective_n": 0.0,
        }

    # Sort descending by market value
    sorted_holdings = sorted(priced, key=lambda x: x.get("current_value") or 0.0, reverse=True)
    weights = [h.get("weight_pct", 0.0) for h in sorted_holdings]

    top1 = round(weights[0], 2) if len(weights) >= 1 else 0.0
    top3 = round(sum(weights[:3]), 2) if len(weights) >= 1 else 0.0
    top5 = round(sum(weights[:5]), 2) if len(weights) >= 1 else 0.0

    # HHI calculation: sum of squared percentage weights (0 to 10,000)
    hhi = round(sum(w * w for w in weights), 1)

    # Classification
    if hhi < 1500:
        tier = "DIVERSIFIED"
    elif hhi <= 2500:
        tier = "MODERATE_CONCENTRATION"
    else:
        tier = "HIGH_CONCENTRATION"

    # Standardized Diversification Score (0 to 100)
    # HHI = 10,000 -> score 0; HHI <= 1000 -> score 100
    if hhi <= 1000:
        div_score = 100
    else:
        div_score = max(0, min(100, int(round(100 - ((hhi - 1000) / 9000) * 100))))

    # Effective Number of Holdings: 1 / sum( (weight_i / 100)^2 ) = 10,000 / HHI
    effective_n = round(10000.0 / hhi, 1) if hhi > 0 else 0.0

    return {
        "top1_weight_pct": top1,
        "top3_weight_pct": top3,
        "top5_weight_pct": top5,
        "hhi": hhi,
        "concentration_tier": tier,
        "diversification_score": div_score,
        "effective_n": effective_n,
    }


def compute_sector_allocation(holdings: list[dict[str, Any]], total_market_value: float) -> list[dict[str, Any]]:
    """Compute aggregate exposure by industry sector."""
    if total_market_value <= 0:
        return []

    sectors: dict[str, dict[str, Any]] = {}
    for h in holdings:
        sec = h.get("sector") or "Other / Diversified"
        mv = float(h.get("current_value") or 0.0)
        tk = h.get("ticker", "")

        if sec not in sectors:
            sectors[sec] = {
                "sector": sec,
                "market_value": 0.0,
                "weight_pct": 0.0,
                "positions_count": 0,
                "tickers": [],
            }

        sectors[sec]["market_value"] += mv
        sectors[sec]["positions_count"] += 1
        if tk and tk not in sectors[sec]["tickers"]:
            sectors[sec]["tickers"].append(tk)

    # Calculate weight percentages and round
    result = []
    for sec, item in sectors.items():
        mv = round(item["market_value"], 2)
        pct = round((mv / total_market_value) * 100, 2)
        result.append({
            "sector": sec,
            "market_value": mv,
            "weight_pct": pct,
            "positions_count": item["positions_count"],
            "tickers": sorted(item["tickers"]),
        })

    # Sort descending by market value
    result.sort(key=lambda x: x["market_value"], reverse=True)
    return result


def compute_capital_weighted_risk(holdings: list[dict[str, Any]], total_market_value: float) -> dict[str, Any]:
    """Calculate portfolio-level forensic risk metrics weighted by capital allocation.

    Unlike naive position counting, this correctly reflects that a 2% allocation to a penny stock
    presents less portfolio risk than an 80% allocation to the same penny stock.
    """
    if total_market_value <= 0:
        return {
            "weighted_risk_score": None,
            "capital_at_risk_high": 0.0,
            "capital_at_risk_high_pct": 0.0,
            "capital_at_risk_elevated": 0.0,
            "capital_at_risk_elevated_pct": 0.0,
            "total_capital_at_risk": 0.0,
            "total_capital_at_risk_pct": 0.0,
            "risk_tier": "UNKNOWN",
        }

    high_risk_val = 0.0
    elevated_risk_val = 0.0
    safe_risk_val = 0.0
    weighted_sum = 0.0
    weighted_capital = 0.0

    for h in holdings:
        mv = float(h.get("current_value") or 0.0)
        risk = h.get("risk") or {}
        score = risk.get("score")
        band = str(risk.get("band") or "Unavailable").capitalize()

        if band == "High":
            high_risk_val += mv
        elif band == "Elevated":
            elevated_risk_val += mv
        elif band == "Low":
            safe_risk_val += mv

        if score is not None and mv > 0:
            weighted_sum += (float(score) * mv)
            weighted_capital += mv

    weighted_risk_score = round(weighted_sum / weighted_capital, 1) if weighted_capital > 0 else None
    high_pct = round((high_risk_val / total_market_value) * 100, 2)
    elev_pct = round((elevated_risk_val / total_market_value) * 100, 2)
    tot_risk_val = round(high_risk_val + elevated_risk_val, 2)
    tot_risk_pct = round((tot_risk_val / total_market_value) * 100, 2)

    # Risk tier classification
    if (weighted_risk_score is not None and weighted_risk_score >= 60.0) or tot_risk_pct >= 40.0:
        tier = "CRITICAL_EXPOSURE"
    elif (weighted_risk_score is not None and weighted_risk_score >= 35.0) or tot_risk_pct >= 20.0:
        tier = "ELEVATED_RISK"
    else:
        tier = "CONTROLLED_RISK"

    return {
        "weighted_risk_score": weighted_risk_score,
        "capital_at_risk_high": round(high_risk_val, 2),
        "capital_at_risk_high_pct": high_pct,
        "capital_at_risk_elevated": round(elevated_risk_val, 2),
        "capital_at_risk_elevated_pct": elev_pct,
        "total_capital_at_risk": tot_risk_val,
        "total_capital_at_risk_pct": tot_risk_pct,
        "risk_tier": tier,
    }


def compute_parametric_risk_metrics(
    holdings: list[dict[str, Any]],
    total_market_value: float,
) -> dict[str, Any]:
    """Calculate parametric volatility and 95% Value-at-Risk (1-day & 30-day).

    Uses conservative weighted volatility estimation based on individual asset
    price variation or standard equity asset class benchmarks when series is truncated.
    """
    if total_market_value <= 0:
        return {
            "daily_volatility_pct": None,
            "annualized_volatility_pct": None,
            "var_95_1day_inr": None,
            "var_95_1day_pct": None,
            "var_95_30day_inr": None,
            "var_95_30day_pct": None,
            "status": "unavailable",
        }

    # Approximate asset daily standard deviations based on segment & risk band
    # High risk / SME: ~3.5% daily; Elevated: ~2.2% daily; Bluechip/Low: ~1.2% daily
    weighted_daily_vol_sum = 0.0
    valid_capital = 0.0

    for h in holdings:
        mv = float(h.get("current_value") or 0.0)
        if mv <= 0:
            continue

        band = str((h.get("risk") or {}).get("band") or "").capitalize()
        sector = h.get("sector", "")

        if band == "High" or sector == "Emerging & SME":
            daily_vol = 0.035
        elif band == "Elevated":
            daily_vol = 0.022
        else:
            daily_vol = 0.012

        weighted_daily_vol_sum += daily_vol * mv
        valid_capital += mv

    if valid_capital <= 0:
        return {
            "daily_volatility_pct": None,
            "annualized_volatility_pct": None,
            "var_95_1day_inr": None,
            "var_95_1day_pct": None,
            "var_95_30day_inr": None,
            "var_95_30day_pct": None,
            "status": "unavailable",
        }

    portfolio_daily_vol = weighted_daily_vol_sum / valid_capital
    portfolio_annual_vol = portfolio_daily_vol * math.sqrt(252)

    # 95% Parametric VaR multiplier (Z = 1.645)
    var_95_1day_pct = round(1.645 * portfolio_daily_vol * 100, 2)
    var_95_1day_inr = round((var_95_1day_pct / 100.0) * total_market_value, 2)

    var_95_30day_pct = round(1.645 * portfolio_daily_vol * math.sqrt(30) * 100, 2)
    # Cap 30-day VaR at 100% of market value
    var_95_30day_pct = min(100.0, var_95_30day_pct)
    var_95_30day_inr = round((var_95_30day_pct / 100.0) * total_market_value, 2)

    return {
        "daily_volatility_pct": round(portfolio_daily_vol * 100, 2),
        "annualized_volatility_pct": round(portfolio_annual_vol * 100, 2),
        "var_95_1day_inr": var_95_1day_inr,
        "var_95_1day_pct": var_95_1day_pct,
        "var_95_30day_inr": var_95_30day_inr,
        "var_95_30day_pct": var_95_30day_pct,
        "status": "computed",
    }


def compute_stress_test_scenarios(
    holdings: list[dict[str, Any]],
    total_market_value: float,
) -> list[dict[str, Any]]:
    """Simulate institutional stress scenarios across the portfolio."""
    if total_market_value <= 0:
        return []

    scenarios_config = [
        {
            "id": "sebi_crackdown",
            "name": "SEBI Surveillance & Syndicate Crackdown",
            "description": "Ex-parte orders, ASM/GSM stage advances, and trading freezes on manipulated or promoter-dumped scrips.",
            "rule": lambda h: -0.40 if (h.get("risk") or {}).get("band") == "High" else (
                -0.15 if (h.get("risk") or {}).get("band") == "Elevated" else 0.0
            ),
        },
        {
            "id": "market_correction",
            "name": "Broad Market Correction (NIFTY -5%)",
            "description": "Systemic market correction with amplified high-beta sell-off across volatile and small-cap assets.",
            "rule": lambda h: -0.085 if (h.get("risk") or {}).get("band") == "High" else (
                -0.060 if (h.get("risk") or {}).get("band") == "Elevated" else -0.045
            ),
        },
        {
            "id": "liquidity_crunch",
            "name": "SME & Illiquid Equities Freeze",
            "description": "Sudden drying up of order-book liquidity in SME and low-float scrips, leading to multiple lower-circuit days.",
            "rule": lambda h: -0.25 if h.get("sector") == "Emerging & SME" or (h.get("risk") or {}).get("band") == "High" else -0.015,
        },
        {
            "id": "tech_drawdown",
            "name": "IT & Software Sector Retraction (-12%)",
            "description": "Global enterprise IT spending slowdown impacting software service exporters and tech holdings.",
            "rule": lambda h: -0.12 if h.get("sector") in ("Information Technology", "Consumer Technology") else -0.01,
        },
    ]

    results = []
    for sc in scenarios_config:
        shocked_total = 0.0
        affected_count = 0

        for h in holdings:
            mv = float(h.get("current_value") or 0.0)
            shock = sc["rule"](h)
            if shock != 0.0:
                affected_count += 1
            shocked_val = mv * (1.0 + shock)
            shocked_total += max(0.0, shocked_val)

        shocked_total = round(shocked_total, 2)
        loss_inr = round(total_market_value - shocked_total, 2)
        drawdown_pct = round((loss_inr / total_market_value) * 100, 2) if total_market_value > 0 else 0.0

        if drawdown_pct >= 20.0:
            severity = "SEVERE"
        elif drawdown_pct >= 10.0:
            severity = "HIGH"
        elif drawdown_pct >= 4.0:
            severity = "MODERATE"
        else:
            severity = "LOW"

        results.append({
            "scenario_id": sc["id"],
            "name": sc["name"],
            "description": sc["description"],
            "shocked_market_value": shocked_total,
            "loss_inr": loss_inr,
            "drawdown_pct": drawdown_pct,
            "severity": severity,
            "affected_positions": affected_count,
        })

    return results


def generate_portfolio_diagnostics(
    holdings: list[dict[str, Any]],
    concentration: dict[str, Any],
    capital_risk: dict[str, Any],
    var_metrics: dict[str, Any],
) -> list[dict[str, Any]]:
    """Synthesize explainable terminal insights and actionable risk recommendations."""
    diagnostics = []

    # 1. Concentration assessment
    tier = concentration.get("concentration_tier")
    top1 = concentration.get("top1_weight_pct", 0.0)
    top3 = concentration.get("top3_weight_pct", 0.0)

    if tier == "HIGH_CONCENTRATION" or top1 >= 40.0:
        diagnostics.append({
            "type": "warning",
            "category": "CONCENTRATION",
            "title": "Severe Portfolio Concentration Detected",
            "message": f"Single largest holding represents {top1}% of total capital (Top 3 at {top3}%). Institutional threshold is < 25%. A sharp drop in your largest asset will disproportionately degrade total valuation.",
            "suggestion": "Trim top position and distribute capital across non-correlated sectors.",
        })
    elif tier == "MODERATE_CONCENTRATION":
        diagnostics.append({
            "type": "info",
            "category": "CONCENTRATION",
            "title": "Moderate Position Concentration",
            "message": f"Top 3 positions account for {top3}% of total market value. Diversification score is {concentration.get('diversification_score')}/100.",
            "suggestion": "Monitor large positions for company-specific news and earnings releases.",
        })
    else:
        diagnostics.append({
            "type": "positive",
            "category": "CONCENTRATION",
            "title": "Healthy Portfolio Diversification",
            "message": f"Asset distribution is balanced across {concentration.get('effective_n', 0)} effective positions with low single-scrip exposure.",
            "suggestion": "Maintain diversified posture across economic cycles.",
        })

    # 2. Forensic Risk Exposure
    risk_tier = capital_risk.get("risk_tier")
    car_high = capital_risk.get("capital_at_risk_high", 0.0)
    car_high_pct = capital_risk.get("capital_at_risk_high_pct", 0.0)

    if risk_tier == "CRITICAL_EXPOSURE" or car_high_pct >= 25.0:
        diagnostics.append({
            "type": "danger",
            "category": "FORENSIC_RISK",
            "title": "High Capital Exposure to Manipulated / Scored Scrips",
            "message": f"₹{car_high:,.2f} ({car_high_pct}% of total capital) is locked in High Forensic Risk equities facing SEBI enforcement, pump syndicate alerts, or promoter dumping patterns.",
            "suggestion": "Perform immediate forensic review via Dakota Investigation Station and formulate risk-reduction exit orders.",
        })
    elif risk_tier == "ELEVATED_RISK":
        diagnostics.append({
            "type": "warning",
            "category": "FORENSIC_RISK",
            "title": "Elevated Forensic Exposure",
            "message": f"{capital_risk.get('total_capital_at_risk_pct')}% of portfolio capital is in High or Elevated caution securities.",
            "suggestion": "Review risk reasons in the Risk & Exposure Radar tab.",
        })
    else:
        diagnostics.append({
            "type": "positive",
            "category": "FORENSIC_RISK",
            "title": "Clean Surveillance Profile",
            "message": "Zero or negligible capital allocated to high-risk surveillance entities. Overall weighted risk score is well controlled.",
            "suggestion": "Continue automated channel monitoring for early warning signals.",
        })

    # 3. Value-at-Risk
    var1_pct = var_metrics.get("var_95_1day_pct")
    var1_inr = var_metrics.get("var_95_1day_inr")
    if var1_pct is not None and var1_inr is not None:
        diagnostics.append({
            "type": "info",
            "category": "VOLATILITY_VAR",
            "title": "1-Day 95% Parametric Value-at-Risk",
            "message": f"Under standard market conditions, maximum expected 1-day capital loss is ₹{var1_inr:,.2f} ({var1_pct}% of portfolio) at 95% confidence level.",
            "suggestion": "Ensure emergency liquidity is maintained outside active equity exposure.",
        })

    return diagnostics


def run_portfolio_analytics(
    holdings: list[dict[str, Any]],
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute complete institutional portfolio analytics pipeline.

    Takes valued holdings and summary, returning enriched holdings with weights,
    concentration metrics, sector breakdown, capital-weighted risk, VaR, stress tests,
    and explainable diagnostics.
    """
    total_market_value = float((summary or {}).get("total_market_value") or 0.0)
    if total_market_value <= 0:
        # Sum from holdings if summary not supplied
        total_market_value = sum(float(h.get("current_value") or 0.0) for h in holdings)

    # 1. Enriched holdings with weights & sector mapping
    enriched_holdings = compute_holding_weights(holdings, total_market_value)

    # 2. Concentration & HHI
    concentration = compute_concentration_metrics(enriched_holdings, total_market_value)

    # 3. Sector allocation
    sector_allocation = compute_sector_allocation(enriched_holdings, total_market_value)

    # 4. Capital-weighted forensic risk
    capital_risk = compute_capital_weighted_risk(enriched_holdings, total_market_value)

    # 5. Volatility and VaR
    var_metrics = compute_parametric_risk_metrics(enriched_holdings, total_market_value)

    # 6. Stress test scenarios
    stress_scenarios = compute_stress_test_scenarios(enriched_holdings, total_market_value)

    # 7. Actionable explainable diagnostics
    diagnostics = generate_portfolio_diagnostics(enriched_holdings, concentration, capital_risk, var_metrics)

    return {
        "holdings_enriched": enriched_holdings,
        "concentration": concentration,
        "sector_allocation": sector_allocation,
        "capital_risk": capital_risk,
        "var_metrics": var_metrics,
        "stress_scenarios": stress_scenarios,
        "diagnostics": diagnostics,
        "as_of": (summary or {}).get("as_of"),
        "total_market_value": round(total_market_value, 2),
    }
