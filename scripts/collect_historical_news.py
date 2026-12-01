"""Historical news collection pipeline for Dakota research.

Collects news articles for companies listed in config/universe.csv from:
  1. Google News RSS  (supports after:/before: date operators – best historical range)
  2. Yahoo Finance RSS (recent items only – ~3 months; no historical filter)
  3. GDELT DOC 2.0 API (startdatetime/enddatetime supported; strict 1-req/5s rate limit)

Usage (run from the repository root):
    # Test on 3 companies first (recommended):
    python scripts/collect_historical_news.py --test

    # Collect for all companies in universe.csv:
    python scripts/collect_historical_news.py --all

    # Resume an interrupted run:
    python scripts/collect_historical_news.py --all

Options:
    --test          Run on the first 3 companies only and print a preview.
    --all           Run on every company in config/universe.csv.
    --start-date    Start of collection window (YYYY-MM-DD, default 2025-11-30).
    --end-date      End of collection window   (YYYY-MM-DD, default 2026-11-30).
    --output        CSV output path (default data/research/news_dataset.csv).
    --no-gdelt      Skip GDELT (faster; avoids rate limits when testing).

Outputs:
    data/research/news_dataset.csv           – cleaned, deduplicated articles
    data/research/news_raw_checkpoint.jsonl  – raw per-company records (checkpoint)
    data/research/news_collection_report.json – summary statistics

IMPORTANT – Honest coverage statement
--------------------------------------
Google News RSS returns up to ~40–100 items per query and supports date
operators, but its index depth varies by company popularity.  Yahoo Finance RSS
returns only ~3 recent items with no date-range filter.  GDELT covers its
historical index but enforces a 5-second inter-request minimum and caps results
at 75 articles per call.  Full 12-month coverage cannot be guaranteed for all
companies; the report records actual date ranges observed per company.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlencode
from xml.etree import ElementTree as ET

import requests

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
UNIVERSE_CSV = ROOT / "config" / "universe.csv"
DATA_DIR = ROOT / "data" / "research"
DEFAULT_OUTPUT_CSV = DATA_DIR / "news_dataset.csv"
RAW_CHECKPOINT = DATA_DIR / "news_raw_checkpoint.jsonl"
REPORT_JSON = DATA_DIR / "news_collection_report.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("dakota.news_collector")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_START = "2025-11-30"
DEFAULT_END   = "2026-11-30"

GDELT_URL  = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_MIN_INTERVAL = 6.0          # seconds between GDELT calls (API limit: 1/5 s)
GDELT_MAX_RECORDS  = 75           # hard cap per GDELT call
GDELT_MAX_RETRIES  = 3

REQUEST_TIMEOUT = 12.0            # seconds
RSS_UA = "Mozilla/5.0 (compatible; DakotaResearch/1.0)"
_last_gdelt_call: float = 0.0     # module-level throttle state

# ---------------------------------------------------------------------------
# Ambiguous ticker blocklist
# ---------------------------------------------------------------------------
# Tickers that are common English words or widely-used abbreviations which
# produce false-positive Google News matches when queried directly by ticker.
# Name-based queries are used instead for companies in this set.
AMBIGUOUS_TICKERS: frozenset[str] = frozenset({
    "ITC",      # too short / common initialism
    "BLS",      # BLS International vs other BLS meanings
    "PNB",      # short initialism, many meanings
    "LT",       # 2-char; Larsen & Toubro but matches L&T everywhere
    "CLOUD",    # English word — weather, cloud computing, any "cloud stock"
    "ROUTE",    # English word — navigation/routing articles
    "FSL",      # common abbreviation across industries (FPGA Standard Language etc.)
    "TRIDENT",  # English word — weapon references, NATO, etc.
})


# ---------------------------------------------------------------------------
# Company record
# ---------------------------------------------------------------------------
@dataclass
class Company:
    ticker: str
    name: str
    exchange: str
    market_id: str
    segment: str = ""
    role: str = ""

    def yahoo_symbol(self) -> str:
        """Return Yahoo Finance symbol (e.g. CDSL.NS or 541865.BO)."""
        t = self.ticker.upper().strip()
        if self.exchange.upper() == "BSE":
            # BSE tickers: use numeric market_id when available
            mid = self.market_id.strip()
            if mid and mid.isdigit():
                return f"{mid}.BO"
            return f"{t}.BO"
        # NSE default
        t = t.replace("&", "and").replace(" ", "")
        return f"{t}.NS"

    def search_terms(self) -> list[str]:
        """Return a prioritised list of search phrases for this company."""
        name = self.name.strip()
        ticker = self.ticker.strip()
        exchange = self.exchange.upper()
        terms: list[str] = []
        # Most specific first: quoted company name + exchange
        terms.append(f'"{name}" {exchange}')
        # Company name alone
        terms.append(f'"{name}"')
        # Ticker + exchange (useful for well-known tickers)
        if len(ticker) >= 3 and ticker not in AMBIGUOUS_TICKERS:
            # Skip tickers that are common English words or ambiguous abbreviations
            terms.append(f'"{ticker}" {exchange} India stock')
        return terms


# ---------------------------------------------------------------------------
# Article record
# ---------------------------------------------------------------------------
@dataclass
class Article:
    company_name: str
    ticker: str
    exchange: str
    headline: str
    url: str
    publisher: str
    published_at: str          # ISO-8601 with timezone
    published_at_raw: str      # original string from source
    summary: str
    provider: str              # "google_news" | "yahoo_finance" | "gdelt"
    collected_at: str          # ISO-8601 UTC
    url_hash: str = field(default="", init=False)

    def __post_init__(self) -> None:
        self.url_hash = _url_hash(self.url)


def _url_hash(url: str) -> str:
    """Hash the *normalized* URL so the same article from different scrapers
    maps to the same hash (tracking params stripped for direct URLs)."""
    return hashlib.sha256(_normalize_url(url).encode()).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Timestamp normalisation
# ---------------------------------------------------------------------------
_DATE_FORMATS = [
    "%a, %d %b %Y %H:%M:%S %z",
    "%a, %d %b %Y %H:%M:%S GMT",
    "%Y%m%d%H%M%S",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d",
]


def _parse_date(raw: str) -> datetime | None:
    """Try several date formats; return an aware datetime or None."""
    if not raw:
        return None
    cleaned = raw.strip()
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def _in_window(dt: datetime | None, start: datetime, end: datetime) -> bool:
    if dt is None:
        return False
    return start <= dt <= end


# ---------------------------------------------------------------------------
# Relevance filtering
# ---------------------------------------------------------------------------

# Words that appear in many Indian company names and are not distinctive
# enough on their own to identify a single company in article text.
_NAME_STOPWORDS: frozenset[str] = frozenset({
    "limited", "ltd", "india", "indian", "and", "the", "of", "for",
    "services", "solutions", "technologies", "tech", "enterprises",
    "industries", "holdings", "group", "corporation", "ventures",
    "resources", "energy", "power", "bank", "finance", "capital",
    "management", "systems", "infrastructure", "international", "global",
    "private", "public", "new", "digital", "smart", "cloud",
    "company", "exchange", "state", "tata", "adani", "bajaj", "mahindra",
})

# Explicit multi-word phrases and market aliases per ticker so abbreviations
# and conglomerate subsidiaries match accurately without false positives.
COMPANY_ALIASES: dict[str, tuple[str, ...]] = {
    "CLOUD":      ("varanium cloud", "varanium"),
    "VARANIUM":   ("varanium cloud", "varanium"),
    "ASRL":       ("add-shop", "add shop"),
    "HCLTECH":    ("hcl technologies", "hcl tech", "hcltech"),
    "IOC":        ("indian oil", "indian oil corporation"),
    "SUNPHARMA":  ("sun pharma", "sun pharmaceutical"),
    "TATAPOWER":  ("tata power",),
    "TATAMOTORS": ("tata motors",),
    "TATASTEEL":  ("tata steel",),
    "TCS":        ("tata consultancy", "tata consultancy services"),
    "LT":         ("larsen & toubro", "larsen and toubro", "l&t"),
    "M&M":        ("mahindra & mahindra", "mahindra and mahindra"),
    "SBIN":       ("state bank of india", "sbi"),
    "PNB":        ("punjab national bank",),
    "BANKBARODA": ("bank of baroda",),
    "IEX":        ("indian energy exchange",),
    "CDSL":       ("central depository services", "central depository"),
    "PAYTM":      ("paytm", "one97 communications", "one97"),
    "NYKAA":      ("nykaa", "fsn e-commerce"),
    "DMART":      ("dmart", "d-mart", "avenue supermarts"),
    "POWERGRID":  ("power grid", "powergrid"),
    "COALINDIA":  ("coal india",),
    "BPCL":       ("bharat petroleum",),
    "ONGC":       ("oil and natural gas", "ongc"),
    "DRREDDY":    ("dr reddy", "dr. reddy", "dr reddys"),
    "DIVISLAB":   ("divi's lab", "divis lab", "divis laboratories"),
    "TECHM":      ("tech mahindra",),
    "JSWSTEEL":   ("jsw steel",),
    "BAJAJ-AUTO": ("bajaj auto",),
    "BAJFINANCE": ("bajaj finance",),
    "KOTAKBANK":  ("kotak mahindra", "kotak bank"),
    "HDFCBANK":   ("hdfc bank",),
    "ICICIBANK":  ("icici bank",),
    "AXISBANK":   ("axis bank",),
    "INDUSINDBK": ("indusind bank",),
    "BHARTIARTL": ("bharti airtel", "airtel"),
    "HINDUNILVR": ("hindustan unilever",),
    "ADANIENT":   ("adani enterprises",),
    "ADANIPORTS": ("adani ports",),
    "ADANIGREEN": ("adani green",),
    "ADANIPOWER": ("adani power",),
    "ULTRACEMCO": ("ultratech cement", "ultratech"),
    "HEROMOTOCO": ("hero motocorp",),
    "MARUTI":     ("maruti suzuki", "maruti"),
    "IRCTC":      ("indian railway catering", "irctc"),
    "ROUTE":      ("route mobile",),
    "FSL":        ("firstsource solutions", "firstsource"),
    "TRIDENT":    ("trident limited", "trident ltd", "trident group"),
    "BLS":        ("bls e-services", "bls international"),
    "ITC":        ("itc limited", "itc ltd", "itc shares", "itc stock"),
    "JBCHEPHARM": ("j.b. chemicals", "jb chemicals"),
    "RELIANCE":   ("reliance industries", "reliance"),
}

# SEBI and regulatory keywords — if these appear in a headline, the relevance
# check is relaxed: the company need only be named anywhere in headline+summary
# because regulatory action articles often lead with the action, not the company.
_REGULATORY_KEYWORDS: frozenset[str] = frozenset({
    "sebi", "securities", "exchange board", "tribunal", "sat ",
    "market manipulation", "insider trading", "investigation",
    "penalty", "ban", "debarred", "show cause", "scn",
    "adjudication", "order", "circular", "nse ", "bse ",
})


def _relevance_tokens(company: "Company") -> tuple[frozenset[str], frozenset[str]]:
    """Return ``(single_word_tokens, multi_word_phrases)`` for *company*.

    Single-word tokens exclude ``_NAME_STOPWORDS``, words shorter than 4 chars,
    and ambiguous tickers (which are checked separately as exact/exchange-scoped
    whole words).  Multi-word phrases come from ``COMPANY_ALIASES``.
    """
    import re as _re
    words: set[str] = set()
    phrases: set[str] = set()

    for part in _re.split(r"[\s&()/,\-]+", company.name):
        part = part.strip().lower().rstrip(".")
        if len(part) > 3 and part not in _NAME_STOPWORDS:
            words.add(part)

    t_upper = company.ticker.upper()
    t_lower = company.ticker.lower()
    if t_upper not in AMBIGUOUS_TICKERS and len(t_lower) >= 3:
        words.add(t_lower)

    for alias in COMPANY_ALIASES.get(t_upper, ()):
        al = alias.lower().strip()
        if " " in al or "-" in al or "&" in al or "." in al:
            phrases.add(al)
        else:
            words.add(al)

    return frozenset(words), frozenset(phrases)


def _match_any_identifier(
    text_lower: str,
    text_raw: str,
    words: frozenset[str],
    phrases: frozenset[str],
    company: "Company",
) -> bool:
    """Match whole-word tokens, multi-word aliases, or safe ticker patterns."""
    import re as _re
    for phrase in phrases:
        if phrase in text_lower:
            return True
    for word in words:
        if _re.search(r"\b" + _re.escape(word) + r"\b", text_lower):
            return True

    t_upper = company.ticker.upper()
    if t_upper in AMBIGUOUS_TICKERS:
        # For ambiguous tickers (e.g. CLOUD, LT, ROUTE), require explicit
        # exchange:TICKER notation or uppercase TICKER in raw text.
        if _re.search(
            r"\b(?:NSE|BSE)\s*[:\-]\s*" + _re.escape(t_upper) + r"\b",
            text_raw,
            flags=_re.IGNORECASE,
        ):
            return True
        if len(t_upper) >= 3 and _re.search(r"\b" + _re.escape(t_upper) + r"\b", text_raw):
            return True
    else:
        if _re.search(r"\b" + _re.escape(company.ticker.lower()) + r"\b", text_lower):
            return True
    return False


def _is_relevant(headline: str, summary: str, company: "Company") -> bool:
    """Return ``True`` if *headline* / *summary* are likely about *company*.

    Rules (first match wins):
    1. ACCEPT — distinctive word, alias phrase, or safe whole-word ticker in headline.
    2. ACCEPT — regulatory/SEBI keyword in headline AND company identifier anywhere
       in headline + summary.
    3. ACCEPT — distinctive word, alias phrase, or safe whole-word ticker in summary.
    4. REJECT — otherwise.
    """
    words, phrases = _relevance_tokens(company)
    hl = headline.lower()
    sm = summary.lower()
    combined_lower = hl + " " + sm
    combined_raw = headline + " " + summary

    if _match_any_identifier(hl, headline, words, phrases, company):
        return True

    if any(kw in hl for kw in _REGULATORY_KEYWORDS):
        if _match_any_identifier(combined_lower, combined_raw, words, phrases, company):
            return True

    if _match_any_identifier(sm, summary, words, phrases, company):
        return True

    return False


# ---------------------------------------------------------------------------
# RSS helpers (stdlib xml, no feedparser dependency)
# ---------------------------------------------------------------------------
_NS_MAP = {
    "media": "http://search.yahoo.com/mrss/",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def _get(item: ET.Element, tag: str) -> str:
    el = item.find(tag)
    return (el.text or "").strip() if el is not None else ""


def _parse_rss_items(xml_bytes: bytes) -> list[dict[str, str]]:
    """Parse RSS XML into a list of dicts with title/link/pubDate/description."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    items = []
    for item in root.iter("item"):
        title = _get(item, "title")
        link  = _get(item, "link")
        pub   = _get(item, "pubDate")
        desc  = _get(item, "description")
        # Google News wraps description in CDATA; strip HTML tags
        if desc:
            import re
            desc = re.sub(r"<[^>]+>", " ", desc).strip()
        source_el = item.find("source")
        source = ""
        if source_el is not None:
            source = (source_el.text or "").strip()
        items.append({"title": title, "link": link, "pubDate": pub, "description": desc, "source": source})
    return items


# ---------------------------------------------------------------------------
# Source 1 – Google News RSS
# ---------------------------------------------------------------------------

def _month_windows(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Split [start, end] into calendar-month sub-windows.

    Forces Google News to rank articles within each 30-day period rather than
    returning only the most recent or most-clicked items for the full range.
    For a 12-month window this produces up to 13 sub-windows.
    """
    windows: list[tuple[datetime, datetime]] = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor <= end:
        window_start = max(cursor, start)
        if cursor.month == 12:
            next_month = cursor.replace(year=cursor.year + 1, month=1, day=1)
        else:
            next_month = cursor.replace(month=cursor.month + 1, day=1)
        window_end = min(next_month - timedelta(seconds=1), end)
        if window_start <= window_end:
            windows.append((window_start, window_end))
        cursor = next_month
    return windows


@dataclass
class QueryStats:
    """Tracks API outcomes separately for rate limits, failures, and empty results."""
    rate_limited_requests: int = 0
    failed_requests: int = 0
    empty_searches: int = 0
    successful_searches: int = 0

    def merge(self, other: "QueryStats") -> None:
        self.rate_limited_requests += other.rate_limited_requests
        self.failed_requests += other.failed_requests
        self.empty_searches += other.empty_searches
        self.successful_searches += other.successful_searches


def _fetch_google_news(
    company: Company,
    start: datetime,
    end: datetime,
) -> tuple[list[Article], QueryStats]:
    """Fetch Google News RSS using monthly date-window chunking.

    Returns ``(articles, stats)`` where *stats* separately counts HTTP 429
    rate limits, other request failures, empty responses, and non-empty responses.
    """
    search_terms = company.search_terms()[:2]
    windows = _month_windows(start, end)

    articles: list[Article] = []
    stats = QueryStats()
    seen_urls: set[str] = set()
    collected_at = _now_iso()

    for term in search_terms:
        for (w_start, w_end) in windows:
            after  = w_start.strftime("%Y-%m-%d")
            before = (w_end + timedelta(days=1)).strftime("%Y-%m-%d")
            query  = f"{term} India after:{after} before:{before}"
            q_encoded = quote_plus(query)
            url = (
                f"https://news.google.com/rss/search"
                f"?q={q_encoded}&hl=en-IN&gl=IN&ceid=IN:en"
            )

            try:
                resp = requests.get(
                    url, headers={"User-Agent": RSS_UA}, timeout=REQUEST_TIMEOUT,
                )
                if resp.status_code == 429:
                    stats.rate_limited_requests += 1
                    logger.warning(
                        "Google News 429 for %s / %r [%s→%s]",
                        company.ticker, term, after, before,
                    )
                    time.sleep(3.0)
                    continue
                resp.raise_for_status()
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 429:
                    stats.rate_limited_requests += 1
                else:
                    stats.failed_requests += 1
                logger.warning(
                    "Google News fetch failed for %s / %r [%s→%s]: %s",
                    company.ticker, term, after, before, exc,
                )
                time.sleep(3.0)
                continue
            except Exception as exc:
                stats.failed_requests += 1
                logger.warning(
                    "Google News fetch failed for %s / %r [%s→%s]: %s",
                    company.ticker, term, after, before, exc,
                )
                time.sleep(3.0)
                continue

            raw_items = _parse_rss_items(resp.content)
            if not raw_items:
                stats.empty_searches += 1
            else:
                stats.successful_searches += 1

            for raw in raw_items:
                link = raw["link"].strip()
                if not link or link in seen_urls:
                    continue
                dt = _parse_date(raw["pubDate"])
                if not _in_window(dt, w_start, w_end):
                    continue
                if not _is_relevant(raw["title"], raw.get("description", ""), company):
                    continue
                seen_urls.add(link)
                articles.append(Article(
                    company_name=company.name,
                    ticker=company.ticker,
                    exchange=company.exchange,
                    headline=raw["title"],
                    url=link,
                    publisher=raw["source"] or "Google News",
                    published_at=dt.isoformat() if dt else "",
                    published_at_raw=raw["pubDate"],
                    summary=raw["description"][:500] if raw["description"] else "",
                    provider="google_news",
                    collected_at=collected_at,
                ))

            time.sleep(3.0)   # polite gap between requests (Google News 429 avoidance)

    return articles, stats


# ---------------------------------------------------------------------------
# Source 2 – Yahoo Finance RSS
# ---------------------------------------------------------------------------
def _fetch_yahoo_news(
    company: Company,
    start: datetime,
    end: datetime,
) -> tuple[list[Article], QueryStats]:
    """Fetch Yahoo Finance RSS. No date-range filter exists; we post-filter."""
    symbol = company.yahoo_symbol()
    url = (
        f"https://feeds.finance.yahoo.com/rss/2.0/headline"
        f"?s={quote_plus(symbol)}&region=IN&lang=en-IN"
    )
    articles: list[Article] = []
    stats = QueryStats()
    collected_at = _now_iso()

    try:
        resp = requests.get(url, headers={"User-Agent": RSS_UA}, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 429:
            stats.rate_limited_requests += 1
            logger.warning("Yahoo Finance 429 for %s (%s)", company.ticker, symbol)
            return articles, stats
        resp.raise_for_status()
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            stats.rate_limited_requests += 1
        else:
            stats.failed_requests += 1
        logger.warning("Yahoo Finance fetch failed for %s (%s): %s", company.ticker, symbol, exc)
        return articles, stats
    except Exception as exc:
        stats.failed_requests += 1
        logger.warning("Yahoo Finance fetch failed for %s (%s): %s", company.ticker, symbol, exc)
        return articles, stats

    raw_items = _parse_rss_items(resp.content)
    if not raw_items:
        stats.empty_searches += 1
    else:
        stats.successful_searches += 1

    seen_urls: set[str] = set()
    for raw in raw_items:
        link = raw["link"].strip()
        if not link or link in seen_urls:
            continue
        dt = _parse_date(raw["pubDate"])
        if not _in_window(dt, start, end):
            continue
        if not _is_relevant(raw["title"], raw.get("description", ""), company):
            continue
        seen_urls.add(link)
        articles.append(Article(
            company_name=company.name,
            ticker=company.ticker,
            exchange=company.exchange,
            headline=raw["title"],
            url=link,
            publisher=raw["source"] or "Yahoo Finance",
            published_at=dt.isoformat() if dt else "",
            published_at_raw=raw["pubDate"],
            summary=raw["description"][:500] if raw["description"] else "",
            provider="yahoo_finance",
            collected_at=collected_at,
        ))

    return articles, stats


# ---------------------------------------------------------------------------
# Source 3 – GDELT DOC 2.0
# ---------------------------------------------------------------------------
def _gdelt_throttle() -> None:
    global _last_gdelt_call
    elapsed = time.monotonic() - _last_gdelt_call
    if elapsed < GDELT_MIN_INTERVAL:
        time.sleep(GDELT_MIN_INTERVAL - elapsed + 0.2)
    _last_gdelt_call = time.monotonic()


def _fetch_gdelt(
    company: Company,
    start: datetime,
    end: datetime,
) -> tuple[list[Article], QueryStats]:
    """Fetch GDELT DOC 2.0 with startdatetime/enddatetime and strict throttling."""
    start_str = start.strftime("%Y%m%d%H%M%S")
    end_str   = end.strftime("%Y%m%d%H%M%S")

    articles: list[Article] = []
    stats = QueryStats()
    seen_urls: set[str] = set()
    collected_at = _now_iso()

    terms = company.search_terms()[:2]

    for term in terms:
        params: dict[str, Any] = {
            "query":         term,
            "mode":          "artlist",
            "maxrecords":    GDELT_MAX_RECORDS,
            "startdatetime": start_str,
            "enddatetime":   end_str,
            "sort":          "datedesc",
            "format":        "json",
        }

        data: dict[str, Any] = {}
        got_response = False
        saw_429 = False
        for attempt in range(1, GDELT_MAX_RETRIES + 1):
            _gdelt_throttle()
            try:
                resp = requests.get(GDELT_URL, params=params, timeout=REQUEST_TIMEOUT)
                if resp.status_code == 429:
                    saw_429 = True
                    stats.rate_limited_requests += 1
                    wait = float(resp.headers.get("Retry-After", 10 * attempt))
                    logger.warning("GDELT 429 for %s (attempt %d); sleeping %.0fs", company.ticker, attempt, wait)
                    time.sleep(min(wait, 60))
                    continue
                resp.raise_for_status()
                data = resp.json()
                got_response = True
                break
            except Exception as exc:
                logger.warning("GDELT error for %s attempt %d: %s", company.ticker, attempt, exc)
                time.sleep(5 * attempt)
                data = {}
        if not got_response and not saw_429:
            stats.failed_requests += 1
        elif got_response:
            if not (data.get("articles") or []):
                stats.empty_searches += 1
            else:
                stats.successful_searches += 1

        for raw in data.get("articles") or []:
            if not isinstance(raw, dict):
                continue
            link = str(raw.get("url") or "").strip()
            if not link or link in seen_urls:
                continue
            dt = _parse_date(str(raw.get("seendate") or ""))
            if not _in_window(dt, start, end):
                continue
            if not _is_relevant(str(raw.get("title") or ""), "", company):
                continue
            seen_urls.add(link)
            articles.append(Article(
                company_name=company.name,
                ticker=company.ticker,
                exchange=company.exchange,
                headline=str(raw.get("title") or "").strip(),
                url=link,
                publisher=str(raw.get("domain") or "").strip(),
                published_at=dt.isoformat() if dt else "",
                published_at_raw=str(raw.get("seendate") or ""),
                summary="",
                provider="gdelt",
                collected_at=collected_at,
            ))

    return articles, stats


# ---------------------------------------------------------------------------
# Company loader
# ---------------------------------------------------------------------------
def load_companies(csv_path: Path = UNIVERSE_CSV) -> list[Company]:
    companies: list[Company] = []
    seen: set[str] = set()
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ticker = (row.get("ticker") or "").strip()
            if not ticker or ticker in seen:
                continue
            seen.add(ticker)
            companies.append(Company(
                ticker=ticker,
                name=(row.get("name") or ticker).strip(),
                exchange=(row.get("exchange") or "NSE").strip(),
                market_id=(row.get("market_id") or ticker).strip(),
                segment=(row.get("segment") or "").strip(),
                role=(row.get("role") or "").strip(),
            ))
    return companies


# ---------------------------------------------------------------------------
# Checkpoint helpers
# ---------------------------------------------------------------------------
def _load_checkpoint(path: Path) -> set[str]:
    """Return set of ticker symbols already processed."""
    done: set[str] = set()
    if not path.exists():
        return done
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
                if record.get("_checkpoint_ticker"):
                    done.add(record["_checkpoint_ticker"])
            except json.JSONDecodeError:
                continue
    return done


def _append_checkpoint(path: Path, ticker: str, articles: list[Article]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for a in articles:
            f.write(json.dumps(asdict(a)) + "\n")
        # Write a marker so we know this ticker is complete
        f.write(json.dumps({"_checkpoint_ticker": ticker}) + "\n")


def _load_all_from_checkpoint(path: Path) -> list[Article]:
    """Reconstruct article list from checkpoint (excluding marker lines)."""
    articles: list[Article] = []
    if not path.exists():
        return articles
    init_fields = {
        name for name, f in Article.__dataclass_fields__.items() if f.init
    }
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
                if "_checkpoint_ticker" in record:
                    continue
                filtered = {k: v for k, v in record.items() if k in init_fields}
                articles.append(Article(**filtered))
            except (json.JSONDecodeError, TypeError):
                continue
    return articles


# ---------------------------------------------------------------------------
# Deduplication helpers
# ---------------------------------------------------------------------------

def _normalize_url(url: str) -> str:
    """Strip query-string and fragment from direct article URLs for a stable hash.

    Google News redirect URLs (``news.google.com``) are kept verbatim because
    their opaque path already uniquely identifies the article.  For all other
    URLs, query strings often contain tracking parameters that differ between
    scrapers for the same article, so we strip them to unify the hash.
    """
    from urllib.parse import urlparse, urlunparse
    u = url.strip()
    if not u or "news.google.com" in u:
        return u
    p = urlparse(u)
    return urlunparse((p.scheme, p.netloc, p.path.rstrip("/"), "", "", ""))


def _normalize_headline(headline: str) -> str:
    """Canonical headline for dedup: lowercase, strip publisher suffix, collapse spaces.

    Many aggregators append " - Publisher Name" or " | Publisher" to headlines.
    Stripping this suffix means the same article from two providers maps to the
    same normalized string, enabling exact dedup without URL resolution.
    """
    import re as _re
    h = headline.lower().strip()
    # Strip ' - Publisher', ' | Publisher', ' — Publisher' suffixes (up to 40 chars)
    h = _re.sub(r'\s*[-\u2013\u2014|]\s*[\w][\w\s]{0,38}$', '', h)
    # Remove punctuation except spaces
    h = _re.sub(r'[^\w\s]', ' ', h)
    return ' '.join(h.split())


def _headline_tokens(normalized: str) -> frozenset[str]:
    """Meaningful words and financial tokens (e.g. q1, q2, numbers) from a normalized headline."""
    _DEDUP_STOP = frozenset({
        "the", "and", "for", "are", "was", "has", "its", "this", "that",
        "with", "from", "into", "over", "after", "will", "have", "been",
        "can", "may", "not", "but", "all", "new", "more", "one", "two",
        "rs", "to", "in", "on", "of", "at", "by",
    })
    return frozenset(
        w for w in normalized.split()
        if (len(w) >= 2 or w.isdigit()) and w not in _DEDUP_STOP
    )


def _jaccard(set_a: frozenset[str], set_b: frozenset[str]) -> float:
    """Jaccard similarity between two token sets; returns 0.0 if both empty."""
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


_JACCARD_THRESHOLD: float = 0.65
_DEDUP_DATE_WINDOW_DAYS: int = 3


def _dates_close(dt_a: datetime | None, dt_b: datetime | None, max_days: int = _DEDUP_DATE_WINDOW_DAYS) -> bool:
    """Return True if two timestamps are within *max_days* (or if either is missing)."""
    if dt_a is None or dt_b is None:
        return True
    return abs((dt_a - dt_b).total_seconds()) <= max_days * 86400


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------
def _deduplicate(articles: list[Article]) -> tuple[list[Article], int]:
    """Remove duplicate articles using three tiers of matching.

    Tier 1 — URL hash: same normalized URL → duplicate.
    Tier 2 — Normalized headline exact match within same ticker & ±3 days.
    Tier 3 — Fuzzy Jaccard (>= 0.65) on headline tokens within same ticker & ±3 days.
    """
    seen_url_hashes:     set[str]                                         = set()
    accepted_headlines:  dict[str, list[tuple[str, datetime | None]]]     = {}
    accepted_tokens:     dict[str, list[tuple[frozenset[str], datetime | None]]] = {}

    unique:    list[Article] = []
    dup_count: int           = 0

    for a in articles:
        if a.url_hash in seen_url_hashes:
            dup_count += 1
            continue

        dt = _parse_date(a.published_at) or _parse_date(a.published_at_raw)
        norm = _normalize_headline(a.headline)

        if norm:
            prior_titles = accepted_headlines.get(a.ticker, [])
            if any(p_norm == norm and _dates_close(dt, p_dt) for p_norm, p_dt in prior_titles):
                dup_count += 1
                continue

        toks = _headline_tokens(norm)
        prior_sets = accepted_tokens.get(a.ticker, [])
        if any(
            _dates_close(dt, p_dt) and _jaccard(toks, p_toks) >= _JACCARD_THRESHOLD
            for p_toks, p_dt in prior_sets
        ):
            dup_count += 1
            continue

        seen_url_hashes.add(a.url_hash)
        if norm:
            accepted_headlines.setdefault(a.ticker, []).append((norm, dt))
        accepted_tokens.setdefault(a.ticker, []).append((toks, dt))
        unique.append(a)

    return unique, dup_count


# ---------------------------------------------------------------------------
# CSV writer (atomic, non-duplicating)
# ---------------------------------------------------------------------------
CSV_FIELDS = [
    "company_name", "ticker", "exchange", "headline", "url",
    "publisher", "published_at", "published_at_raw",
    "summary", "provider", "collected_at", "url_hash",
]


def _write_csv(articles: list[Article], path: Path) -> None:
    """Safely write deduplicated articles to *path* using atomic temp-file replacement.

    If *path* already exists, any existing rows whose ``url_hash`` is not in
    *articles* are preserved so pre-existing records are never lost or duplicated.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    merged_rows: list[dict[str, str]] = []
    seen_hashes: set[str] = set()

    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                h = (row.get("url_hash") or "").strip() or _url_hash(row.get("url") or "")
                if h and h not in seen_hashes:
                    seen_hashes.add(h)
                    merged_rows.append(row)

    for a in articles:
        if a.url_hash not in seen_hashes:
            seen_hashes.add(a.url_hash)
            merged_rows.append({k: str(v) for k, v in asdict(a).items()})

    tmp_path = path.with_suffix(".csv.tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in merged_rows:
            writer.writerow(row)
    os.replace(tmp_path, path)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def _expected_months(start: str, end: str) -> list[str]:
    """Return ordered list of YYYY-MM strings from *start* to *end* inclusive."""
    s_dt = datetime.strptime(start, "%Y-%m-%d")
    e_dt = datetime.strptime(end, "%Y-%m-%d")
    months: list[str] = []
    y, m = s_dt.year, s_dt.month
    while (y, m) <= (e_dt.year, e_dt.month):
        months.append(f"{y:04d}-{m:02d}")
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1
    return months


def _build_report(
    companies: list[Company],
    articles: list[Article],
    failed: list[str],
    dup_count: int,
    start: str,
    end: str,
    company_stats: dict[str, QueryStats] | None = None,
) -> dict[str, Any]:
    per_company: dict[str, int] = {}
    per_provider: dict[str, int] = {}
    date_coverage: dict[str, dict[str, str]] = {}
    expected_months = _expected_months(start, end)
    monthly_counts: dict[str, dict[str, int]] = {
        c.ticker: {m: 0 for m in expected_months} for c in companies
    }

    for a in articles:
        per_company[a.ticker] = per_company.get(a.ticker, 0) + 1
        per_provider[a.provider] = per_provider.get(a.provider, 0) + 1
        if a.published_at and a.ticker:
            if a.ticker not in date_coverage:
                date_coverage[a.ticker] = {"earliest": a.published_at, "latest": a.published_at}
            else:
                if a.published_at < date_coverage[a.ticker]["earliest"]:
                    date_coverage[a.ticker]["earliest"] = a.published_at
                if a.published_at > date_coverage[a.ticker]["latest"]:
                    date_coverage[a.ticker]["latest"] = a.published_at
            ym = a.published_at[:7]
            if a.ticker in monthly_counts and ym in monthly_counts[a.ticker]:
                monthly_counts[a.ticker][ym] += 1

    missing_months: dict[str, list[str]] = {
        ticker: [m for m, cnt in counts.items() if cnt == 0]
        for ticker, counts in monthly_counts.items()
    }

    stats_map = company_stats or {}
    total_stats = QueryStats()
    rate_limited_companies: list[str] = []
    failed_request_companies: list[str] = []
    empty_result_companies: list[str] = []
    per_company_api_stats: dict[str, dict[str, int]] = {}

    for c in companies:
        st = stats_map.get(c.ticker, QueryStats())
        total_stats.merge(st)
        per_company_api_stats[c.ticker] = asdict(st)
        if st.rate_limited_requests > 0:
            rate_limited_companies.append(c.ticker)
        if st.failed_requests > 0:
            failed_request_companies.append(c.ticker)
        if per_company.get(c.ticker, 0) == 0 and st.rate_limited_requests == 0 and st.failed_requests == 0:
            empty_result_companies.append(c.ticker)

    all_failed = sorted(set(failed) | set(failed_request_companies))

    return {
        "collection_start_date": start,
        "collection_end_date": end,
        "generated_at": _now_iso(),
        "total_companies_processed": len(companies),
        "total_articles_collected": len(articles),
        "duplicate_articles_removed": dup_count,
        "failed_company_searches": all_failed,
        "rate_limited_companies": rate_limited_companies,
        "empty_result_companies": empty_result_companies,
        "api_stats": {
            "totals": asdict(total_stats),
            "per_company": per_company_api_stats,
        },
        "articles_per_company": per_company,
        "articles_per_provider": per_provider,
        "date_coverage_per_company": date_coverage,
        "monthly_counts_per_company": monthly_counts,
        "missing_months_per_company": missing_months,
        "coverage_note": (
            "Google News RSS supports after:/before: operators and provided the best date range. "
            "Yahoo Finance RSS returns only recent items (~3 months) with no date filter. "
            "GDELT supports date ranges but enforces strict rate limits (1 req/5 s). "
            "Actual coverage depends on each company's news prominence."
        ),
    }


# ---------------------------------------------------------------------------
# Per-company collection
# ---------------------------------------------------------------------------
def collect_company(
    company: Company,
    start: datetime,
    end: datetime,
    use_gdelt: bool = True,
) -> tuple[list[Article], bool, QueryStats]:
    """Collect from all sources for one company. Returns (articles, success, stats)."""
    all_articles: list[Article] = []
    combined_stats = QueryStats()
    success = True

    logger.info("Collecting: %s (%s/%s)", company.name, company.ticker, company.exchange)

    # 1. Google News (best historical coverage)
    try:
        gn, gn_stats = _fetch_google_news(company, start, end)
        combined_stats.merge(gn_stats)
        logger.info("  Google News: %d articles", len(gn))
        all_articles.extend(gn)
    except Exception as exc:
        combined_stats.failed_requests += 1
        logger.error("  Google News error for %s: %s", company.ticker, exc)
        success = False

    time.sleep(3.0)

    # 2. Yahoo Finance RSS (recent only, post-filtered)
    try:
        yf, yf_stats = _fetch_yahoo_news(company, start, end)
        combined_stats.merge(yf_stats)
        logger.info("  Yahoo Finance: %d articles (within window)", len(yf))
        all_articles.extend(yf)
    except Exception as exc:
        combined_stats.failed_requests += 1
        logger.error("  Yahoo Finance error for %s: %s", company.ticker, exc)

    time.sleep(2.0)

    # 3. GDELT (optional due to rate limits)
    if use_gdelt:
        try:
            gd, gd_stats = _fetch_gdelt(company, start, end)
            combined_stats.merge(gd_stats)
            logger.info("  GDELT: %d articles", len(gd))
            all_articles.extend(gd)
        except Exception as exc:
            combined_stats.failed_requests += 1
            logger.error("  GDELT error for %s: %s", company.ticker, exc)

    if combined_stats.failed_requests > 0 and not all_articles:
        success = False

    return all_articles, success, combined_stats


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def run_pipeline(
    companies: list[Company],
    start_date: str,
    end_date: str,
    output_csv: Path,
    use_gdelt: bool = True,
    test_mode: bool = False,
) -> dict[str, Any]:
    start_dt = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_dt   = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(hours=23, minutes=59, seconds=59)).replace(tzinfo=timezone.utc)

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Load checkpoint
    done_tickers = _load_checkpoint(RAW_CHECKPOINT)
    if done_tickers:
        logger.info("Resuming: %d companies already checkpointed.", len(done_tickers))

    all_articles: list[Article] = _load_all_from_checkpoint(RAW_CHECKPOINT)
    failed: list[str] = []
    company_stats: dict[str, QueryStats] = {}

    for company in companies:
        if company.ticker in done_tickers:
            logger.info("Skipping %s (already checkpointed)", company.ticker)
            continue

        articles, success, st = collect_company(company, start_dt, end_dt, use_gdelt=use_gdelt)
        company_stats[company.ticker] = st

        if not success and not articles:
            failed.append(company.ticker)

        all_articles.extend(articles)
        _append_checkpoint(RAW_CHECKPOINT, company.ticker, articles)
        logger.info("  → %d articles collected; %d total so far.", len(articles), len(all_articles))

        time.sleep(4.0)   # polite inter-company gap

    # Deduplicate
    unique, dup_count = _deduplicate(all_articles)
    logger.info("Deduplication: %d unique articles (%d duplicates removed).", len(unique), dup_count)

    # Write CSV safely (atomic replacement, never duplicates existing rows)
    _write_csv(unique, output_csv)
    logger.info("Saved %d articles to %s", len(unique), output_csv)

    # Build & save report
    report = _build_report(
        companies, unique, failed, dup_count, start_date, end_date,
        company_stats=company_stats,
    )
    REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Report saved to %s", REPORT_JSON)

    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_preview(articles: list[Article]) -> None:
    print("\n" + "=" * 70)
    print(f"PREVIEW — {len(articles)} unique articles collected")
    print("=" * 70)
    per_company: dict[str, list[Article]] = {}
    for a in articles:
        per_company.setdefault(a.ticker, []).append(a)

    for ticker, arts in per_company.items():
        print(f"\n── {ticker} ({arts[0].company_name}) — {len(arts)} articles ──")
        for a in arts[:5]:
            date_str = a.published_at[:10] if a.published_at else "unknown date"
            print(f"  [{date_str}] [{a.provider:12s}] {a.headline[:70]}")
        if len(arts) > 5:
            print(f"  ... and {len(arts)-5} more.")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Dakota historical news collector — collects news for companies in universe.csv."
    )
    parser.add_argument("--test",        action="store_true", help="Run on first 3 companies only.")
    parser.add_argument("--all",         action="store_true", help="Run on all companies in universe.csv.")
    parser.add_argument("--start-date",  default=DEFAULT_START, help=f"Start date YYYY-MM-DD (default: {DEFAULT_START}).")
    parser.add_argument("--end-date",    default=DEFAULT_END,   help=f"End date YYYY-MM-DD (default: {DEFAULT_END}).")
    parser.add_argument("--output",      default=str(DEFAULT_OUTPUT_CSV), help="Output CSV path.")
    parser.add_argument("--no-gdelt",    action="store_true", help="Skip GDELT (avoids rate limits).")
    args = parser.parse_args()

    if not args.test and not args.all:
        parser.print_help()
        sys.exit(0)

    companies = load_companies(UNIVERSE_CSV)
    logger.info("Loaded %d companies from universe.csv", len(companies))

    if args.test:
        # Pick 3 representative companies: 1 SME case, 1 SME control, 1 large-cap
        test_set = [c for c in companies if c.role == "case"][:1]
        test_set += [c for c in companies if c.role == "control" and c.segment.lower() == "sme"][:1]
        test_set += [c for c in companies if c.ticker in ("CDSL", "ZOMATO", "RELIANCE")][:1]
        if len(test_set) < 3:
            test_set = companies[:3]
        logger.info("TEST MODE: running on %d companies: %s",
                    len(test_set), [c.ticker for c in test_set])

        # Use a separate checkpoint/output for test runs
        test_checkpoint = DATA_DIR / "news_raw_checkpoint_TEST.jsonl"
        test_output     = DATA_DIR / "news_dataset_TEST.csv"

        done_tickers = _load_checkpoint(test_checkpoint)
        all_articles: list[Article] = _load_all_from_checkpoint(test_checkpoint)
        start_dt = datetime.strptime(args.start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        end_dt   = (datetime.strptime(args.end_date, "%Y-%m-%d") + timedelta(hours=23, minutes=59, seconds=59)).replace(tzinfo=timezone.utc)
        DATA_DIR.mkdir(parents=True, exist_ok=True)

        for company in test_set:
            if company.ticker in done_tickers:
                logger.info("Skipping %s (already checkpointed)", company.ticker)
                continue
            articles, _, _ = collect_company(company, start_dt, end_dt, use_gdelt=not args.no_gdelt)
            all_articles.extend(articles)
            _append_checkpoint(test_checkpoint, company.ticker, articles)
            time.sleep(2.0)

        unique, dup_count = _deduplicate(all_articles)
        _write_csv(unique, test_output)
        _print_preview(unique)

        print(f"TEST RESULTS:")
        print(f"  Companies tested : {len(test_set)}")
        print(f"  Articles found   : {len(unique)}  (after removing {dup_count} duplicates)")
        print(f"  Test CSV saved   : {test_output}")
        print(f"  Raw checkpoint   : {test_checkpoint}")
        per_prov: dict[str, int] = {}
        for a in unique:
            per_prov[a.provider] = per_prov.get(a.provider, 0) + 1
        for prov, cnt in per_prov.items():
            print(f"  {prov:20s}: {cnt} articles")
        dates = [a.published_at[:10] for a in unique if a.published_at]
        if dates:
            print(f"  Date range       : {min(dates)} → {max(dates)}")
        print()
        print("If results look good, run the full pipeline with:")
        print("  python scripts/collect_historical_news.py --all")
        return

    # Full run
    output_path = Path(args.output)
    report = run_pipeline(
        companies=companies,
        start_date=args.start_date,
        end_date=args.end_date,
        output_csv=output_path,
        use_gdelt=not args.no_gdelt,
        test_mode=False,
    )

    print("\n" + "=" * 60)
    print("COLLECTION COMPLETE")
    print("=" * 60)
    print(f"  Companies processed : {report['total_companies_processed']}")
    print(f"  Articles collected  : {report['total_articles_collected']}")
    print(f"  Duplicates removed  : {report['duplicate_articles_removed']}")
    print(f"  Failed searches     : {len(report['failed_company_searches'])}")
    print(f"  Output CSV          : {output_path}")
    print(f"  Report              : {REPORT_JSON}")


if __name__ == "__main__":
    main()
