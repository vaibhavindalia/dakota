"""Build Dakota's combined stock-market manipulation + historical news dataset.

Reads (non-destructively):
  - data/research/news_raw_checkpoint.jsonl (collected historical news)
  - data/market_history.csv (stock OHLCV, delivery_pct, ISIN, BSE code)
  - config/universe.csv & data/surveillance/universe_500.json
  - data/surveillance/manipulation_evidence_registry.json
  - data/research/dataset_inventory.csv & enriched_evidence.json

Writes derived outputs to data/research/combined/ (without modifying originals
and without creating train/val/test splits yet):
  - news_dataset_cleaned.csv              (strictly filtered, per-ticker deduped news)
  - combined_manipulation_news_events.csv (event/stock-record dataset w/ preserved stock, labels, URLs)
  - combined_news_stock_links.csv         (article-level point-in-time joined pairs)
  - combined_event_manifest.jsonl         (validated against src/research/event_dataset.py)
  - merge_audit_report.json               (matched, unmatched, missing & anti-leakage audit)

Usage:
    python scripts/research/build_combined_dataset.py
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.collect_historical_news as chn
from src.research.event_dataset import SCHEMA_VERSION, validate_manifest
from src.surveillance.evidence import EvidenceRegistry, ManipulationLabel

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
UNIVERSE_72_CSV = ROOT / "config" / "universe.csv"
UNIVERSE_500_JSON = ROOT / "data" / "surveillance" / "universe_500.json"
MARKET_HISTORY_CSV = ROOT / "data" / "market_history.csv"
REGISTRY_JSON = ROOT / "data" / "surveillance" / "manipulation_evidence_registry.json"
NEWS_CHECKPOINT_JSONL = ROOT / "data" / "research" / "news_raw_checkpoint.jsonl"
DATASET_INVENTORY_CSV = ROOT / "data" / "research" / "dataset_inventory.csv"
ENRICHED_EVIDENCE_JSON = ROOT / "data" / "research" / "enriched_evidence.json"
DEFAULT_OUT_DIR = ROOT / "data" / "research" / "combined"

# Align with src/surveillance/dataset_builder.py 2026 observation slices
SURVEILLANCE_2026_SLICES: tuple[str, ...] = ("2026-04-15", "2026-09-30")
NEWS_COVERAGE_START_UTC = datetime(2025, 11, 30, 0, 0, 0, tzinfo=timezone.utc)
NEWS_COVERAGE_END_UTC = datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc)

# ---------------------------------------------------------------------------
# Canonical ticker & noise rules
# ---------------------------------------------------------------------------
TICKER_ALIASES: dict[str, str] = {
    "VARANIUM": "CLOUD",
    "M_M": "M&M",
    "BRIGHTCOM": "BCG",
    "ALOKTEXT": "ALOKINDS",
    "RUCHISOYA": "PATANJALI",
    "SADHNABROAD": "SADHNANIQ",
}

NON_EQUITY_TICKERS: frozenset[str] = frozenset({
    "UNKNOWN", "CRUDE_OIL", "GOLD", "INFLATION", "NIFTY_50", "RBI_RATE", "SENSEX",
})

EXTRA_GENERIC_STOPWORDS: frozenset[str] = frozenset({
    "coal", "steel", "cement", "chemicals", "natural", "baroda",
    "motors", "catering", "tourism", "railway", "mobile", "route", "shop",
    "retail", "platforms", "events", "media", "aerial", "recycling", "studio",
    "depository", "central", "commerce", "avenue", "supermarts", "pharmaceutical",
    "consultancy", "national", "punjab", "auto", "hero", "grid", "bharat",
    "petroleum", "communications", "laboratories", "axis", "ports", "green",
})

_NOISE_HEADLINE_RE = re.compile(
    r"(freejobalert|assistant manager recruitment|recruitment \d{4}.*apply online|"
    r"pomerantz law firm|investor alert:.*reminds investors|"
    r"thoroughbred championship series|bharat coking coal)",
    re.IGNORECASE,
)

_TICKER_SPECIFIC_NOISE: dict[str, re.Pattern[str]] = {
    "RELIANCE": re.compile(r"reliance infrastructure", re.IGNORECASE),
    "TRIDENT": re.compile(r"trident growth partners", re.IGNORECASE),
}

_PUBLISHER_SUFFIX_RE = re.compile(r"\s*[-\u2013\u2014|]\s*[\w./:][\w\s./:]{0,45}$")


def canonical_ticker(ticker: str) -> str:
    """Normalize known alias tickers (e.g., VARANIUM -> CLOUD, M_M -> M&M)."""
    t = (ticker or "").strip().upper()
    return TICKER_ALIASES.get(t, t)


def parse_utc(raw: str | None, *, date_only_ist_close: bool = True) -> datetime | None:
    """Parse an ISO timestamp or YYYY-MM-DD date string to timezone-aware UTC.

    Date-only cutoffs default to 15:30:00+05:30 (10:00:00 UTC) matching Indian
    equity market close per RESEARCH_EVENT_DATASET.md.
    """
    if not raw or not str(raw).strip():
        return None
    s = str(raw).strip()
    if len(s) == 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        base = datetime.strptime(s, "%Y-%m-%d")
        if date_only_ist_close:
            ist = timezone(timedelta(hours=5, minutes=30))
            return base.replace(hour=15, minute=30, second=0, tzinfo=ist).astimezone(timezone.utc)
        return base.replace(tzinfo=timezone.utc)
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = chn._parse_date(s)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _strip_publisher_suffix(headline: str) -> str:
    """Remove trailing ' - Publisher' so publisher names (e.g., 'ETV Bharat') don't trigger matches."""
    return _PUBLISHER_SUFFIX_RE.sub("", headline).strip()


def _strict_is_relevant(
    headline: str,
    summary: str,
    provider: str,
    company: chn.Company,
) -> tuple[bool, str]:
    """Apply strict relevance & noise filtering to a collected news article."""
    if _NOISE_HEADLINE_RE.search(headline):
        return False, "noise_pattern"
    ts_pat = _TICKER_SPECIFIC_NOISE.get(company.ticker.upper())
    if ts_pat and ts_pat.search(headline):
        return False, "noise_pattern"

    clean_hl = _strip_publisher_suffix(headline)
    orig_stop = chn._NAME_STOPWORDS
    try:
        chn._NAME_STOPWORDS = orig_stop | EXTRA_GENERIC_STOPWORDS
        words, phrases = chn._relevance_tokens(company)
        if chn._match_any_identifier(clean_hl.lower(), clean_hl, words, phrases, company):
            return True, "ok_headline"

        if any(kw in clean_hl.lower() for kw in chn._REGULATORY_KEYWORDS):
            combined_l = (clean_hl + " " + summary).lower()
            combined_r = clean_hl + " " + summary
            if chn._match_any_identifier(combined_l, combined_r, words, phrases, company):
                return True, "ok_regulatory_summary"

        if provider == "yahoo_finance":
            sm_l = summary.lower()
            if any(p in sm_l for p in phrases):
                return True, "ok_yf_phrase_summary"
            non_ticker_words = {w for w in words if w != company.ticker.lower()}
            if any(re.search(r"\b" + re.escape(w) + r"\b", sm_l) for w in non_ticker_words):
                return True, "ok_yf_word_summary"
            return False, "weak_yf_summary"

        if chn._match_any_identifier(summary.lower(), summary, words, phrases, company):
            return True, "ok_summary"
    finally:
        chn._NAME_STOPWORDS = orig_stop

    return False, "weak_token_rejected"


# ---------------------------------------------------------------------------
# Step 1: Clean & per-ticker deduplicate news
# ---------------------------------------------------------------------------
CLEANED_NEWS_FIELDS = [
    "canonical_ticker", "raw_ticker", "company_name", "exchange",
    "headline", "url", "publisher", "published_at_utc", "published_date",
    "summary", "provider", "url_hash", "event_day_key", "is_regulatory_news",
]


def clean_and_dedup_news(
    checkpoint_path: Path,
    universe_companies: list[chn.Company],
    out_csv: Path,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Re-filter raw checkpoint news cleanly and deduplicate per canonical_ticker."""
    raw_articles = chn._load_all_from_checkpoint(checkpoint_path)
    company_map = {c.ticker.upper(): c for c in universe_companies}

    drop_reasons: Counter[str] = Counter()
    kept_articles: list[tuple[str, chn.Article]] = []

    for art in raw_articles:
        c_ticker = canonical_ticker(art.ticker)
        comp = company_map.get(art.ticker.upper()) or company_map.get(c_ticker)
        if comp is None:
            drop_reasons["unknown_company"] += 1
            continue
        ok, reason = _strict_is_relevant(art.headline, art.summary, art.provider, comp)
        if not ok:
            drop_reasons[reason] += 1
            continue
        kept_articles.append((c_ticker, art))

    seen_per_ticker: dict[str, set[str]] = defaultdict(set)
    accepted_hl: dict[str, list[tuple[str, datetime | None]]] = defaultdict(list)
    accepted_toks: dict[str, list[tuple[frozenset[str], datetime | None]]] = defaultdict(list)

    deduped: list[dict[str, str]] = []
    dup_removed = 0

    for c_ticker, art in kept_articles:
        if art.url_hash in seen_per_ticker[c_ticker]:
            dup_removed += 1
            continue

        dt = parse_utc(art.published_at) or parse_utc(art.published_at_raw)
        if dt is None:
            drop_reasons["invalid_date"] += 1
            continue

        norm_hl = chn._normalize_headline(art.headline)
        if norm_hl and any(
            p_norm == norm_hl and chn._dates_close(dt, p_dt)
            for p_norm, p_dt in accepted_hl[c_ticker]
        ):
            dup_removed += 1
            continue

        toks = chn._headline_tokens(norm_hl)
        if any(
            chn._dates_close(dt, p_dt) and chn._jaccard(toks, p_toks) >= chn._JACCARD_THRESHOLD
            for p_toks, p_dt in accepted_toks[c_ticker]
        ):
            dup_removed += 1
            continue

        seen_per_ticker[c_ticker].add(art.url_hash)
        if norm_hl:
            accepted_hl[c_ticker].append((norm_hl, dt))
        accepted_toks[c_ticker].append((toks, dt))

        pub_date = dt.strftime("%Y-%m-%d")
        is_reg = any(kw in art.headline.lower() for kw in chn._REGULATORY_KEYWORDS)
        deduped.append({
            "canonical_ticker": c_ticker,
            "raw_ticker": art.ticker,
            "company_name": art.company_name,
            "exchange": art.exchange,
            "headline": art.headline,
            "url": art.url,
            "publisher": art.publisher,
            "published_at_utc": dt.isoformat(),
            "published_date": pub_date,
            "summary": art.summary,
            "provider": art.provider,
            "url_hash": art.url_hash,
            "event_day_key": f"{c_ticker}|{pub_date}",
            "is_regulatory_news": str(is_reg),
        })

    _write_csv_atomic(deduped, CLEANED_NEWS_FIELDS, out_csv)

    stats = {
        "raw_checkpoint_articles": len(raw_articles),
        "dropped_by_strict_filter": dict(drop_reasons),
        "total_dropped_noise": sum(drop_reasons.values()),
        "per_ticker_duplicates_removed": dup_removed,
        "cleaned_unique_articles": len(deduped),
        "unique_canonical_tickers_with_news": len({r["canonical_ticker"] for r in deduped}),
    }
    return deduped, stats


# ---------------------------------------------------------------------------
# Step 2: Load stock data & metadata
# ---------------------------------------------------------------------------
def _load_universe_meta() -> dict[str, dict[str, str]]:
    """Load universe metadata keyed by canonical_ticker."""
    meta: dict[str, dict[str, str]] = {}
    with open(UNIVERSE_72_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ct = canonical_ticker(row["ticker"])
            if ct not in meta:
                meta[ct] = {
                    "company_name": row["name"],
                    "exchange": row["exchange"],
                    "segment": row["segment"],
                }
    if UNIVERSE_500_JSON.exists():
        u500 = json.loads(UNIVERSE_500_JSON.read_text(encoding="utf-8")).get("equities", [])
        for eq in u500:
            ct = canonical_ticker(eq["ticker"])
            if ct not in meta:
                meta[ct] = {
                    "company_name": eq.get("name", ct),
                    "exchange": eq.get("exchange", "NSE"),
                    "segment": eq.get("segment", "main"),
                }
    return meta


def _load_market_history(path: Path) -> dict[str, list[tuple[datetime, dict[str, str]]]]:
    """Load market_history.csv rows keyed by canonical_ticker with EOD UTC timestamps."""
    by_ticker: dict[str, list[tuple[datetime, dict[str, str]]]] = defaultdict(list)
    if not path.exists():
        return by_ticker
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ct = canonical_ticker(row.get("ticker", ""))
            dt = parse_utc(row.get("trade_date"), date_only_ist_close=True)
            if ct and dt is not None:
                by_ticker[ct].append((dt, row))
    for ct in by_ticker:
        by_ticker[ct].sort(key=lambda pair: pair[0])
    return by_ticker


# ---------------------------------------------------------------------------
# Step 3: Build surveillance & annotation records (unsplit)
# ---------------------------------------------------------------------------
def build_surveillance_records(
    registry: EvidenceRegistry,
    universe_meta: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """Build rows for all 18 registry events + 2026 observation windows (unsplit)."""
    records: list[dict[str, Any]] = []

    for ev in registry.list_events():
        ct = canonical_ticker(ev.ticker)
        start_utc = parse_utc(ev.start_date, date_only_ist_close=False)
        cutoff_utc = parse_utc(ev.end_date, date_only_ist_close=True)
        label_utc = parse_utc(ev.publication_date, date_only_ist_close=True)
        meta = universe_meta.get(ct, {})

        records.append({
            "record_source": "surveillance_event",
            "record_id": ev.event_id,
            "group_id": ev.event_id,
            "canonical_ticker": ct,
            "raw_ticker": ev.ticker,
            "company_name": ev.company_name,
            "exchange": ev.exchange,
            "segment": meta.get("segment", "main"),
            "event_start_utc": start_utc.isoformat() if start_utc else "",
            "cutoff_at_utc": cutoff_utc.isoformat() if cutoff_utc else "",
            "manipulation_label": ev.label.value,
            "behavior_category": ev.behavior_category.value,
            "evidence_strength": ev.evidence_strength.value,
            "label_available_at_utc": label_utc.isoformat() if label_utc else "",
            "label_source_url": ev.source_url_or_id or "",
            "label_authority": ev.regulator_or_authority or "",
            "human_reviewed_label": ev.label.value,
            "review_status": ev.reviewer_status,
            "channel": "",
            "message_type": "",
            "corroboration_status": "",
            "has_market_telemetry": "",
            "latest_price": "",
            "volume": "",
            "delivery_pct": "",
            "is_primary_confirmed": ev.label == ManipulationLabel.CONFIRMED_MANIPULATION,
        })

    uni_tickers: list[str] = []
    seen_ct: set[str] = set()
    with open(UNIVERSE_72_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ct = canonical_ticker(row["ticker"])
            if ct not in seen_ct:
                seen_ct.add(ct)
                uni_tickers.append(ct)

    for ct in uni_tickers:
        meta = universe_meta.get(ct, {})
        for as_of in SURVEILLANCE_2026_SLICES:
            label, ev = registry.get_ticker_label_as_of(ct, as_of)
            cutoff_utc = parse_utc(as_of, date_only_ist_close=True)
            assert cutoff_utc is not None
            start_utc = cutoff_utc - timedelta(days=90)
            label_utc = parse_utc(ev.publication_date, date_only_ist_close=True) if ev else cutoff_utc

            records.append({
                "record_source": "surveillance_window_2026",
                "record_id": f"WIN-{ct}-{as_of.replace('-', '')}",
                "group_id": ev.event_id if ev else f"CTRL-{ct}",
                "canonical_ticker": ct,
                "raw_ticker": ct,
                "company_name": meta.get("company_name", ct),
                "exchange": meta.get("exchange", "NSE"),
                "segment": meta.get("segment", "main"),
                "event_start_utc": start_utc.isoformat(),
                "cutoff_at_utc": cutoff_utc.isoformat(),
                "manipulation_label": label.value,
                "behavior_category": ev.behavior_category.value if ev else "none_detected",
                "evidence_strength": ev.evidence_strength.value if ev else "UNKNOWN",
                "label_available_at_utc": label_utc.isoformat() if label_utc else "",
                "label_source_url": (ev.source_url_or_id or "") if ev else "",
                "label_authority": (ev.regulator_or_authority or "") if ev else "",
                "human_reviewed_label": label.value if ev else "NO_KNOWN_CONFIRMED_CASE",
                "review_status": ev.reviewer_status if ev else "UNFLAGGED_CONTROL",
                "channel": "",
                "message_type": "",
                "corroboration_status": "",
                "has_market_telemetry": "",
                "latest_price": "",
                "volume": "",
                "delivery_pct": "",
                "is_primary_confirmed": False,
            })

    return records


def build_annotation_records(universe_meta: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """Load the 82 live Telegram/evidence records with original telemetry & source metadata."""
    enriched_map: dict[str, dict[str, Any]] = {}
    if ENRICHED_EVIDENCE_JSON.exists():
        ee = json.loads(ENRICHED_EVIDENCE_JSON.read_text(encoding="utf-8"))
        for r in ee.get("records", ee) if isinstance(ee, dict) else ee:
            enriched_map[r["record_id"]] = r

    records: list[dict[str, Any]] = []
    with open(DATASET_INVENTORY_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rid = row["record_id"]
            raw_t = (row.get("ticker") or "UNKNOWN").strip()
            ct = canonical_ticker(raw_t)
            is_non_equity = ct in NON_EQUITY_TICKERS
            cutoff_utc = parse_utc(row.get("timestamp"))
            meta = universe_meta.get(ct, {})
            ee = enriched_map.get(rid, {})
            telem = ee.get("market_telemetry") or {}
            src_urls = [s.get("url", "") for s in (ee.get("sources") or []) if isinstance(s, dict) and s.get("url")]

            records.append({
                "record_source": "annotation_inventory",
                "record_id": rid,
                "group_id": row.get("duplicate_group") or rid,
                "canonical_ticker": ct,
                "raw_ticker": raw_t,
                "company_name": meta.get("company_name", raw_t),
                "exchange": meta.get("exchange", "UNKNOWN" if is_non_equity else "NSE"),
                "segment": "non_equity" if is_non_equity else meta.get("segment", "main"),
                "event_start_utc": cutoff_utc.isoformat() if cutoff_utc else "",
                "cutoff_at_utc": cutoff_utc.isoformat() if cutoff_utc else "",
                "manipulation_label": "UNLABELED_LIVE_TIP",
                "behavior_category": row.get("message_type") or "",
                "evidence_strength": "UNKNOWN",
                "label_available_at_utc": "",
                "label_source_url": src_urls[0] if src_urls else "",
                "label_authority": row.get("channel") or "",
                "human_reviewed_label": row.get("human_reviewed_label") or "",
                "review_status": row.get("review_status") or "pending",
                "channel": row.get("channel") or "",
                "message_type": row.get("message_type") or "",
                "corroboration_status": ee.get("corroboration_status") or "",
                "has_market_telemetry": row.get("has_market_telemetry") or "",
                "latest_price": "" if telem.get("latest_price") is None else str(telem["latest_price"]),
                "volume": "" if telem.get("volume") is None else str(telem["volume"]),
                "delivery_pct": "" if telem.get("delivery_pct") is None else str(telem["delivery_pct"]),
                "is_primary_confirmed": False,
            })

    return records


# ---------------------------------------------------------------------------
# Step 4: Leakage-safe news & stock alignment
# ---------------------------------------------------------------------------
def attach_leakage_safe_features(
    records: list[dict[str, Any]],
    cleaned_news: list[dict[str, str]],
    market_history: dict[str, list[tuple[datetime, dict[str, str]]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Attach strictly pre-cutoff news and stock data (<= cutoff_at_utc)."""
    news_by_ticker: dict[str, list[tuple[datetime, dict[str, str]]]] = defaultdict(list)
    for item in cleaned_news:
        dt = parse_utc(item["published_at_utc"])
        if dt is not None:
            news_by_ticker[item["canonical_ticker"]].append((dt, item))
    for t in news_by_ticker:
        news_by_ticker[t].sort(key=lambda pair: pair[0])

    news_leaked = 0
    stock_leaked = 0
    matched_news_records = 0
    matched_stock_records = 0
    status_counts: Counter[str] = Counter()
    stock_status_counts: Counter[str] = Counter()
    link_rows: list[dict[str, Any]] = []

    matched_record_ids: list[str] = []
    unmatched_records: list[dict[str, str]] = []
    missing_stock_tickers: set[str] = set()
    missing_news_tickers: set[str] = set()
    used_news_tickers: set[str] = set()

    for rec in records:
        ct = rec["canonical_ticker"]
        cutoff_utc = parse_utc(rec["cutoff_at_utc"])

        # --- Stock alignment (published/trade_date <= cutoff_at_utc) ---
        mh_list = market_history.get(ct, [])
        pre_stock: list[tuple[datetime, dict[str, str]]] = []
        post_stock_excl = 0
        if ct not in NON_EQUITY_TICKERS and cutoff_utc is not None:
            for sdt, srow in mh_list:
                if sdt <= cutoff_utc:
                    pre_stock.append((sdt, srow))
                else:
                    post_stock_excl += 1
        for sdt, _ in pre_stock:
            if cutoff_utc is not None and sdt > cutoff_utc:
                stock_leaked += 1

        if pre_stock:
            matched_stock_records += 1
            _, srow = pre_stock[-1]
            stock_status = "matched"
            stock_fields = {
                "stock_match_status": stock_status,
                "isin": srow.get("isin") or "",
                "stock_trade_date": srow.get("trade_date") or "",
                "stock_open": srow.get("open") or "",
                "stock_high": srow.get("high") or "",
                "stock_low": srow.get("low") or "",
                "stock_close": srow.get("close") or "",
                "stock_previous_close": srow.get("previous_close") or "",
                "stock_volume": srow.get("volume") or "",
                "stock_delivery_pct": srow.get("delivery_pct") or "",
                "stock_price_band": srow.get("price_band") or "",
                "stock_source_file": srow.get("source_bhavcopy") or "",
                "post_cutoff_stock_excluded": post_stock_excl,
            }
        else:
            if ct in NON_EQUITY_TICKERS:
                stock_status = "non_equity_unmapped"
            elif post_stock_excl > 0:
                stock_status = "only_post_cutoff_stock_available"
            else:
                stock_status = "missing_stock_data"
                missing_stock_tickers.add(ct)
            stock_fields = {
                "stock_match_status": stock_status,
                "isin": "",
                "stock_trade_date": "",
                "stock_open": "",
                "stock_high": "",
                "stock_low": "",
                "stock_close": "",
                "stock_previous_close": "",
                "stock_volume": "",
                "stock_delivery_pct": "",
                "stock_price_band": "",
                "stock_source_file": "",
                "post_cutoff_stock_excluded": post_stock_excl,
            }
        stock_status_counts[stock_status] += 1

        # --- News alignment (published_at_utc <= cutoff_at_utc) ---
        if ct in NON_EQUITY_TICKERS:
            status = "non_equity_unmapped"
            in_cov = False
        elif cutoff_utc is None or cutoff_utc < NEWS_COVERAGE_START_UTC:
            status = "pre_news_coverage_period"
            in_cov = False
        else:
            in_cov = True
            status = "matched" if news_by_ticker.get(ct) else "no_news_in_window"
            if status == "no_news_in_window":
                missing_news_tickers.add(ct)

        candidates = news_by_ticker.get(ct, []) if in_cov and cutoff_utc is not None else []
        pre_cutoff: list[tuple[datetime, dict[str, str]]] = []
        post_cutoff_excluded = 0
        for dt, item in candidates:
            if dt <= cutoff_utc:
                pre_cutoff.append((dt, item))
            else:
                post_cutoff_excluded += 1

        for dt, _ in pre_cutoff:
            if cutoff_utc is not None and dt > cutoff_utc:
                news_leaked += 1

        if pre_cutoff:
            matched_news_records += 1
            used_news_tickers.add(ct)
            matched_record_ids.append(rec["record_id"])
            status = "matched"
        else:
            if status == "matched":
                # Ticker has news, but all of it occurred strictly AFTER this record's cutoff
                status = "only_post_cutoff_news"
            unmatched_records.append({
                "record_id": rec["record_id"],
                "record_source": rec["record_source"],
                "canonical_ticker": ct,
                "reason": status,
            })
        status_counts[status] += 1

        w7 = [x for dt, x in pre_cutoff if cutoff_utc - timedelta(days=7) <= dt <= cutoff_utc]
        w30 = [x for dt, x in pre_cutoff if cutoff_utc - timedelta(days=30) <= dt <= cutoff_utc]
        w90 = [x for dt, x in pre_cutoff if cutoff_utc - timedelta(days=90) <= dt <= cutoff_utc]

        distinct_days_30d = len({x["published_date"] for x in w30})
        reg_90d = sum(1 for x in w90 if x["is_regulatory_news"] == "True")

        preserved_articles = [
            {
                "url_hash": x["url_hash"],
                "published_at_utc": x["published_at_utc"],
                "headline": x["headline"],
                "url": x["url"],
                "publisher": x["publisher"],
                "provider": x["provider"],
            }
            for _, x in pre_cutoff[-25:]
        ]
        latest_item = pre_cutoff[-1][1] if pre_cutoff else {}

        for dt, x in pre_cutoff:
            days_before = round((cutoff_utc - dt).total_seconds() / 86400.0, 2) if cutoff_utc else 0.0
            link_rows.append({
                "record_source": rec["record_source"],
                "record_id": rec["record_id"],
                "group_id": rec["group_id"],
                "canonical_ticker": ct,
                "cutoff_at_utc": rec["cutoff_at_utc"],
                "manipulation_label": rec["manipulation_label"],
                "url_hash": x["url_hash"],
                "headline": x["headline"],
                "url": x["url"],
                "publisher": x["publisher"],
                "published_at_utc": x["published_at_utc"],
                "provider": x["provider"],
                "is_regulatory_news": x["is_regulatory_news"],
                "days_before_cutoff": days_before,
            })

        rec.update(stock_fields)
        rec.update({
            "news_match_status": status,
            "news_in_coverage_window": str(in_cov),
            "news_count_7d": len(w7),
            "news_count_30d": len(w30),
            "news_count_90d": len(w90),
            "news_count_total_pre_cutoff": len(pre_cutoff),
            "news_distinct_days_30d": distinct_days_30d,
            "regulatory_news_count_90d": reg_90d,
            "post_cutoff_news_excluded": post_cutoff_excluded,
            "earliest_feature_news_utc": pre_cutoff[0][0].isoformat() if pre_cutoff else "",
            "latest_feature_news_utc": pre_cutoff[-1][0].isoformat() if pre_cutoff else "",
            "latest_news_headline": latest_item.get("headline", ""),
            "latest_news_url": latest_item.get("url", ""),
            "latest_news_publisher": latest_item.get("publisher", ""),
            "linked_news_hashes_json": json.dumps([x["url_hash"] for _, x in pre_cutoff[-25:]]),
            "linked_news_articles_json": json.dumps(preserved_articles, ensure_ascii=False),
        })

    all_news_tickers = set(news_by_ticker.keys())
    unused_news_tickers = sorted(all_news_tickers - used_news_tickers)
    missing_human_labels = sum(
        1 for r in records if r["record_source"] == "annotation_inventory" and not r["human_reviewed_label"]
    )

    audit = {
        "dataset_split_status": "UNSPLIT (per user request; no train/val/test split generated)",
        "total_combined_records": len(records),
        "total_article_event_links": len(link_rows),
        "records_with_pre_cutoff_news": matched_news_records,
        "records_with_pre_cutoff_stock_data": matched_stock_records,
        "news_match_status_breakdown": dict(status_counts),
        "stock_match_status_breakdown": dict(stock_status_counts),
        "missing_and_unmatched_summary": {
            "unmatched_record_count": len(unmatched_records),
            "unmatched_by_reason": dict(Counter(u["reason"] for u in unmatched_records)),
            "unmatched_surveillance_events": [
                u for u in unmatched_records if u["record_source"] == "surveillance_event"
            ],
            "missing_news_tickers_in_coverage_window": sorted(missing_news_tickers),
            "missing_stock_data_tickers": sorted(missing_stock_tickers),
            "unused_news_tickers": unused_news_tickers,
            "annotation_records_pending_human_label": missing_human_labels,
        },
        "leakage_invariants": {
            "post_cutoff_news_leaked": news_leaked,
            "post_cutoff_stock_leaked": stock_leaked,
        },
    }
    return records, link_rows, audit


# ---------------------------------------------------------------------------
# Step 5: Export validated RESEARCH_EVENT_DATASET manifest
# ---------------------------------------------------------------------------
def build_validated_event_manifest(
    records: list[dict[str, Any]],
    cleaned_news: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Convert records with valid windows into RESEARCH_EVENT_DATASET v1.0 JSONL objects."""
    news_by_hash = {(n["canonical_ticker"], n["url_hash"]): n for n in cleaned_news}
    manifest_items: list[dict[str, Any]] = []

    for rec in records:
        if rec["canonical_ticker"] in NON_EQUITY_TICKERS:
            continue
        cutoff_str = rec["cutoff_at_utc"]
        start_str = rec["event_start_utc"] or cutoff_str
        if not cutoff_str:
            continue

        cutoff_dt = parse_utc(cutoff_str)
        start_dt = parse_utc(start_str)
        assert cutoff_dt is not None and start_dt is not None
        if cutoff_dt < start_dt:
            cutoff_dt = start_dt
            cutoff_str = cutoff_dt.isoformat()

        ns_start = (cutoff_dt - timedelta(days=90)).isoformat()
        mkt_start = (cutoff_dt - timedelta(days=90)).isoformat()

        is_primary = bool(rec.get("is_primary_confirmed"))
        status = "verified" if is_primary else "candidate"
        outcome = "confirmed_manipulation" if is_primary else (
            "non_manipulation_control"
            if rec["manipulation_label"] == "NO_KNOWN_CONFIRMED_CASE"
            else rec["manipulation_label"].lower()
        )

        sources: list[dict[str, Any]] = []
        label_source_ids: list[str] = []

        if rec["record_source"].startswith("surveillance") and rec["label_source_url"]:
            src_id = f"lbl-{rec['record_id']}"
            label_source_ids.append(src_id)
            sources.append({
                "source_id": src_id,
                "authority": rec["label_authority"] or "SEBI / Exchange",
                "url": rec["label_source_url"],
                "published_at": rec["label_available_at_utc"] or cutoff_str,
                "source_type": "regulatory_order" if is_primary else "exchange_notice",
                "is_primary": is_primary,
                "used_as_feature": False,
            })
        else:
            src_id = f"ctx-{rec['record_id']}"
            label_source_ids.append(src_id)
            sources.append({
                "source_id": src_id,
                "authority": rec.get("channel") or "Dakota Research Registry",
                "url": rec.get("label_source_url") or f"dakota://{rec['record_source']}/{rec['record_id']}",
                "published_at": rec["label_available_at_utc"] or cutoff_str,
                "source_type": "social_post" if rec["record_source"] == "annotation_inventory" else "other",
                "is_primary": False,
                "used_as_feature": False,
            })

        for h in json.loads(rec["linked_news_hashes_json"])[-10:]:
            n = news_by_hash.get((rec["canonical_ticker"], h))
            if not n:
                continue
            sources.append({
                "source_id": f"news-{h}",
                "authority": n["publisher"] or n["provider"],
                "url": n["url"],
                "published_at": n["published_at_utc"],
                "source_type": "news",
                "is_primary": False,
                "used_as_feature": True,
            })

        instrument: dict[str, str] = {
            "exchange": rec["exchange"],
            "ticker": rec["canonical_ticker"],
        }
        if rec.get("isin"):
            instrument["isin"] = rec["isin"]

        manifest_items.append({
            "schema_version": SCHEMA_VERSION,
            "event_id": rec["record_id"],
            "group_id": rec["group_id"],
            "status": status,
            "instrument": instrument,
            "event_window": {
                "start_at": start_dt.isoformat(),
                "end_at": cutoff_str,
            },
            "prediction_cutoff_at": cutoff_str,
            "feature_windows": {
                "market": {"start_at": mkt_start, "end_at": cutoff_str},
                "news_social": {"start_at": ns_start, "end_at": cutoff_str},
            },
            "label": {
                "outcome": outcome,
                "available_at": rec["label_available_at_utc"] or cutoff_str,
                "source_ids": label_source_ids,
            },
            "sources": sources,
        })

    issues = validate_manifest(manifest_items)
    issue_dicts = [
        {"event_id": iss.event_id, "field": iss.field, "message": iss.message}
        for iss in issues
    ]
    return manifest_items, issue_dicts


# ---------------------------------------------------------------------------
# Atomic file writers
# ---------------------------------------------------------------------------
COMBINED_CSV_FIELDS = [
    "record_source", "record_id", "group_id",
    "canonical_ticker", "raw_ticker", "company_name", "exchange", "segment", "isin",
    "event_start_utc", "cutoff_at_utc",
    "manipulation_label", "behavior_category", "evidence_strength",
    "label_available_at_utc", "label_source_url", "label_authority",
    "human_reviewed_label", "review_status",
    "channel", "message_type", "corroboration_status",
    "has_market_telemetry", "latest_price", "volume", "delivery_pct",
    "stock_match_status", "stock_trade_date", "stock_open", "stock_high",
    "stock_low", "stock_close", "stock_previous_close", "stock_volume",
    "stock_delivery_pct", "stock_price_band", "stock_source_file", "post_cutoff_stock_excluded",
    "news_match_status", "news_in_coverage_window",
    "news_count_7d", "news_count_30d", "news_count_90d", "news_count_total_pre_cutoff",
    "news_distinct_days_30d", "regulatory_news_count_90d", "post_cutoff_news_excluded",
    "earliest_feature_news_utc", "latest_feature_news_utc",
    "latest_news_headline", "latest_news_url", "latest_news_publisher",
    "linked_news_hashes_json", "linked_news_articles_json",
]

LINK_CSV_FIELDS = [
    "record_source", "record_id", "group_id", "canonical_ticker", "cutoff_at_utc",
    "manipulation_label", "url_hash", "headline", "url", "publisher",
    "published_at_utc", "provider", "is_regulatory_news", "days_before_cutoff",
]


def _write_csv_atomic(rows: list[dict[str, Any]], fieldnames: list[str], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".csv.tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    os.replace(tmp_path, out_path)


def run_merge(out_dir: Path = DEFAULT_OUT_DIR) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    companies = chn.load_companies(UNIVERSE_72_CSV)
    universe_meta = _load_universe_meta()
    market_history = _load_market_history(MARKET_HISTORY_CSV)
    registry = EvidenceRegistry()

    cleaned_news_csv = out_dir / "news_dataset_cleaned.csv"
    cleaned_news, news_stats = clean_and_dedup_news(NEWS_CHECKPOINT_JSONL, companies, cleaned_news_csv)

    surv_records = build_surveillance_records(registry, universe_meta)
    ann_records = build_annotation_records(universe_meta)
    all_records = surv_records + ann_records

    combined_records, link_rows, merge_audit = attach_leakage_safe_features(
        all_records, cleaned_news, market_history,
    )

    combined_csv = out_dir / "combined_manipulation_news_events.csv"
    _write_csv_atomic(combined_records, COMBINED_CSV_FIELDS, combined_csv)

    links_csv = out_dir / "combined_news_stock_links.csv"
    _write_csv_atomic(link_rows, LINK_CSV_FIELDS, links_csv)

    manifest_items, manifest_issues = build_validated_event_manifest(combined_records, cleaned_news)
    manifest_jsonl = out_dir / "combined_event_manifest.jsonl"
    tmp_jsonl = manifest_jsonl.with_suffix(".jsonl.tmp")
    with open(tmp_jsonl, "w", encoding="utf-8") as f:
        for item in manifest_items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    os.replace(tmp_jsonl, manifest_jsonl)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "news_cleaning_stats": news_stats,
        "source_record_counts": {
            "surveillance_event": sum(1 for r in combined_records if r["record_source"] == "surveillance_event"),
            "surveillance_window_2026": sum(1 for r in combined_records if r["record_source"] == "surveillance_window_2026"),
            "annotation_inventory": sum(1 for r in combined_records if r["record_source"] == "annotation_inventory"),
        },
        "merge_audit": merge_audit,
        "manifest_validation": {
            "manifest_event_count": len(manifest_items),
            "validation_issue_count": len(manifest_issues),
            "validation_issues": manifest_issues[:20],
        },
        "outputs": {
            "cleaned_news_csv": str(cleaned_news_csv),
            "combined_csv": str(combined_csv),
            "combined_news_stock_links_csv": str(links_csv),
            "combined_event_manifest_jsonl": str(manifest_jsonl),
        },
    }
    report_path = out_dir / "merge_audit_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Combine Dakota manipulation records with historical news.")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for derived combined files.")
    args = parser.parse_args()

    report = run_merge(args.out_dir)
    ns = report["news_cleaning_stats"]
    ma = report["merge_audit"]
    mv = report["manifest_validation"]
    li = ma["leakage_invariants"]

    print("=" * 60)
    print("COMBINED RESEARCH DATASET BUILT (UNSPLIT)")
    print("=" * 60)
    print(f"  Raw checkpoint news       : {ns['raw_checkpoint_articles']}")
    print(f"  Noise rows filtered       : {ns['total_dropped_noise']}")
    print(f"  Per-ticker dups removed   : {ns['per_ticker_duplicates_removed']}")
    print(f"  Cleaned unique news       : {ns['cleaned_unique_articles']}")
    print(f"  Combined total records    : {ma['total_combined_records']}")
    print(f"  News-matched records      : {ma['records_with_pre_cutoff_news']}")
    print(f"  Stock-matched records     : {ma['records_with_pre_cutoff_stock_data']}")
    print(f"  News-stock link rows      : {ma['total_article_event_links']}")
    print(f"  Post-cutoff news leaked   : {li['post_cutoff_news_leaked']}")
    print(f"  Post-cutoff stock leaked  : {li['post_cutoff_stock_leaked']}")
    print(f"  Manifest validation issues: {mv['validation_issue_count']}")
    return 0 if (
        li["post_cutoff_news_leaked"] == 0
        and li["post_cutoff_stock_leaked"] == 0
        and mv["validation_issue_count"] == 0
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
