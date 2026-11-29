"""Grounded Cross-Module Intelligence Retriever for Dakota.

Fetches authorized, real records across:
- Market & Risk (Universe, 5-Pillar Risk Engine, 3-Pillar Decision Stance, Indicators)
- News (Yahoo Finance RSS, Google News RSS)
- Social (X via DDGS, StockTwits, Reddit, Instagram Graph API)
- Investigations & Syndicate Campaigns (Live store, tip parser, fingerprints)
- Portfolio Holdings
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.intelligence.models import EvidenceItem, EvidenceType, ObservationType

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[2]


class IntelligenceRetriever:
    """Multi-source retriever normalizing Dakota's heterogenous records into verified EvidenceItems."""

    def __init__(self) -> None:
        pass

    def extract_entities(self, query: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Extract tickers, case IDs, channels, and search terms from query and active context."""
        context = context or {}
        active_ticker = str(context.get("ticker") or "").upper().strip()
        active_case = str(context.get("investigation_id") or "").strip()

        # Regex search for Indian stock tickers (uppercase 2-12 letters, optional prefix $)
        found_tickers: list[str] = []
        if active_ticker:
            found_tickers.append(active_ticker)

        # Match potential stock symbols like $RELIANCE, RELIANCE, VARANIUM, INFY, etc.
        matches = re.findall(r"\b\$?([A-Za-z]{2,14})\b", query)
        common_words = {
            "THE", "WHAT", "HOW", "WHY", "WHO", "WHEN", "WHERE", "WHICH", "IS", "ARE", "WAS", "WERE",
            "BE", "BEEN", "DO", "DOES", "DID", "HAVE", "HAS", "HAD", "FOR", "AND", "OR", "NOT", "BUT",
            "IN", "ON", "AT", "TO", "OF", "AS", "BY", "AN", "IT", "ITS", "MY", "OUR", "YOUR", "WE",
            "STOCK", "STOCKS", "SHARE", "SHARES", "EQUITY", "EQUITIES", "FINANCE", "FINANCIAL",
            "TRADING", "INVEST", "INVESTING", "INVESTMENT", "PORTFOLIO", "PORTFOLIOS", "MARKET",
            "NEWS", "RISK", "FIND", "SHOW", "TELL", "ME", "PLEASE", "EXPLAIN", "DEFINE", "MEANING",
            "THREE", "TWO", "FOUR", "FIVE", "SENTENCE", "SENTENCES", "WORD", "WORDS", "BRIEF",
            "SHORT", "CONCISE", "SUMMARY", "SUMMARIZE", "REPORT", "SCORE", "ABOUT", "THIS", "THAT",
            "WITH", "FROM", "COMPARE", "INVESTIGATE", "CAN", "YOU", "LATEST", "EVIDENCE",
            "WATCHLIST", "CHANNEL", "CAMPAIGN", "ALERT",
        }

        # Check universe for valid tickers (batched exact check before fallback prefix/name scan)
        db_path = BASE_DIR / "data" / "dakota.db"
        candidates = []
        seen_cand: set[str] = set()
        for m in matches:
            cand = m.upper().strip()
            if cand not in common_words and len(cand) >= 2 and cand not in found_tickers and cand not in seen_cand:
                seen_cand.add(cand)
                candidates.append(cand)

        if candidates and db_path.exists():
            try:
                from src.market.db_utils import open_sqlite_connection

                conn = open_sqlite_connection(db_path, timeout=5.0, row_factory=None)
                try:
                    cur = conn.cursor()
                    placeholders = ",".join("?" for _ in candidates)
                    exact_rows = cur.execute(
                        f"SELECT ticker FROM stock_assessments WHERE ticker IN ({placeholders})",
                        candidates,
                    ).fetchall()
                    exact_set = {r[0] for r in exact_rows}
                    for cand in candidates:
                        if cand in exact_set and cand not in found_tickers:
                            found_tickers.append(cand)
                            continue
                        if len(found_tickers) >= 6:
                            break
                        search_rows = cur.execute(
                            "SELECT ticker FROM stock_assessments WHERE ticker LIKE ? OR UPPER(name) LIKE ? LIMIT 5",
                            (f"{cand}%", f"%{cand}%"),
                        ).fetchall()
                        for sr in search_rows:
                            if sr[0] not in found_tickers and (sr[0] == cand or cand in sr[0]):
                                found_tickers.append(sr[0])
                                break
                finally:
                    conn.close()
            except Exception as exc:
                logger.debug("Ticker db lookup failed: %s", exc)

        # Case/Investigation ID extraction
        case_id = active_case
        case_match = re.search(r"\b(INV-[A-Za-z0-9\-_]+|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}\b)", query, re.IGNORECASE)
        if case_match:
            case_id = case_match.group(1)

        # Channel extraction
        channel_match = re.search(r"(@[A-Za-z0-9_]+)", query)
        channel = channel_match.group(1) if channel_match else context.get("channel")

        # Intent detection (distinguish general conceptual definitions from user portfolio / forensic queries)
        q_lower = query.lower().strip()
        has_personal_ownership = any(
            w in q_lower
            for w in ["my portfolio", "our portfolio", "my holdings", "holdings", "my stocks", "i own", "invested", "positions"]
        )
        has_conceptual_stem = any(
            q_lower.startswith(prefix) or prefix in q_lower
            for prefix in [
                "explain what ",
                "what is a ",
                "what is an ",
                "what are ",
                "define ",
                "definition of ",
                "meaning of ",
                "difference between ",
                "how does ",
            ]
        )
        has_forensic_target = bool(found_tickers or case_id or channel) or any(
            w in q_lower
            for w in ["campaign", "cartel", "syndicate", "telegram", "risk score", "manipulation", "scam", "tip", "watchlist"]
        )
        is_conceptual = has_conceptual_stem and not has_personal_ownership and not has_forensic_target
        is_portfolio = has_personal_ownership or (
            "portfolio" in q_lower and not is_conceptual
        )
        is_watchlist = (
            context.get("scope") == "watchlist"
            or bool(context.get("watchlist"))
            or any(
                w in q_lower
                for w in [
                    "watchlist", "watch list", "tracked stock", "tracked stocks",
                    "watched stock", "watched stocks", "watchlist stock",
                    "my target", "target price", "approaching target", "my alerts",
                    "why did i receive", "this alert", "need my attention",
                    "needs my attention", "last visit", "what happened to my",
                ]
            )
        ) and not is_conceptual
        is_campaign = any(w in q_lower for w in ["campaign", "cartel", "syndicate", "channel", "telegram group"])
        is_report = any(w in q_lower for w in ["report", "brief", "generate a report", "export"])
        is_compare = any(w in q_lower for w in ["compare", "connection", "difference", "vs", "versus"])

        return {
            "tickers": found_tickers,
            "primary_ticker": found_tickers[0] if found_tickers else None,
            "case_id": case_id,
            "channel": channel,
            "is_conceptual": is_conceptual,
            "is_portfolio": is_portfolio,
            "is_watchlist": is_watchlist,
            "is_campaign": is_campaign,
            "is_report": is_report,
            "is_compare": is_compare,
            "raw_query": query,
        }

    def retrieve(
        self,
        query: str,
        context: dict[str, Any] | None = None,
        max_evidence: int = 15,
    ) -> list[EvidenceItem]:
        """Execute multi-channel retrieval and return a ranked, deduplicated list of EvidenceItems."""
        entities = self.extract_entities(query, context)
        primary_ticker = entities.get("primary_ticker")
        all_tickers = entities.get("tickers") or []
        case_id = entities.get("case_id")
        items: list[EvidenceItem] = []
        counter = 1

        # 1. Market & Risk Retrieval for Identified Tickers
        for ticker in all_tickers[:2]:
            try:
                from src.market.universe_manager import get_or_assess_stock
                stock = get_or_assess_stock(ticker)
                if stock:
                    name = stock.get("name") or ticker
                    score = stock.get("score")
                    band = stock.get("band", "Unknown")
                    verdict = stock.get("verdict", "")
                    price = stock.get("latest_price")
                    change = stock.get("change_pct")

                    snippet = f"Security: {ticker} ({name}) | Segment: {stock.get('segment', 'Main')} | Risk Score: {score}/100 ({band} Risk). Verdict: {verdict}"
                    if price is not None:
                        snippet += f" | Current Price: Rs {price} ({change:+.2f}%)."

                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.MARKET,
                            title=f"Dakota Equities Risk Snapshot — {ticker}",
                            snippet=snippet,
                            source_name="Dakota Risk Engine & SQLite Universe",
                            source_url=f"/stocks/{ticker}",
                            entity_id=ticker,
                            confidence=1.0,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"stock": stock},
                        )
                    )
                    counter += 1

                # Risk Engine breakdown
                from src.engine.risk_engine import assess
                assessed = assess(ticker)
                reasons = assessed.get("reasons") or []
                contributions = assessed.get("contributions") or {}

                breakdown_str = f"Signal contributions: Coordination={contributions.get('coordination', 0)}, Promoter={contributions.get('promoter', 0)}, Footprint={contributions.get('market_footprint', 0)}, Financial={contributions.get('financial_integrity', 0)}, Structure={contributions.get('structure', 0)}. Key signals: " + "; ".join(reasons[:4])

                items.append(
                    EvidenceItem(
                        id=f"E{counter}",
                        type=EvidenceType.REGULATORY,
                        title=f"Dakota 5-Pillar Forensic Breakdown — {ticker}",
                        snippet=breakdown_str,
                        source_name="Dakota Forensic Risk Model",
                        source_url=f"/stocks/{ticker}",
                        entity_id=ticker,
                        confidence=0.95,
                        verified=True,
                        observation_type=ObservationType.DIRECTLY_OBSERVED,
                        metadata={"assessed": assessed},
                    )
                )
                counter += 1

                # 3-Pillar Investment Stance
                from src.market.decision_engine import evaluate_investment_stance
                stance_data = evaluate_investment_stance(ticker)
                if stance_data:
                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.TECHNICAL,
                            title=f"Investment Stance Synthesis — {ticker}",
                            snippet=f"Actionable Stance: {stance_data.get('stance')} | Headline: {stance_data.get('headline')} | Passed Checklist: {stance_data.get('checklist_passed_count')}/{stance_data.get('checklist_total_count')}. Detail: {stance_data.get('subtext', '')}",
                            source_name="Dakota 3-Pillar Decision Engine",
                            source_url=f"/stocks/{ticker}",
                            entity_id=ticker,
                            confidence=0.9,
                            verified=True,
                            observation_type=ObservationType.MODEL_INFERRED,
                            metadata={"stance": stance_data},
                        )
                    )
                    counter += 1

                # 4. QN Quantitative Surveillance Model Retrieval
                try:
                    from src.surveillance.model import qn_inference
                    qn_pred = qn_inference.analyze_ticker(ticker)
                    if qn_pred and qn_pred.is_real_model:
                        qn_snip = (
                            f"QN Quantitative Manipulation Surveillance: Model Version {qn_pred.model_version} | "
                            f"Suspicious Probability: {qn_pred.manipulation_probability*100:.2f}% | "
                            f"Effective Decision Threshold: {qn_pred.effective_threshold*100:.2f}% | "
                            f"Alert Triggered: {'YES' if qn_pred.alert_triggered else 'NO'} ({qn_pred.risk_band} Risk Band). "
                            f"Top factors: {'; '.join(qn_pred.top_factor_reasons[:2])}."
                        )
                        items.append(
                            EvidenceItem(
                                id=f"E{counter}",
                                type=EvidenceType.REGULATORY,
                                title=f"QN Quantitative Manipulation Model — {ticker}",
                                snippet=qn_snip,
                                source_name=f"Dakota QN Surveillance Pipeline ({qn_pred.model_version})",
                                source_url="/surveillance",
                                entity_id=ticker,
                                confidence=qn_pred.confidence,
                                verified=True,
                                observation_type=ObservationType.MODEL_INFERRED,
                                metadata=qn_pred.to_dict(),
                            )
                        )
                        counter += 1
                except Exception as qn_exc:
                    logger.debug("QN retrieval in copilot failed: %s", qn_exc)

                # 5. Official Regulatory Enforcement Orders & Surveillance Flags
                try:
                    from src.surveillance.evidence import evidence_registry
                    events = evidence_registry.get_events_for_ticker(ticker)
                    for ev in events[:2]:
                        ev_snip = (
                            f"Official Regulatory Finding [{ev.label.value}]: {ev.summary} | "
                            f"Authority: {ev.regulator_or_authority} | Order Ref: {ev.order_reference or ev.event_id} | "
                            f"Period: {ev.start_date} to {ev.end_date}. Caveats: {ev.caveats}"
                        )
                        items.append(
                            EvidenceItem(
                                id=f"E{counter}",
                                type=EvidenceType.REGULATORY,
                                title=f"Official Regulatory Enforcement — {ticker} ({ev.regulator_or_authority})",
                                snippet=ev_snip,
                                source_name=f"Official Enforcement Archive ({ev.regulator_or_authority})",
                                source_url=ev.source_url_or_id or "/surveillance",
                                entity_id=ticker,
                                confidence=1.0 if ev.evidence_strength.value == "HIGH" else 0.85,
                                verified=True,
                                observation_type=ObservationType.DIRECTLY_OBSERVED,
                                metadata=ev.to_dict(),
                            )
                        )
                        counter += 1
                except Exception as ev_exc:
                    logger.debug("Evidence registry retrieval in copilot failed: %s", ev_exc)

            except Exception as exc:
                logger.debug("Market retrieval exception for %s: %s", ticker, exc)

        # 2. News Retrieval for Identified Tickers (concurrent across tickers & RSS providers)
        if all_tickers:
            from concurrent.futures import ThreadPoolExecutor
            from src.evidence.news_analyzer import fetch_google_news, fetch_yahoo_news

            news_tickers = all_tickers[:2]

            def _fetch_tk_news(tk: str) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
                y_list, g_list = [], []
                try:
                    y_list = fetch_yahoo_news(tk, max_items=3)
                except Exception as exc:
                    logger.debug("Yahoo news error for %s: %s", tk, exc)
                try:
                    g_list = fetch_google_news(tk, max_items=2)
                except Exception as exc:
                    logger.debug("Google news error for %s: %s", tk, exc)
                return tk, y_list, g_list

            with ThreadPoolExecutor(max_workers=min(4, len(news_tickers))) as pool:
                news_results = list(pool.map(_fetch_tk_news, news_tickers))

            for ticker, yahoo_news, google_news in news_results:
                for article in yahoo_news:
                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.NEWS,
                            title=article.get("headline", ""),
                            snippet=f"Headline: {article.get('headline')} (Published: {article.get('published_at', 'Recent')})",
                            source_name=f"Yahoo Finance RSS ({article.get('source', 'Yahoo')})",
                            source_url=article.get("link"),
                            entity_id=ticker,
                            published_at=article.get("published_at"),
                            confidence=0.9,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"provider": "yahoo"},
                        )
                    )
                    counter += 1

                for article in google_news:
                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.NEWS,
                            title=article.get("headline", ""),
                            snippet=f"Headline: {article.get('headline')} (Source: {article.get('source', 'Google News')})",
                            source_name="Google News RSS",
                            source_url=article.get("link"),
                            entity_id=ticker,
                            published_at=article.get("published_at"),
                            confidence=0.85,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"provider": "google"},
                        )
                    )
                    counter += 1

        # 3. Social Intelligence Retrieval (X, StockTwits)
        for ticker in all_tickers[:1]:
            try:
                from src.connectors.x_api import search_x
                x_res = search_x(ticker, max_results=3)
                if x_res.get("messages"):
                    for msg in x_res["messages"][:2]:
                        items.append(
                            EvidenceItem(
                                id=f"E{counter}",
                                type=EvidenceType.SOCIAL,
                                title=f"Public X/Twitter Discovery for ${ticker}",
                                snippet=f"{msg.get('title', '')}: {msg.get('body', '')}",
                                source_name="X / Twitter (Public Search Discovery via DDGS)",
                                source_url=msg.get("href"),
                                entity_id=ticker,
                                confidence=0.75,
                                verified=False,
                                observation_type=ObservationType.UNVERIFIED_CLAIM,
                                metadata={"platform": "x"},
                            )
                        )
                        counter += 1
            except Exception as exc:
                logger.debug("Social retrieval error for %s: %s", ticker, exc)

        # 4. Live Investigations & Cases Retrieval
        try:
            from src.intake.live_store import load_live_investigations
            live_items = load_live_investigations(limit=100)
            matched_cases = []

            keyword_stopwords = {
                "what", "when", "where", "which", "show", "tell", "news", "risk", "explain",
                "define", "meaning", "stock", "stocks", "market", "portfolio", "portfolios",
                "three", "sentence", "sentences", "about", "with", "from", "this", "that",
                "have", "does", "compare", "summarize", "summary", "please", "short", "brief",
            }
            query_keywords = [
                re.sub(r"[^a-z0-9]", "", w.lower())
                for w in query.split()
            ]
            query_keywords = [w for w in query_keywords if len(w) > 3 and w not in keyword_stopwords]

            for inv in live_items:
                inv_id = str(inv.get("investigation_id", ""))
                inv_ticker = str(inv.get("ticker") or (inv.get("tickers")[0] if inv.get("tickers") else "")).upper()
                inv_channel = str(inv.get("channel") or inv.get("channel_username") or "")
                inv_searchable = " ".join([
                    inv_id,
                    inv_ticker,
                    inv_channel,
                    str(inv.get("raw_text") or inv.get("tip") or inv.get("message") or ""),
                ]).lower()

                is_match = False
                if case_id and (case_id == inv_id or case_id in inv_id):
                    is_match = True
                elif primary_ticker and primary_ticker == inv_ticker:
                    is_match = True
                elif entities.get("channel") and entities.get("channel").lower() in inv_channel.lower():
                    is_match = True
                elif not entities.get("is_conceptual") and query_keywords and any(w in inv_searchable for w in query_keywords):
                    is_match = True

                if is_match:
                    matched_cases.append(inv)
                    if len(matched_cases) >= 4:
                        break

            # If general query and no match, supply latest 2 cases for context
            if not matched_cases and not all_tickers and (entities.get("is_campaign") or "investigation" in query.lower()):
                matched_cases = live_items[:3]

            for inv in matched_cases:
                i_id = inv.get("investigation_id", "LIVE-INV")
                i_ticker = inv.get("ticker") or (inv.get("tickers")[0] if inv.get("tickers") else "General")
                i_channel = inv.get("channel") or inv.get("channel_username") or inv.get("source", "Intake")
                i_markers = inv.get("n_scam_markers", 0)
                i_risk = inv.get("risk", {})
                risk_score = i_risk.get("score") if isinstance(i_risk, dict) else None

                snippet = f"Case {i_id}: Monitored Source '{i_channel}' flagged security {i_ticker}."
                if i_markers:
                    snippet += f" Detected {i_markers} scam marker(s) (urgency/guaranteed returns/VIP funnel)."
                if risk_score:
                    snippet += f" Risk score assessed at {risk_score}/100."

                items.append(
                    EvidenceItem(
                        id=f"E{counter}",
                        type=EvidenceType.INVESTIGATION,
                        title=f"Dakota Case Record — {i_id} ({i_ticker})",
                        snippet=snippet,
                        source_name=f"Dakota Live Intake Feed ({i_channel})",
                        source_url=f"/investigate",
                        entity_id=str(i_ticker),
                        published_at=inv.get("stored_at") or inv.get("telegram_timestamp"),
                        confidence=0.95,
                        verified=True,
                        observation_type=ObservationType.DIRECTLY_OBSERVED,
                        metadata={"case": inv},
                    )
                )
                counter += 1

        except Exception as exc:
            logger.debug("Investigation retrieval error: %s", exc)

        # 5. Portfolio Retrieval (only when user asks about their holdings/portfolio, not generic definitions)
        if entities.get("is_portfolio"):
            try:
                from backend.main import _load_portfolio
                holdings = _load_portfolio()
                if holdings:
                    holdings_summary = []
                    for h in holdings:
                        tk = h.get("ticker", "")
                        qty = h.get("quantity", 0)
                        holdings_summary.append(f"{tk} ({qty} units)")

                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.PORTFOLIO,
                            title="Dakota Active Portfolio Holdings",
                            snippet=f"Current user portfolio contains {len(holdings)} registered position(s): " + ", ".join(holdings_summary),
                            source_name="Dakota Portfolio Store (portfolio.json)",
                            source_url="/portfolio",
                            confidence=1.0,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"holdings": holdings},
                        )
                    )
                    counter += 1
            except Exception as exc:
                logger.debug("Portfolio retrieval error: %s", exc)

        # 5b. Watchlist Intelligence Retrieval (authorized tracked equities, alerts, risk shifts, news)
        if entities.get("is_watchlist"):
            try:
                ctx = context or {}
                if ctx.get("unauthenticated") is True or ctx.get("watchlist_authorized") is False:
                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.MARKET,
                            title="Dakota Watchlist Access Restricted",
                            snippet="Authentication is required to access private watchlist targets and alerts.",
                            source_name="Dakota Authorization Guard",
                            source_url="/stocks",
                            confidence=1.0,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"authorized": False},
                        )
                    )
                    counter += 1
                else:
                    from src.market.watchlist_intelligence import build_watchlist_intelligence_context

                    authorized_owner = str(ctx.get("authorized_owner_id") or "default").strip() or "default"
                    requested_owner = ctx.get("requested_owner_id") or ctx.get("watchlist_owner_id")
                    if requested_owner and str(requested_owner).strip() != authorized_owner:
                        logger.warning(
                            "Blocked cross-user watchlist retrieval attempt: authorized=%s requested=%s",
                            authorized_owner,
                            requested_owner,
                        )
                    wl_ctx = build_watchlist_intelligence_context(
                        include_news=True,
                        max_tickers=8,
                        owner_id=authorized_owner,
                    )
                    wl_items = wl_ctx.get("items", [])
                if not wl_items:
                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.MARKET,
                            title="Dakota Watchlist Status — Empty Watchlist",
                            snippet=(
                                "The user's authorized watchlist currently contains 0 tracked equities. "
                                "No watchlist price targets, alerts, or ticker events are available until stocks are added at /stocks."
                            ),
                            source_name="Dakota Watchlist Store (sqlite:dakota.db)",
                            source_url="/stocks",
                            confidence=1.0,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"watchlist_count": 0, "data_freshness": "fresh"},
                        )
                    )
                    counter += 1
                else:
                    fresh_sum = wl_ctx.get("freshness_summary", {})
                    approaching = [
                        w["ticker"]
                        for w in wl_items
                        if (w.get("target_proximity") or {}).get("approaching")
                    ]
                    risk_movers = [
                        f"{w['ticker']} ({w['score_change']:+.1f} pts)"
                        for w in wl_items
                        if w.get("score_change") and abs(float(w["score_change"])) >= 5.0
                    ]
                    overview_parts = [
                        f"Authorized watchlist tracks {wl_ctx.get('count', len(wl_items))} equity(ies): "
                        + ", ".join(w["ticker"] for w in wl_items) + ".",
                        f"Freshness breakdown: {fresh_sum.get('fresh', 0)} fresh, {fresh_sum.get('cached', 0)} cached, "
                        f"{fresh_sum.get('stale', 0)} stale, {fresh_sum.get('unavailable', 0)} unavailable.",
                    ]
                    if approaching:
                        overview_parts.append("Approaching targets (<=3%): " + ", ".join(approaching) + ".")
                    if risk_movers:
                        overview_parts.append("Significant risk score shifts: " + ", ".join(risk_movers) + ".")

                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.MARKET,
                            title="Dakota Authorized Watchlist Intelligence Overview",
                            snippet=" ".join(overview_parts),
                            source_name="Dakota Watchlist Intelligence Engine",
                            source_url="/stocks",
                            published_at=wl_ctx.get("as_of"),
                            confidence=1.0,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                            metadata={"freshness_summary": fresh_sum, "owner_id": authorized_owner},
                        )
                    )
                    counter += 1

                    for w in wl_items[:6]:
                        tk = w["ticker"]
                        price_txt = f"Rs {w['latest_price']:,.2f}" if w.get("latest_price") is not None else "Unavailable"
                        chg_txt = f" ({w['change_pct']:+.2f}%)" if w.get("change_pct") is not None else ""
                        fresh = w.get("data_freshness", "cached")
                        prox = w.get("target_proximity") or {}
                        targets_parts = []
                        if w.get("target_price") is not None:
                            dist = prox.get("target_distance_pct")
                            targets_parts.append(f"Target Rs {w['target_price']:,.2f}" + (f" ({dist:+.2f}% away)" if dist is not None else ""))
                        if w.get("alert_above") is not None:
                            targets_parts.append(f"AlertAbove Rs {w['alert_above']:,.2f}" + (" [TRIGGERED]" if w.get("above_triggered") else ""))
                        if w.get("alert_below") is not None:
                            targets_parts.append(f"AlertBelow Rs {w['alert_below']:,.2f}" + (" [TRIGGERED]" if w.get("below_triggered") else ""))
                        target_str = "; ".join(targets_parts) if targets_parts else "No price targets set"

                        sc = w.get("score")
                        sc_chg = w.get("score_change")
                        risk_str = f"Risk {sc}/100 ({w.get('band', 'Unknown')})" if sc is not None else "Risk unassessed"
                        if sc_chg:
                            risk_str += f", delta {float(sc_chg):+.1f} pts ({w.get('change_reason') or 'updated'})"

                        news_list = w.get("news") or []
                        if news_list:
                            news_str = "News: " + " | ".join(n.get("headline", "") for n in news_list[:2])
                        elif w.get("news_status") == "unavailable":
                            news_str = "News: feed unavailable (offline or provider error)"
                        else:
                            news_str = "News: no recent headlines retrieved"

                        items.append(
                            EvidenceItem(
                                id=f"E{counter}",
                                type=EvidenceType.MARKET,
                                title=f"Watchlist Snapshot — {tk} ({w.get('name') or tk})",
                                snippet=(
                                    f"Price: {price_txt}{chg_txt} [freshness: {fresh}] | "
                                    f"{risk_str} | {target_str} | {news_str}."
                                ),
                                source_name=f"Dakota Watchlist & Market Cache ({fresh})",
                                source_url=f"/stocks/{tk}",
                                entity_id=tk,
                                published_at=w.get("market_data_as_of") or w.get("updated_at"),
                                confidence=0.95 if fresh != "unavailable" else 0.6,
                                verified=True,
                                observation_type=ObservationType.DIRECTLY_OBSERVED,
                                metadata={"watchlist_item": w, "data_freshness": fresh},
                            )
                        )
                        counter += 1

                    # Add persisted monitoring events (including changes since last visit)
                    try:
                        from src.market.watchlist_monitor import (
                            get_notification_preferences,
                            list_monitoring_events,
                        )
                        prefs = get_notification_preferences(authorized_owner)
                        last_visit = prefs.get("last_visited_at")
                        since_filter = last_visit if ("last visit" in query.lower() and last_visit) else None
                        mon_events = list_monitoring_events(
                            owner_id=authorized_owner,
                            since_iso=since_filter,
                            limit=6,
                        )
                        for mev in mon_events:
                            if counter > max_evidence:
                                break
                            prev_txt = f" | Previous: {mev['previous_value']}" if mev.get("previous_value") else ""
                            curr_txt = f" | Current: {mev['current_value']}" if mev.get("current_value") else ""
                            items.append(
                                EvidenceItem(
                                    id=f"E{counter}",
                                    type=EvidenceType.MARKET,
                                    title=f"Monitoring Event [{mev['severity'].upper()}] — {mev['ticker']}: {mev['title']}",
                                    snippet=(
                                        f"[{mev['event_type']}] {mev['explanation']}{prev_txt}{curr_txt} "
                                        f"(Detected: {mev['detected_at']} | Freshness: {mev['data_freshness']} | "
                                        f"Reviewed: {'Yes' if mev['reviewed'] else 'No'})"
                                    ),
                                    source_name=str(mev.get("source") or "Dakota Watchlist Monitor"),
                                    source_url=f"/stocks/{mev['ticker']}",
                                    entity_id=mev["ticker"],
                                    published_at=mev.get("detected_at"),
                                    confidence=0.95,
                                    verified=True,
                                    observation_type=ObservationType.DIRECTLY_OBSERVED,
                                    metadata={"monitoring_event": mev, "data_freshness": mev.get("data_freshness")},
                                )
                            )
                            counter += 1
                    except Exception as mon_exc:
                        logger.debug("Monitoring events retrieval error: %s", mon_exc)

                    # Add top watchlist alerts / news / regulatory events
                    for ev in wl_ctx.get("events", [])[:4]:
                        if counter > max_evidence:
                            break
                        ev_type_map = {
                            "news": EvidenceType.NEWS,
                            "regulatory_event": EvidenceType.REGULATORY,
                            "risk_change": EvidenceType.REGULATORY,
                            "price_alert": EvidenceType.MARKET,
                            "price_move": EvidenceType.MARKET,
                        }
                        items.append(
                            EvidenceItem(
                                id=f"E{counter}",
                                type=ev_type_map.get(ev.get("event_type", ""), EvidenceType.MARKET),
                                title=ev.get("title") or f"Watchlist Event — {ev.get('ticker')}",
                                snippet=f"[{ev.get('event_type')}] {ev.get('summary')} (Freshness: {ev.get('data_freshness')})",
                                source_name=str(ev.get("source") or "Dakota Watchlist Event"),
                                source_url=f"/stocks/{ev.get('ticker')}",
                                entity_id=ev.get("ticker"),
                                published_at=ev.get("timestamp"),
                                confidence=0.9,
                                verified=True,
                                observation_type=ObservationType.DIRECTLY_OBSERVED,
                                metadata={"event": ev, "data_freshness": ev.get("data_freshness")},
                            )
                        )
                        counter += 1
            except Exception as exc:
                logger.debug("Watchlist retrieval error: %s", exc)

        # 6. Fallback if no specific entity was found: Query stock screener for broad match
        if not items and not entities.get("is_conceptual") and len(query.strip()) >= 2:
            try:
                from src.market.universe_manager import query_stocks
                res = query_stocks(search=query[:20], limit=3)
                for s in res.get("stocks", []):
                    items.append(
                        EvidenceItem(
                            id=f"E{counter}",
                            type=EvidenceType.MARKET,
                            title=f"Market Match: {s['ticker']} — {s.get('name', '')}",
                            snippet=f"Ticker: {s['ticker']} | Risk Score: {s.get('score', '—')} | Band: {s.get('band', 'N/A')} | Price: Rs {s.get('latest_price', '—')}",
                            source_name="Dakota Universe Screener",
                            source_url=f"/stocks/{s['ticker']}",
                            entity_id=s['ticker'],
                            confidence=0.85,
                            verified=True,
                            observation_type=ObservationType.DIRECTLY_OBSERVED,
                        )
                    )
                    counter += 1
            except Exception:
                pass

        return items[:max_evidence]
