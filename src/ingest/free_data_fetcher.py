"""Free data fetcher for Dakota - yfinance + Screener.in (no API key needed).

Preserves explicit None for missing provider fields (never coerces missing metrics
to 0.0), exempts banks/NBFCs from industrial debt-to-revenue thresholds, and
keys quarterly shareholding history by (ticker, quarter_label) so repeat runs
never destroy prior quarter deltas.
"""
from __future__ import annotations

import csv
import json
import logging
import sys
import time
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from src.market.provenance import atomic_write_text, make_provenance, utc_now_iso

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[2]
CACHE_DIR = BASE_DIR / "data" / "cache"
UNIVERSE_CSV = BASE_DIR / "config" / "universe.csv"

FUND_LIVE_CSV = CACHE_DIR / "fundamentals_live.csv"
SH_LIVE_CSV = CACHE_DIR / "shareholding_live.csv"

FUND_COLUMNS = [
    "ticker", "fetched_at", "source", "sector", "industry",
    "revenue_cr", "profit_cr", "total_debt_cr",
    "market_cap_cr", "pe_ratio", "price_52w_change_pct",
    "insider_pct", "insider_pct_source",
    "zero_revenue_flag", "high_debt_flag", "price_pump_flag",
    "data_quality", "notes",
]

SH_COLUMNS = [
    "ticker", "fetched_at", "source", "quarter_label",
    "promoter_pct", "promoter_delta_pp", "promoter_dumping_flag",
    "public_pct", "data_quality", "notes",
]

_FINANCIAL_INDUSTRY_KEYWORDS = (
    "bank", "nbfc", "credit", "lending", "financial", "insurance",
    "mortgage", "housing finance", "capital market", "asset management",
)
_FINANCIAL_TICKER_HINTS = (
    "BANK", "FINANCE", "FINSERV", "CHOLAFIN", "BAJFINANCE", "BAJAJFINSV",
    "HDFC", "ICICI", "KOTAK", "MUTHOOT", "MANAPPURAM", "SBICARD",
    "LICHSGFIN", "SHRIRAMFIN", "IDFCFIRSTB", "BANDHANBNK", "INDUSINDBK",
)


def is_financial_sector(
    ticker: str = "",
    sector: str | None = None,
    industry: str | None = None,
) -> bool:
    """Return True for banks, NBFCs, insurers, and lending financial institutions."""
    sec = str(sector or "").lower()
    ind = str(industry or "").lower()
    if "financial" in sec or "bank" in sec:
        return True
    if any(kw in ind for kw in _FINANCIAL_INDUSTRY_KEYWORDS):
        return True
    up = str(ticker or "").upper().strip()
    return any(hint in up for hint in _FINANCIAL_TICKER_HINTS)


def _to_cr(val: Any) -> float | None:
    """Convert INR raw amount to Crores while strictly preserving None/NaN as None."""
    if val is None or pd.isna(val):
        return None
    try:
        return round(float(val) / 1e7, 2)
    except (TypeError, ValueError):
        return None


def _opt_float(val: Any) -> float | None:
    if val is None or pd.isna(val):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _compute_quarter_label(today: date | None = None) -> str:
    d = today or date.today()
    q = ((d.month - 1) // 3) + 1
    return f"Q{q}-{d.year}"


def _load_tickers() -> list[dict]:
    rows = []
    with open(UNIVERSE_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("ticker"):
                rows.append(row)
    return rows


def _yf_suffix(exchange: str) -> str:
    return ".NS" if str(exchange).upper() == "NSE" else ".BO"


def _evaluate_fundamental_flags(
    *,
    ticker: str,
    sector: str,
    industry: str,
    revenue_cr: float | None,
    debt_cr: float | None,
    mc_cr: float | None,
    price_pump_pct: float | None,
) -> tuple[bool, bool, bool]:
    """Compute conservative flags ONLY from non-missing numeric evidence."""
    is_fin = is_financial_sector(ticker, sector, industry)
    # Zero-revenue shell flag ONLY when revenue is explicitly reported (not None) < 1 Cr AND sizable cap
    zero_revenue = bool(
        revenue_cr is not None
        and revenue_cr < 1.0
        and mc_cr is not None
        and mc_cr > 10.0
    )
    # Banks/NBFCs hold customer borrowings as core operating capital; exempt from industrial D/R check
    high_debt = bool(
        not is_fin
        and revenue_cr is not None
        and revenue_cr > 0.5
        and debt_cr is not None
        and (debt_cr / revenue_cr > 3.0)
    )
    price_pump = bool(price_pump_pct is not None and price_pump_pct > 500.0)
    return zero_revenue, high_debt, price_pump


def _fetch_yfinance(ticker: str, exchange: str) -> dict[str, Any] | None:
    """Fetch fundamentals from Yahoo Finance trying canonical NSE/BSE/SME symbols. Returns None on failure."""
    try:
        import yfinance as yf  # type: ignore
    except ImportError:
        logger.warning("yfinance not installed. Run: pip install yfinance")
        return None

    from src.ingest.market_data import resolve_exchange_symbols
    preferred = ticker + _yf_suffix(exchange)
    candidates = [preferred] + [s for s in resolve_exchange_symbols(ticker) if s != preferred]

    info: dict[str, Any] | None = None
    symbol = preferred
    mc = None
    for cand in candidates:
        try:
            cand_info = yf.Ticker(cand).info
            if not cand_info:
                continue
            cand_mc = cand_info.get("marketCap")
            cand_price = cand_info.get("regularMarketPrice")
            if cand_mc is not None or cand_price is not None:
                info = cand_info
                symbol = cand
                mc = cand_mc
                break
        except Exception:
            continue

    if not info:
        return None

    try:

        revenue_cr = _to_cr(info.get("totalRevenue"))
        debt_cr = _to_cr(info.get("totalDebt"))
        mc_cr = _to_cr(mc)
        profit_cr = _to_cr(info.get("netIncomeToCommon"))
        sector = str(info.get("sector") or "")
        industry = str(info.get("industry") or "")

        w52 = _opt_float(info.get("52WeekChange"))
        price_pump_pct = round(w52 * 100, 1) if w52 is not None else None

        insider_raw = _opt_float(info.get("heldPercentInsiders"))
        insider_pct = round(insider_raw * 100, 2) if insider_raw is not None else None

        pe_raw = _opt_float(info.get("trailingPE"))
        pe = round(pe_raw, 1) if pe_raw is not None else None

        zero_revenue, high_debt, price_pump = _evaluate_fundamental_flags(
            ticker=ticker,
            sector=sector,
            industry=industry,
            revenue_cr=revenue_cr,
            debt_cr=debt_cr,
            mc_cr=mc_cr,
            price_pump_pct=price_pump_pct,
        )
        quality = (
            "validated"
            if (revenue_cr is not None and profit_cr is not None and mc_cr is not None)
            else "incomplete"
        )

        return {
            "ticker": ticker,
            "fetched_at": utc_now_iso(),
            "source": "yfinance",
            "sector": sector,
            "industry": industry,
            "revenue_cr": revenue_cr,
            "profit_cr": profit_cr,
            "total_debt_cr": debt_cr,
            "market_cap_cr": mc_cr,
            "pe_ratio": pe,
            "price_52w_change_pct": price_pump_pct,
            "insider_pct": insider_pct,
            "insider_pct_source": "yfinance",
            "zero_revenue_flag": zero_revenue,
            "high_debt_flag": high_debt,
            "price_pump_flag": price_pump,
            "data_quality": quality,
            "notes": f"Yahoo Finance {symbol}",
        }
    except Exception as exc:
        logger.debug("yfinance failed for %s: %s", symbol, exc)
        return None


def _fetch_screener(ticker: str) -> dict[str, Any] | None:
    """Fetch basic fundamentals from Screener.in public JSON endpoint (free, no login)."""
    url = "https://www.screener.in/api/company/" + ticker + "/?format=json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())

        ratios: dict = {}
        src = data.get("consolidated") or data.get("standalone") or {}
        for section in src.get("ratios", []):
            ratios[section.get("name", "")] = section.get("values", [])

        def _last(key: str) -> float | None:
            vals = ratios.get(key, [])
            if vals:
                try:
                    return float(str(vals[-1]).replace(",", "").replace("%", ""))
                except (ValueError, TypeError):
                    pass
            return None

        revenue_cr = _last("Sales")
        profit_cr = _last("Net Profit")
        debt_cr = _last("Borrowings")
        mc_cr = _last("Market Cap")
        pe = _last("Price to Earning")
        sector = str(data.get("sector", "") or "")
        industry = str(data.get("industry", "") or "")

        promoter_pct: float | None = None
        for row in data.get("shareholding_pattern", {}).get("rows", []):
            if "Promoter" in str(row.get("name", "")):
                vals = row.get("values", [])
                if vals:
                    try:
                        promoter_pct = float(str(vals[-1]).replace(",", "").replace("%", ""))
                    except (ValueError, TypeError):
                        pass
                break

        zero_revenue, high_debt, _ = _evaluate_fundamental_flags(
            ticker=ticker,
            sector=sector,
            industry=industry,
            revenue_cr=revenue_cr,
            debt_cr=debt_cr,
            mc_cr=mc_cr,
            price_pump_pct=None,
        )
        quality = (
            "validated"
            if (revenue_cr is not None and profit_cr is not None)
            else "incomplete"
        )

        return {
            "ticker": ticker,
            "fetched_at": utc_now_iso(),
            "source": "screener.in",
            "sector": sector,
            "industry": industry,
            "revenue_cr": revenue_cr,
            "profit_cr": profit_cr,
            "total_debt_cr": debt_cr,
            "market_cap_cr": mc_cr,
            "pe_ratio": pe,
            "price_52w_change_pct": None,
            "insider_pct": promoter_pct,
            "insider_pct_source": "screener.in",
            "zero_revenue_flag": zero_revenue,
            "high_debt_flag": high_debt,
            "price_pump_flag": False,
            "data_quality": quality,
            "notes": f"Screener.in {ticker}",
            "_promoter_pct": promoter_pct,
        }
    except Exception as exc:
        logger.debug("Screener.in failed for %s: %s", ticker, exc)
        return None


def fetch_stock_data(ticker: str, exchange: str) -> dict[str, Any] | None:
    """Try yfinance first, then screener.in. Returns None if both fail."""
    result = _fetch_yfinance(ticker, exchange)
    if result is None:
        logger.info("%s: yfinance failed -> trying Screener.in", ticker)
        result = _fetch_screener(ticker)
    if result is None:
        logger.warning("%s: all free sources failed", ticker)
    return result


def _upsert_csv(path: Path, new_df: pd.DataFrame, key: str | list[str]) -> None:
    """Atomically upsert rows matching scalar or composite key columns."""
    if new_df.empty:
        return
    keys = [key] if isinstance(key, str) else list(key)
    if path.exists():
        old_df = pd.read_csv(path)
        for k in keys:
            if k not in old_df.columns:
                old_df[k] = ""
            old_df[k] = old_df[k].fillna("").astype(str)
            new_df[k] = new_df[k].fillna("").astype(str)
        if len(keys) == 1:
            k0 = keys[0]
            old_df = old_df[~old_df[k0].isin(new_df[k0])]
        else:
            existing_tuples = set(zip(*(new_df[k] for k in keys)))
            keep_mask = [tup not in existing_tuples for tup in zip(*(old_df[k] for k in keys))]
            old_df = old_df.loc[keep_mask]
        combined = pd.concat([old_df, new_df], ignore_index=True)
    else:
        combined = new_df
    atomic_write_text(path, combined.to_csv(index=False), encoding="utf-8")
    logger.info("Saved %d rows -> %s", len(new_df), path)


def fetch_all_and_save(tickers: list[dict] | None = None) -> dict[str, int]:
    """Fetch all tickers in universe and update CSV caches atomically. Returns stats."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    rows_in = tickers or _load_tickers()
    fund_rows: list[dict] = []
    sh_rows: list[dict] = []
    stats = {"ok": 0, "failed": 0, "total": len(rows_in)}
    q_label = _compute_quarter_label()

    prev_sh = pd.read_csv(SH_LIVE_CSV) if SH_LIVE_CSV.exists() else pd.DataFrame(columns=SH_COLUMNS)

    for row in rows_in:
        ticker = str(row.get("ticker", "")).upper().strip()
        exchange = str(row.get("exchange", "NSE")).upper().strip()
        if not ticker:
            continue

        logger.info("Fetching %s (%s)...", ticker, exchange)
        data = fetch_stock_data(ticker, exchange)

        if data:
            fund_row = {col: data.get(col) for col in FUND_COLUMNS}
            fund_row["ticker"] = ticker
            fund_rows.append(fund_row)

            promoter_pct = (
                data.get("insider_pct")
                if data.get("insider_pct") is not None
                else data.get("_promoter_pct")
            )
            if promoter_pct is not None:
                p_val = float(promoter_pct)
                delta = None
                dumping = False
                if not prev_sh.empty and "ticker" in prev_sh.columns:
                    prior = prev_sh[prev_sh["ticker"].astype(str).str.upper() == ticker]
                    if "quarter_label" in prior.columns:
                        prior_diff_q = prior[prior["quarter_label"].astype(str) != q_label]
                        ref_df = prior_diff_q if not prior_diff_q.empty else prior[prior["quarter_label"].astype(str) == q_label]
                    else:
                        ref_df = prior
                    if not prior.empty:
                        # Only overwrite delta using a genuinely different quarter, or preserve prior stored delta on repeat same-day run
                        if "quarter_label" in prior.columns:
                            diff_q = prior[prior["quarter_label"].astype(str) != q_label]
                            if not diff_q.empty:
                                prev_pct = _opt_float(diff_q.iloc[-1].get("promoter_pct"))
                                if prev_pct is not None:
                                    delta = round(p_val - prev_pct, 2)
                                    dumping = delta <= -5.0
                            else:
                                existing_same_q = prior[prior["quarter_label"].astype(str) == q_label]
                                if not existing_same_q.empty:
                                    delta = _opt_float(existing_same_q.iloc[-1].get("promoter_delta_pp"))
                                    dumping = bool(delta is not None and delta <= -5.0)
                sh_rows.append({
                    "ticker": ticker,
                    "fetched_at": data["fetched_at"],
                    "source": data.get("insider_pct_source", "yfinance"),
                    "quarter_label": q_label,
                    "promoter_pct": p_val,
                    "promoter_delta_pp": delta,
                    "promoter_dumping_flag": dumping,
                    "public_pct": round(100.0 - p_val, 2),
                    "data_quality": "validated",
                    "notes": f"Auto-fetched {date.today()}",
                })
            stats["ok"] += 1
        else:
            stats["failed"] += 1

        time.sleep(0.35)

    if fund_rows:
        _upsert_csv(FUND_LIVE_CSV, pd.DataFrame(fund_rows, columns=FUND_COLUMNS), key="ticker")
    if sh_rows:
        _upsert_csv(SH_LIVE_CSV, pd.DataFrame(sh_rows, columns=SH_COLUMNS), key=["ticker", "quarter_label"])

    logger.info("Done. OK=%d Failed=%d Total=%d", stats["ok"], stats["failed"], stats["total"])
    return stats


def load_live_fundamentals(ticker: str | None = None) -> pd.DataFrame:
    """Load live fundamentals cache. Returns empty DataFrame with unavailable provenance if missing."""
    if not FUND_LIVE_CSV.exists():
        empty = pd.DataFrame(columns=FUND_COLUMNS)
        empty.attrs["provenance"] = make_provenance(
            status="unavailable",
            source=str(FUND_LIVE_CSV),
            is_synthetic=False,
            data_quality="unavailable",
        )
        return empty
    df = pd.read_csv(FUND_LIVE_CSV)
    if ticker:
        clean = ticker.upper().strip()
        df = df[df["ticker"].astype(str).str.upper().str.strip() == clean].reset_index(drop=True)
    ts = str(df["fetched_at"].max()) if not df.empty and "fetched_at" in df.columns else None
    src = str(df["source"].iloc[-1]) if not df.empty and "source" in df.columns else "fundamentals_live.csv"
    qual = str(df["data_quality"].iloc[-1]) if not df.empty and "data_quality" in df.columns else ("validated" if not df.empty else "unavailable")
    df.attrs["provenance"] = make_provenance(
        status="available" if not df.empty else "unavailable",
        source=src,
        fetched_at=ts,
        timestamp=ts,
        is_synthetic=False,
        data_quality=qual,
    )
    return df


def load_live_shareholding(ticker: str | None = None) -> pd.DataFrame:
    """Load live shareholding cache keyed safely without destroying multi-quarter history."""
    if not SH_LIVE_CSV.exists():
        empty = pd.DataFrame(columns=SH_COLUMNS)
        empty.attrs["provenance"] = make_provenance(
            status="unavailable",
            source=str(SH_LIVE_CSV),
            is_synthetic=False,
            data_quality="unavailable",
        )
        return empty
    df = pd.read_csv(SH_LIVE_CSV)
    if ticker:
        clean = ticker.upper().strip()
        df = df[df["ticker"].astype(str).str.upper().str.strip() == clean].reset_index(drop=True)
    ts = str(df["fetched_at"].max()) if not df.empty and "fetched_at" in df.columns else None
    src = str(df["source"].iloc[-1]) if not df.empty and "source" in df.columns else "shareholding_live.csv"
    df.attrs["provenance"] = make_provenance(
        status="available" if not df.empty else "unavailable",
        source=src,
        fetched_at=ts,
        timestamp=ts,
        is_synthetic=False,
        data_quality="validated" if not df.empty else "unavailable",
    )
    return df


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
    specific = sys.argv[1].upper() if len(sys.argv) > 1 else None
    rows = _load_tickers()
    if specific:
        rows = [r for r in rows if r["ticker"].upper() == specific]
        if not rows:
            print("Ticker " + specific + " not found in universe.csv")
            sys.exit(1)
    result = fetch_all_and_save(rows)
    print(f"\nFetch complete: {result['ok']} OK | {result['failed']} failed | {result['total']} total")
