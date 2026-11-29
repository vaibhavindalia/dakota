"""Market data ingestion: OHLCV, delivery %, circuit hits.

Strategy:
    1. Live fetch via yfinance (<ticker>.NS for NSE equities).
    2. Write fetched data to data/cache/*.parquet for offline speed.
    3. Synthetic fallback is available for tests/backtest but never used
       in the production scoring path unless explicitly requested.

Delivery % is not available from yfinance — the column will contain NaN
until NSE delivery-position files are wired in separately.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.market.provenance import (
    atomic_write_parquet,
    atomic_write_text,
    make_provenance,
    utc_now_iso,
    validate_ohlcv_dataframe,
)

logger = logging.getLogger(__name__)

DEFAULT_DAILY_CACHE_TTL_MARKET_HOURS = 300
NEGATIVE_FETCH_CACHE_TTL_SECONDS = 120.0
_FAILED_FETCH_CACHE: dict[str, tuple[float, str]] = {}
_FAILED_FETCH_LOCK = threading.Lock()

_INFLIGHT_FETCH_LOCK = threading.Lock()
_INFLIGHT_FETCHES: dict[str, dict[str, Any]] = {}

_RESOLVED_SYMBOL_LOCK = threading.Lock()
_RESOLVED_SYMBOL_CACHE: OrderedDict[str, str] = OrderedDict()

_OHLCV_MEM_LOCK = threading.Lock()
_OHLCV_MEM_CACHE: OrderedDict[str, tuple[int, pd.DataFrame, dict[str, Any]]] = OrderedDict()
_OHLCV_MEM_CACHE_MAX = 64

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def load_universe(path: str | Path | None = None) -> pd.DataFrame:
    """Load the demo universe (cases + controls)."""
    p = Path(path) if path else Path(__file__).resolve().parents[2] / "config" / "universe.csv"
    return pd.read_csv(p, parse_dates=["listing_date", "lockin_expiry", "pump_end"])


def default_as_of(ticker: str) -> pd.Timestamp:
    """Return the scoring timestamp for a ticker.

    Production always scores at now().  The old demo-replay behaviour
    (returning pump_end for case tickers) has been removed so that live
    investigations always use current evidence.
    """
    return pd.Timestamp.now()


def _cache_path(ticker: str) -> Path:
    from src.security.validation import safe_path_within, validate_ticker
    clean = validate_ticker(ticker)
    return safe_path_within(CACHE_DIR, f"ohlcv_{clean}.parquet")


def _meta_path(ticker: str) -> Path:
    from src.security.validation import safe_path_within, validate_ticker
    clean = validate_ticker(ticker)
    return safe_path_within(CACHE_DIR, f"ohlcv_{clean}.meta.json")


def get_daily_cache_status(ticker: str, max_age_seconds: int = 180) -> dict[str, Any]:
    """Inspect local cache freshness and metadata for a ticker."""
    from src.security.validation import validate_ticker
    clean_ticker = validate_ticker(ticker)
    c_path = _cache_path(clean_ticker)
    m_path = _meta_path(clean_ticker)

    if not c_path.exists():
        return {
            "exists": False,
            "is_fresh": False,
            "status": "unavailable",
            "age_seconds": None,
            "meta": {},
        }

    try:
        mtime = os.path.getmtime(c_path)
        age = max(0.0, time.time() - mtime)
    except Exception:
        age = 0.0

    meta: dict[str, Any] = {}
    if m_path.exists():
        try:
            meta = json.loads(m_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    from src.market.auto_sync import compute_freshness_status
    is_open, _, _ = is_indian_market_open()
    retrieved_at = meta.get("retrieved_at")
    market_event = meta.get("market_event_timestamp")
    last_err = meta.get("last_error")

    status = compute_freshness_status(
        retrieved_at_iso=retrieved_at,
        market_event_iso=market_event,
        is_market_open=is_open,
        stale_threshold_sec=max_age_seconds,
        provider_error=last_err,
    )
    if age > max_age_seconds:
        status = "stale"
    is_fresh = status in ("live", "cached")
    return {
        "exists": True,
        "is_fresh": is_fresh,
        "status": status,
        "age_seconds": age,
        "meta": meta,
    }


TICKER_EXCHANGE_ALIASES: dict[str, list[str]] = {
    "BASILIC": ["BASILIC-SM.NS", "BASILIC.NS", "BASILIC.BO"],
    "BAHETI": ["BAHETI-SM.NS", "BAHETI.NS", "BAHETI.BO"],
    "ZOMATO": ["ETERNAL.NS", "ETERNAL.BO", "ZOMATO.NS", "ZOMATO.BO"],
    "TATAMOTORS": ["TMPV.NS", "TATAMOTORS.NS", "TATAMOTORS.BO"],
    "AFCOM": ["AFCOM.BO", "544224.BO"],
    "ASRL": ["ASRL.BO", "541865.BO"],
    "DRONACHRYA": ["DRONACHRYA.BO", "543713.BO"],
    "EXHICON": ["EXHICON.BO", "543895.BO"],
}


def resolve_exchange_symbols(ticker: str) -> list[str]:
    """Generates candidate symbols for Yahoo Finance across NSE, BSE, and SME segments."""
    clean = ticker.upper().strip()
    explicit = TICKER_EXCHANGE_ALIASES.get(clean, [])
    defaults = [
        f"{clean}.NS",
        f"{clean}-SM.NS",
        f"{clean}.BO",
        f"{clean}-ST.NS",
        clean,
    ]
    candidates: list[str] = []
    for s in explicit + defaults:
        if s and s not in candidates:
            candidates.append(s)
    return candidates


def _sanitize_ohlcv_df(df: pd.DataFrame, date_col: str = "date") -> pd.DataFrame:
    """Drop empty trailing rows and ensure canonical date ordering and OHLCV types."""
    out = df.copy()
    if date_col in out.columns:
        out[date_col] = pd.to_datetime(out[date_col], errors="coerce")
        if getattr(out[date_col].dt, "tz", None) is not None:
            out[date_col] = out[date_col].dt.tz_localize(None)
        out = out.dropna(subset=[date_col])
    for col in ("open", "high", "low", "close", "volume"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    if "close" in out.columns:
        out = out.dropna(subset=["open", "high", "low", "close"])
    if date_col in out.columns:
        out = out.drop_duplicates(subset=[date_col], keep="last").sort_values(date_col).reset_index(drop=True)
    return out


def _slice_date_range(df: pd.DataFrame, start: date | str, end: date | str | None) -> pd.DataFrame:
    if df is None or df.empty or "date" not in df.columns:
        return df
    out = df.copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    start_ts = pd.Timestamp(start)
    out = out[out["date"] >= start_ts]
    if end is not None:
        end_ts = pd.Timestamp(end)
        out = out[out["date"] <= end_ts]
    return out.sort_values("date").reset_index(drop=True)


def fetch_ohlcv(ticker: str, start: date, end: date, *, force_refresh: bool = False) -> pd.DataFrame:
    """Live fetch via yfinance with singleflight deduplication and suffix caching.

    Returns columns: date, open, high, low, close, volume, delivery_pct.
    delivery_pct is NaN (not available from yfinance).
    """
    import yfinance as yf

    clean = ticker.upper().strip()
    now_ts = time.time()
    if not force_refresh:
        with _FAILED_FETCH_LOCK:
            cached_fail = _FAILED_FETCH_CACHE.get(clean)
            if cached_fail and (now_ts - cached_fail[0]) < NEGATIVE_FETCH_CACHE_TTL_SECONDS:
                raise RuntimeError(cached_fail[1])

    inflight_key = f"{clean}:{start}:{end}"
    leader = False
    with _INFLIGHT_FETCH_LOCK:
        entry = _INFLIGHT_FETCHES.get(inflight_key)
        if entry is None:
            entry = {"event": threading.Event(), "df": None, "err": None}
            _INFLIGHT_FETCHES[inflight_key] = entry
            leader = True

    if not leader:
        entry["event"].wait(timeout=30.0)
        if entry.get("err") is not None:
            raise entry["err"]
        if entry.get("df") is not None:
            return entry["df"].copy()

    try:
        symbols = resolve_exchange_symbols(clean)
        with _RESOLVED_SYMBOL_LOCK:
            preferred = _RESOLVED_SYMBOL_CACHE.get(clean)
            if preferred and preferred in symbols:
                symbols = [preferred] + [s for s in symbols if s != preferred]

        last_err: Exception | None = None
        for symbol in symbols:
            try:
                t = yf.Ticker(symbol)
                hist = t.history(
                    start=str(start),
                    end=str(end + pd.Timedelta(days=1)),
                    auto_adjust=True,
                    timeout=8,
                )
                if hist.empty:
                    continue

                df = pd.DataFrame({
                    "date": hist.index.tz_localize(None) if getattr(hist.index, "tz", None) is not None else hist.index,
                    "open": hist["Open"].values,
                    "high": hist["High"].values,
                    "low": hist["Low"].values,
                    "close": hist["Close"].values,
                    "volume": hist["Volume"].values,
                    "delivery_pct": np.nan,
                })
                df = _sanitize_ohlcv_df(df, "date")
                valid, issues = validate_ohlcv_dataframe(df, allow_synthetic=False, strict_ohlc=True)
                if not valid:
                    last_err = RuntimeError(f"Invalid OHLCV from {symbol}: {'; '.join(issues)}")
                    continue
                df["synthetic"] = False
                df["source"] = f"yfinance:{symbol}"
                df.attrs["provenance"] = make_provenance(
                    status="available",
                    source=f"yfinance:{symbol}",
                    timestamp=str(df["date"].max())[:19] if not df.empty else None,
                    is_synthetic=False,
                    data_quality="validated",
                )
                with _FAILED_FETCH_LOCK:
                    _FAILED_FETCH_CACHE.pop(clean, None)
                with _RESOLVED_SYMBOL_LOCK:
                    _RESOLVED_SYMBOL_CACHE[clean] = symbol
                    _RESOLVED_SYMBOL_CACHE.move_to_end(clean)
                    while len(_RESOLVED_SYMBOL_CACHE) > 512:
                        _RESOLVED_SYMBOL_CACHE.popitem(last=False)
                logger.info("Fetched %d rows for %s from yfinance (%s)", len(df), ticker, symbol)
                if leader:
                    entry["df"] = df
                return df
            except Exception as exc:
                last_err = exc
                continue

        err_msg = (
            f"yfinance could not fetch OHLCV for {ticker} "
            f"(tried {', '.join(symbols)}): {last_err}"
        )
        with _FAILED_FETCH_LOCK:
            _FAILED_FETCH_CACHE[clean] = (now_ts, err_msg)
        err = RuntimeError(err_msg)
        if leader:
            entry["err"] = err
        raise err
    finally:
        if leader:
            entry["event"].set()
            with _INFLIGHT_FETCH_LOCK:
                if _INFLIGHT_FETCHES.get(inflight_key) is entry:
                    _INFLIGHT_FETCHES.pop(inflight_key, None)


def load_ohlcv(
    ticker: str,
    start: date | str = "2023-01-01",
    end: date | str | None = None,
    allow_synthetic: bool = False,
    force_refresh: bool = False,
    include_live_session: bool = True,
) -> pd.DataFrame:
    """Load validated real OHLCV for a ticker: cache -> live fetch.

    Synthetic generation NEVER executes unless ``allow_synthetic=True`` is
    explicitly passed by an offline test or replay harness.
    """
    clean_ticker = ticker.upper().strip()
    cache = _cache_path(clean_ticker)
    meta_file = _meta_path(clean_ticker)
    cached_meta: dict[str, Any] = {}
    if meta_file.exists():
        try:
            cached_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            cached_meta = {}

    def _read_validated_cache() -> pd.DataFrame | None:
        if not cache.exists():
            return None
        try:
            mtime_ns = cache.stat().st_mtime_ns
            if not allow_synthetic:
                with _OHLCV_MEM_LOCK:
                    mem_entry = _OHLCV_MEM_CACHE.get(clean_ticker)
                    if mem_entry and mem_entry[0] == mtime_ns:
                        _OHLCV_MEM_CACHE.move_to_end(clean_ticker)
                        cached_meta.update(mem_entry[2])
                        return mem_entry[1].copy()

            cdf = pd.read_parquet(cache)
            # Never serve synthetic cache unless caller explicitly opted in
            is_syn_flag = (
                "synthetic" in cdf.columns and cdf["synthetic"].fillna(False).astype(bool).any()
            ) or bool(cached_meta.get("is_synthetic", False))
            if is_syn_flag and not allow_synthetic:
                logger.warning("Rejected synthetic cache rows for %s (allow_synthetic=False)", clean_ticker)
                return None
            if "synthetic" not in cdf.columns:
                cdf["synthetic"] = False
            cdf = _sanitize_ohlcv_df(cdf, "date")
            valid, issues = validate_ohlcv_dataframe(cdf, allow_synthetic=allow_synthetic, strict_ohlc=True)
            if not valid:
                logger.warning("Rejected invalid Parquet cache for %s: %s", clean_ticker, "; ".join(issues))
                return None

            if not is_syn_flag:
                with _OHLCV_MEM_LOCK:
                    _OHLCV_MEM_CACHE[clean_ticker] = (mtime_ns, cdf.copy(), dict(cached_meta))
                    _OHLCV_MEM_CACHE.move_to_end(clean_ticker)
                    while len(_OHLCV_MEM_CACHE) > _OHLCV_MEM_CACHE_MAX:
                        _OHLCV_MEM_CACHE.popitem(last=False)
            return cdf
        except Exception as exc:
            logger.warning("Failed reading Parquet cache for %s: %s", clean_ticker, exc)
            return None

    # Use cache only if it passes schema + OHLCV + synthetic-isolation validation
    if cache.exists() and not force_refresh:
        df = _read_validated_cache()
        if df is not None:
            if include_live_session and end is None and not df["synthetic"].fillna(False).astype(bool).any():
                df = merge_live_intraday_session(df, clean_ticker)
            sliced = _slice_date_range(df, start, end)
            src = (
                str(sliced["source"].iloc[0])
                if "source" in sliced.columns and not sliced.empty
                else cached_meta.get("source", "parquet_cache")
            )
            ts_str = str(sliced["date"].max())[:19] if not sliced.empty else None
            sliced.attrs["provenance"] = make_provenance(
                status=cached_meta.get("status", "available"),
                source=src,
                timestamp=ts_str,
                fetched_at=cached_meta.get("retrieved_at"),
                is_synthetic=False,
                data_quality="validated",
            )
            return sliced

    # Try live fetch
    try:
        df = fetch_ohlcv(
            clean_ticker,
            pd.Timestamp(start).date(),
            pd.Timestamp(end).date() if end else date.today(),
            force_refresh=force_refresh,
        )
        if df is None or df.empty or "date" not in df.columns:
            raise RuntimeError(f"Malformed or empty OHLCV dataframe returned for {clean_ticker}")
        atomic_write_parquet(df, cache)
        now_iso = utc_now_iso()
        is_open, _, _ = is_indian_market_open()
        freshness_status = "live" if is_open else "cached"
        last_date_str = str(df["date"].max())[:10] if not df.empty and "date" in df else None
        src_val = str(df["source"].iloc[0]) if "source" in df.columns and not df.empty else "yfinance"
        meta = {
            "ticker": clean_ticker,
            "exchange": "BSE" if src_val.endswith(".BO") else "NSE",
            "retrieved_at": now_iso,
            "fetched_at": now_iso,
            "market_event_timestamp": last_date_str,
            "status": freshness_status,
            "source": src_val,
            "provider": "yfinance",
            "is_synthetic": False,
            "data_quality": "validated",
            "last_successful_sync": now_iso,
            "last_error": None,
        }
        try:
            atomic_write_text(meta_file, json.dumps(meta, indent=2), encoding="utf-8")
        except Exception:
            pass
    except Exception as exc:
        logger.warning("Live fetch failed for %s: %s", clean_ticker, exc)
        # Re-check cache ONLY if it contains validated NON-SYNTHETIC data (unless allow_synthetic=True)
        fallback_df = _read_validated_cache()
        if fallback_df is not None:
            try:
                m_obj = dict(cached_meta) if cached_meta else {"ticker": clean_ticker}
                m_obj["status"] = "stale"
                m_obj["last_error"] = str(exc)
                atomic_write_text(meta_file, json.dumps(m_obj, indent=2), encoding="utf-8")
            except Exception:
                pass
            if include_live_session and end is None:
                fallback_df = merge_live_intraday_session(fallback_df, clean_ticker)
            sliced = _slice_date_range(fallback_df, start, end)
            ts_str = str(sliced["date"].max())[:19] if not sliced.empty else None
            sliced.attrs["provenance"] = make_provenance(
                status="stale",
                source=cached_meta.get("source", "parquet_cache"),
                timestamp=ts_str,
                fetched_at=cached_meta.get("retrieved_at"),
                is_synthetic=False,
                data_quality="validated",
                error=str(exc),
            )
            return sliced

        if not allow_synthetic:
            raise

        logger.warning("Generating synthetic OHLCV for %s (EXPLICIT allow_synthetic=True test/replay only)", clean_ticker)
        df = make_synthetic_ohlcv(clean_ticker, start, end)

    df["date"] = pd.to_datetime(df["date"])
    is_syn = bool("synthetic" in df.columns and df["synthetic"].fillna(False).astype(bool).any())
    if include_live_session and end is None and not df.empty and not is_syn:
        df = merge_live_intraday_session(df, clean_ticker)
    sliced = _slice_date_range(df, start, end)
    src = (
        str(sliced["source"].iloc[0])
        if "source" in sliced.columns and not sliced.empty
        else ("synthetic_ohlcv" if is_syn else "yfinance")
    )
    ts_str = str(sliced["date"].max())[:19] if not sliced.empty else None
    sliced.attrs["provenance"] = make_provenance(
        status="partial" if is_syn else "available",
        source=src,
        timestamp=ts_str,
        fetched_at=utc_now_iso(),
        is_synthetic=is_syn,
        data_quality="synthetic_only" if is_syn else "validated",
    )
    return sliced


def make_synthetic_ohlcv(ticker: str, start: date | str = "2023-01-01",
                         end: date | str | None = None,
                         pump: bool | None = None,
                         pump_end: pd.Timestamp | None = None) -> pd.DataFrame:
    """Deterministic synthetic series so the engine/tests run offline.

    For case tickers the pump window (ramp -> spike -> dump) is anchored so
    it ENDS at the universe's `pump_end` date (a few days before the SEBI
    event). Controls get a quiet random walk. Defaults are read from the
    universe when not passed explicitly.
    """
    if pump is None or pump_end is None:
        try:
            uni = load_universe()
            row = uni[uni.ticker == ticker]
            if not row.empty:
                if pump is None:
                    pump = bool(row.iloc[0].role == "case")
                if pump_end is None and pd.notna(row.iloc[0].get("pump_end")):
                    pump_end = row.iloc[0].pump_end
        except Exception:
            pump = pump or False

    start, end = pd.Timestamp(start), pd.Timestamp(end or date.today())
    days = pd.bdate_range(start, end)
    n = len(days)
    rng = np.random.default_rng(abs(hash(ticker)) % (2**32))

    base_price = 40 + rng.uniform(0, 60)
    drift = rng.normal(0.0005, 0.015, n).cumsum()
    volume = rng.lognormal(mean=10, sigma=0.4, size=n)
    delivery = np.clip(rng.normal(45, 10, n), 5, 95)

    if pump:
        # anchor: pump window = 40 sessions ending at pump_end (or series end)
        if pump_end is not None and pump_end > start:
            end_pos = int(np.searchsorted(days, pump_end, side="right")) - 1
        else:
            end_pos = n - 1
        k = end_pos - 39
        if k > 0:
            # ramp to ~5x peak, then collapse ~65%. Volume stays elevated
            # THROUGH the dump (distribution) and delivery stays weak.
            ramp = min(25, end_pos - k)
            drift[k:k + ramp] += np.linspace(0, 1.6, ramp)               # ramp (log)
            drift[k + ramp:end_pos + 1] += np.linspace(1.6, 0.5, end_pos - k - ramp + 1)
            drift[end_pos + 1:] += 0.5                                    # stays dumped
            volume[k:k + ramp] *= 10                                      # volume explosion
            volume[k + ramp:end_pos + 1] *= 5                             # distribution volume
            delivery[k:end_pos + 1] *= 0.4                                # weak delivery

    close = base_price * np.exp(drift)
    df = pd.DataFrame({
        "date": days,
        "open": close * (1 + rng.normal(0, 0.004, n)),
        "high": close * (1 + np.abs(rng.normal(0, 0.008, n))),
        "low": close * (1 - np.abs(rng.normal(0, 0.008, n))),
        "close": close,
        "volume": volume.round(),
        "delivery_pct": delivery.round(1),
    })
    df["synthetic"] = True  # never let synthetic rows masquerade as real data
    return df


def circuit_hits(df: pd.DataFrame, band: float = 0.05) -> pd.Series:
    """Approximate circuit hits from close-to-close moves (±5% default SME band).

    TODO(live-data): replace with actual NSE/BSE price-band lists.
    """
    ret = df["close"].pct_change()
    return (ret.abs() >= band - 1e-9).fillna(False)


_FIXED_INDIAN_HOLIDAY_MMDD: set[str] = {"01-26", "08-15", "10-02", "12-25"}
_NSE_HOLIDAY_DATES: set[str] = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03",
    "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14",
    "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25",
}


def is_indian_market_holiday(day: date | None = None) -> bool:
    """Return True if the given IST date is a known NSE/BSE market holiday."""
    if day is None:
        ist = timezone(timedelta(hours=5, minutes=30))
        day = datetime.now(timezone.utc).astimezone(ist).date()
    iso_str = day.isoformat()
    if iso_str[5:] in _FIXED_INDIAN_HOLIDAY_MMDD or iso_str in _NSE_HOLIDAY_DATES:
        return True
    extra = os.getenv("DAKOTA_MARKET_HOLIDAYS", "").strip()
    if extra:
        extra_dates = {x.strip() for x in extra.split(",") if x.strip()}
        if iso_str in extra_dates:
            return True
    return False


def is_indian_market_open() -> tuple[bool, str, str]:
    """Check whether the Indian National Stock Exchange (NSE / BSE) is in active market session.
    
    Session hours: Monday - Friday, 09:15 AM - 03:30 PM IST (UTC+05:30), excluding NSE holidays.
    Returns:
        (is_open, status_description, session_close_or_live_time)
    """
    now_utc = datetime.now(timezone.utc)
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = now_utc.astimezone(ist)
    
    is_weekday = 0 <= now_ist.weekday() <= 4
    open_time = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    close_time = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
    
    if not is_weekday:
        day_name = now_ist.strftime("%A")
        return False, f"Market Closed ({day_name}) • Friday Session (Reopens Mon 09:15 AM IST)", "03:30 PM IST"

    if is_indian_market_holiday(now_ist.date()):
        return False, "Market Closed (Exchange Holiday) • Showing Last Session", "03:30 PM IST"
    
    if now_ist < open_time:
        return False, "Pre-Market (Opens 09:15 AM IST) • Showing Last Session", "03:30 PM IST"
    elif now_ist > close_time:
        return False, "Market Closed • Today's Session Close", "03:30 PM IST"
    else:
        return True, "🟢 LIVE MARKET SESSION (Real-time Exchange Ticks)", now_ist.strftime("%I:%M %p IST")


# In-memory short-lived cache for intraday requests: {f"{ticker}_{interval}": (timestamp, df, meta)}
_INTRADAY_CACHE: dict[str, tuple[float, pd.DataFrame, dict[str, Any]]] = {}


def fetch_intraday_ohlcv(ticker: str, interval: str = "5m") -> tuple[pd.DataFrame, dict[str, Any]]:
    """Live intraday fetch via yfinance for Indian equities.
    
    Returns:
        (df, meta_dict)
        where df has columns: datetime, date (HH:MM), timestamp, open, high, low, close, volume, synthetic
    """
    import yfinance as yf
    import time

    cache_key = f"{ticker.upper()}_{interval}"
    now_ts = time.time()
    
    is_open, status_desc, session_time = is_indian_market_open()
    # Cache TTL: 15 seconds if market is live; 5 minutes if market is closed
    ttl = 15 if is_open else 300
    
    if cache_key in _INTRADAY_CACHE:
        cached_ts, cached_df, cached_meta = _INTRADAY_CACHE[cache_key]
        if (now_ts - cached_ts) < ttl:
            return cached_df.copy(), dict(cached_meta)

    ticker_clean = ticker.upper().strip()
    candidates = resolve_exchange_symbols(ticker_clean)

    # Map requested interval to yfinance base interval + optional pandas resample
    interval_clean = interval.lower().strip()
    yf_interval = "5m"
    resample_freq: str | None = None

    if interval_clean in ("1m", "1min"):
        yf_interval = "1m"
    elif interval_clean in ("3m", "3min"):
        yf_interval = "1m"
        resample_freq = "3min"
    elif interval_clean in ("5m", "5min"):
        yf_interval = "5m"
    elif interval_clean in ("10m", "10min"):
        yf_interval = "1m"
        resample_freq = "10min"
    elif interval_clean in ("15m", "15min"):
        yf_interval = "15m"
    elif interval_clean in ("30m", "30min"):
        yf_interval = "5m"
        resample_freq = "30min"
    elif interval_clean in ("1h", "60m", "1hour"):
        yf_interval = "60m"
    else:
        yf_interval = interval_clean

    last_err: Exception | None = None
    for sym in candidates:
        try:
            t = yf.Ticker(sym)
            hist = t.history(period="1d", interval=yf_interval)
            
            # If 1d is empty (e.g. over weekend or after hours), look back up to 5d and take latest trading day
            if hist.empty:
                hist_multi = t.history(period="5d", interval=yf_interval)
                if not hist_multi.empty:
                    last_day = hist_multi.index.normalize().max()
                    hist = hist_multi[hist_multi.index.normalize() == last_day]
                    
            if hist.empty:
                continue

            # Apply resample if custom interval requested (3m, 10m, 30m) aligned to NSE market open
            if resample_freq and not hist.empty:
                hist = (
                    hist.resample(resample_freq, origin="start")
                    .agg({
                        "Open": "first",
                        "High": "max",
                        "Low": "min",
                        "Close": "last",
                        "Volume": "sum",
                    })
                    .dropna(subset=["Close"])
                )

            prev_close = None
            try:
                prev_close = float(getattr(t.fast_info, "previous_close", 0) or 0)
            except Exception:
                pass
            if not prev_close or prev_close <= 0:
                prev_close = float(hist["Open"].iloc[0])

            day_high = None
            day_low = None
            day_volume = None
            try:
                day_high = float(getattr(t.fast_info, "day_high", 0) or hist["High"].max())
                day_low = float(getattr(t.fast_info, "day_low", 0) or hist["Low"].min())
                day_volume = int(getattr(t.fast_info, "last_volume", 0) or 0)
            except Exception:
                pass
            if not day_volume or day_volume <= 0:
                day_volume = int(hist["Volume"].fillna(0).sum())

            hist = hist.reset_index()
            dt_col = "Datetime" if "Datetime" in hist.columns else "Date"
            
            df = pd.DataFrame({
                "datetime": hist[dt_col],
                "date": hist[dt_col].dt.strftime("%H:%M"),
                "timestamp": hist[dt_col].dt.strftime("%Y-%m-%d %H:%M:%S"),
                "open": hist["Open"].astype(float).values,
                "high": hist["High"].astype(float).values,
                "low": hist["Low"].astype(float).values,
                "close": hist["Close"].astype(float).values,
                "volume": hist["Volume"].fillna(0).astype(int).values,
                "synthetic": False,
            })
            
            df = _sanitize_ohlcv_df(df, "datetime")
            valid_intra, intra_issues = validate_ohlcv_dataframe(df, allow_synthetic=False, strict_ohlc=True)
            if not valid_intra:
                last_err = RuntimeError(f"Invalid intraday OHLCV from {sym}: {'; '.join(intra_issues)}")
                continue

            last_dt = pd.to_datetime(df["datetime"].iloc[-1])
            now_iso = utc_now_iso()

            last_traded_at = (
                last_dt.strftime("Today at %I:%M %p IST")
                if is_open
                else last_dt.strftime("%b %d, %Y at %I:%M %p IST (Market Close)")
            )
            session_status = (
                "🟢 LIVE MARKET SESSION (Real-time Exchange Ticks)"
                if is_open
                else f"Market Closed • {last_dt.strftime('%A')} Session (Reopens Mon 09:15 AM IST)"
            )
            
            meta = {
                "ticker": ticker_clean,
                "symbol": sym,
                "source": f"yfinance:{sym}",
                "is_market_open": is_open,
                "is_synthetic": False,
                "data_quality": "validated",
                "session_status": session_status,
                "last_traded_at": last_traded_at,
                "session_date": last_dt.strftime("%A, %b %d, %Y"),
                "previous_close": prev_close,
                "day_open": float(df["open"].iloc[0]),
                "day_high": day_high,
                "day_low": day_low,
                "day_volume": day_volume,
                "interval": interval,
                "points_count": len(df),
                "fetched_at": now_iso,
                "retrieved_at": now_iso,
                "provenance": make_provenance(
                    status="available",
                    source=f"yfinance:{sym}",
                    timestamp=last_dt.isoformat(),
                    fetched_at=now_iso,
                    is_synthetic=False,
                    data_quality="validated",
                ),
            }
            
            _INTRADAY_CACHE[cache_key] = (now_ts, df, meta)
            return df, meta
        except Exception as exc:
            last_err = exc
            continue

    raise RuntimeError(f"Could not fetch intraday data for {ticker_clean} (tried {candidates}): {last_err}")


def merge_live_intraday_session(df_daily: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """Merge live intraday candles into daily OHLCV series for point-in-time calculation."""
    if df_daily is None or df_daily.empty:
        return df_daily

    try:
        df_intraday, intra_meta = fetch_intraday_ohlcv(ticker)
        if df_intraday is None or df_intraday.empty:
            return df_daily
        if "synthetic" in df_intraday.columns and df_intraday["synthetic"].fillna(False).astype(bool).any():
            return df_daily

        if "datetime" in df_intraday.columns:
            intra_ts = pd.to_datetime(df_intraday["datetime"].iloc[-1])
        elif "date" in df_intraday.columns:
            intra_ts = pd.to_datetime(df_intraday["date"].iloc[-1])
        else:
            return df_daily

        session_date = pd.Timestamp(intra_ts.date())
        df_res = df_daily.copy()
        df_res["date"] = pd.to_datetime(df_res["date"])

        day_open = float(intra_meta.get("day_open") if intra_meta.get("day_open") is not None else df_intraday["open"].iloc[0])
        day_high = float(intra_meta.get("day_high") if intra_meta.get("day_high") is not None else df_intraday["high"].max())
        day_low = float(intra_meta.get("day_low") if intra_meta.get("day_low") is not None else df_intraday["low"].min())
        day_close = float(df_intraday["close"].iloc[-1])
        day_volume = int(intra_meta.get("day_volume") if intra_meta.get("day_volume") is not None else df_intraday["volume"].sum())

        last_daily_date = pd.Timestamp(df_res["date"].max().date())
        if session_date > last_daily_date:
            new_row = pd.DataFrame([{
                "date": session_date,
                "open": day_open,
                "high": max(day_high, day_open, day_close),
                "low": min(day_low, day_open, day_close),
                "close": day_close,
                "volume": max(0, day_volume),
                "delivery_pct": np.nan,
                "synthetic": False,
                "source": intra_meta.get("source", "yfinance_intraday"),
            }])
            df_res = pd.concat([df_res, new_row], ignore_index=True)
        elif session_date == last_daily_date:
            idx = df_res.index[-1]
            df_res.at[idx, "high"] = max(float(df_res.at[idx, "high"]), day_high, day_close)
            df_res.at[idx, "low"] = min(float(df_res.at[idx, "low"]), day_low, day_close)
            df_res.at[idx, "close"] = day_close
            df_res.at[idx, "volume"] = max(int(df_res.at[idx, "volume"]), day_volume)

        return df_res.sort_values("date").reset_index(drop=True)
    except Exception as exc:
        logger.debug("Failed merging live intraday session for %s: %s", ticker, exc)
        return df_daily


def make_synthetic_intraday(
    ticker: str,
    base_price: float = 150.0,
    session_status: str | None = None,
    last_traded_at: str | None = None,
    interval: str = "5m",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Explicit test/offline replay intraday generator — NEVER call in production paths."""
    logger.warning("Generating SYNTHETIC intraday OHLCV for %s (non-production test/replay only)", ticker)
    rng = np.random.default_rng(abs(hash(ticker)) % (2**32))
    
    freq_map = {
        "1m": "1min",
        "1min": "1min",
        "3m": "3min",
        "3min": "3min",
        "5m": "5min",
        "5min": "5min",
        "10m": "10min",
        "10min": "10min",
        "15m": "15min",
        "15min": "15min",
        "30m": "30min",
        "30min": "30min",
        "1h": "60min",
        "60m": "60min",
        "1hour": "60min",
    }
    freq = freq_map.get(interval.lower().strip(), "5min")
    session_day = date.today().isoformat()
    times = pd.date_range(f"{session_day} 09:15", f"{session_day} 15:30", freq=freq)
    n = len(times)
    
    drift = rng.normal(0, 0.003, n).cumsum()
    close_vals = base_price * (1 + drift)
    open_vals = np.roll(close_vals, 1)
    open_vals[0] = base_price
    
    spread = np.abs(rng.normal(0, 0.002, n)) * base_price
    high_vals = np.maximum(close_vals, open_vals) + spread
    low_vals = np.minimum(close_vals, open_vals) - spread
    vol_vals = rng.integers(5000, 80000, n)
    
    df = pd.DataFrame({
        "datetime": times,
        "date": times.strftime("%H:%M"),
        "timestamp": times.strftime("%Y-%m-%d %H:%M:%S"),
        "open": np.round(open_vals, 2),
        "high": np.round(high_vals, 2),
        "low": np.round(low_vals, 2),
        "close": np.round(close_vals, 2),
        "volume": vol_vals,
        "synthetic": True,
        "source": "synthetic_replay",
    })
    
    final_status = session_status or "Synthetic Replay (Test/Demo Only — Not Live Market Data)"
    final_traded_at = last_traded_at or None
    now_iso = utc_now_iso()
    
    meta = {
        "ticker": ticker.upper(),
        "symbol": ticker.upper(),
        "source": "synthetic_replay",
        "is_market_open": False,
        "is_synthetic": True,
        "data_quality": "synthetic_only",
        "session_status": final_status,
        "last_traded_at": final_traded_at,
        "session_date": session_day,
        "previous_close": round(base_price, 2),
        "interval": interval,
        "points_count": n,
        "fetched_at": now_iso,
        "retrieved_at": now_iso,
        "provenance": make_provenance(
            status="partial",
            source="synthetic_replay",
            timestamp=session_day,
            fetched_at=now_iso,
            is_synthetic=True,
            data_quality="synthetic_only",
        ),
    }
    return df, meta


def load_intraday_ohlcv(
    ticker: str,
    interval: str = "5m",
    allow_synthetic: bool = False,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Load real intraday OHLCV via yfinance; raises on unavailability unless allow_synthetic=True."""
    ticker_clean = ticker.upper().strip()
    try:
        return fetch_intraday_ohlcv(ticker_clean, interval=interval)
    except Exception as exc:
        logger.warning("Live intraday fetch failed for %s: %s", ticker_clean, exc)
        if not allow_synthetic:
            raise
        
        base_price = 150.0
        last_recorded_date = None
        is_sebi_suspended = ticker_clean in ["CLOUD", "VARANIUM", "TRAFIKSOL"]
        is_merger_suspended = ticker_clean in ["JBCHEPHARM"]
        
        try:
            cache = _cache_path(ticker_clean)
            if cache.exists():
                daily_df = pd.read_parquet(cache)
                if not daily_df.empty and "close" in daily_df and (
                    "synthetic" not in daily_df.columns or not daily_df["synthetic"].fillna(False).astype(bool).any()
                ):
                    base_price = float(daily_df["close"].dropna().iloc[-1])
                    if "date" in daily_df:
                        last_d = pd.to_datetime(daily_df["date"]).max()
                        last_recorded_date = last_d.strftime("%b %d, %Y at 03:30 PM IST (Daily Close)")
        except Exception:
            pass
            
        status = (
            "Synthetic Replay (SEBI Regulatory Order — Non-Production Test Data)"
            if is_sebi_suspended
            else (
                "Synthetic Replay (Scheme of Amalgamation — Non-Production Test Data)"
                if is_merger_suspended
                else "Synthetic Replay (Test/Demo Only — Not Live Market Data)"
            )
        )
        
        return make_synthetic_intraday(
            ticker_clean,
            base_price=base_price,
            session_status=status,
            last_traded_at=last_recorded_date,
            interval=interval,
        )

