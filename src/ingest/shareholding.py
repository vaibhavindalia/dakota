"""Shareholding-pattern ingestion (verified exchange filings only).

Production paths NEVER auto-seed or score hackathon template rows.
Any row containing placeholder markers (e.g. ``REPLACE``) is filtered out so
missing BSE/NSE quarterly shareholding data stays explicitly unavailable.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from src.market.provenance import make_provenance, utc_now_iso

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache"
SH_CSV = CACHE_DIR / "shareholding.csv"

SHAREHOLDING_COLUMNS = ["ticker", "quarter_end", "promoter_pct", "public_pct", "note"]

# Explicit non-production demo template ONLY (never auto-written into production cache).
_DEMO_TEMPLATE = pd.DataFrame({
    "ticker": ["VARANIUM", "VARANIUM", "VARANIUM",
               "ADDSHOP", "ADDSHOP", "ADDSHOP",
               "TRAFIKSOL", "TRAFIKSOL", "TRAFIKSOL",
               "FAMILYPUMP", "FAMILYPUMP", "FAMILYPUMP"],
    "quarter_end": ["2023-09-30", "2023-12-31", "2024-03-31",
                    "2023-03-31", "2023-06-30", "2023-09-30",
                    "2023-06-30", "2023-09-30", "2023-12-31",
                    "2023-06-30", "2023-09-30", "2023-12-31"],
    "promoter_pct": [62.0, 55.0, 48.0,
                     58.0, 52.0, 45.0,
                     60.0, 53.0, 50.0,
                     57.0, 50.0, 44.0],
    "public_pct": [38.0, 45.0, 52.0,
                   42.0, 48.0, 55.0,
                   40.0, 47.0, 50.0,
                   43.0, 50.0, 56.0],
    "note": ["REPLACE with real BSE filing data"] * 12,
})

_PLACEHOLDER_MARKERS = ("REPLACE", "PLACEHOLDER", "TEMPLATE", "SYNTHETIC", "MOCK")

_ALIASES: dict[str, list[str]] = {
    "CLOUD": ["CLOUD", "VARANIUM"],
    "VARANIUM": ["VARANIUM", "CLOUD"],
    "ASRL": ["ASRL", "ADDSHOP"],
    "ADDSHOP": ["ADDSHOP", "ASRL"],
    "AFCOM": ["AFCOM", "FAMILYPUMP"],
    "FAMILYPUMP": ["FAMILYPUMP", "AFCOM"],
}


def get_demo_shareholding_template() -> pd.DataFrame:
    """Return explicit demo template DataFrame for offline unit tests only."""
    out = _DEMO_TEMPLATE.copy()
    out["quarter_end"] = pd.to_datetime(out["quarter_end"])
    return out


def _filter_placeholder_rows(df: pd.DataFrame, *, include_placeholders: bool = False) -> tuple[pd.DataFrame, int]:
    if include_placeholders or df.empty:
        return df, 0
    note_col = "note" if "note" in df.columns else ("notes" if "notes" in df.columns else None)
    if note_col is None:
        return df, 0
    raw_notes = df[note_col].fillna("").astype(str).str.upper()
    bad_mask = raw_notes.apply(lambda txt: any(marker in txt for marker in _PLACEHOLDER_MARKERS))
    rejected = int(bad_mask.sum())
    return df.loc[~bad_mask].copy(), rejected


def load_shareholding(
    ticker: str | None = None,
    *,
    include_placeholders: bool = False,
) -> pd.DataFrame:
    """Load verified quarterly shareholding rows if present. Never seeds templates."""
    if not SH_CSV.exists():
        empty = pd.DataFrame(columns=SHAREHOLDING_COLUMNS)
        empty.attrs["provenance"] = make_provenance(
            status="unavailable",
            source=str(SH_CSV),
            is_synthetic=False,
            data_quality="unavailable",
            error="No verified quarterly shareholding filing file on disk",
        )
        return empty

    df = pd.read_csv(SH_CSV)
    if "quarter_end" in df.columns:
        df["quarter_end"] = pd.to_datetime(df["quarter_end"], errors="coerce")
        df = df.dropna(subset=["quarter_end"])
    df, rejected_count = _filter_placeholder_rows(df, include_placeholders=include_placeholders)

    if ticker:
        t_up = ticker.upper().strip()
        symbols = _ALIASES.get(t_up, [t_up])
        if "ticker" in df.columns:
            df = df[df["ticker"].astype(str).str.upper().str.strip().isin(symbols)]
        if "quarter_end" in df.columns and not df.empty:
            df = df.sort_values("quarter_end").reset_index(drop=True)

    df.attrs["provenance"] = make_provenance(
        status="available" if not df.empty else "unavailable",
        source=f"shareholding_csv:{SH_CSV.name}",
        timestamp=str(df["quarter_end"].max())[:10] if not df.empty and "quarter_end" in df.columns else None,
        fetched_at=utc_now_iso(),
        is_synthetic=False,
        data_quality="validated" if not df.empty else ("placeholder_rejected" if rejected_count else "unavailable"),
    )
    return df


def promoter_trend(ticker: str, as_of: pd.Timestamp) -> dict[str, Any]:
    """Point-in-time promoter/public trend as of `as_of` without missing-as-zero masking."""
    df = load_shareholding(ticker)
    if not df.empty and "quarter_end" in df.columns:
        df = df[df.quarter_end <= as_of]

    prov = getattr(df, "attrs", {}).get("provenance") or make_provenance(
        status="available" if len(df) >= 2 else "unavailable",
        source=f"shareholding_csv:{SH_CSV.name}",
        is_synthetic=False,
        data_quality="validated" if len(df) >= 2 else "incomplete",
    )

    if len(df) < 2:
        return {
            "quarters": len(df),
            "data_available": False,
            "promoter_delta_pp": None,
            "public_delta_pp": None,
            "promoter_falling": False,
            "provenance": prov,
        }

    first, last = df.iloc[0], df.iloc[-1]
    p_first = pd.to_numeric(first.get("promoter_pct"), errors="coerce")
    p_last = pd.to_numeric(last.get("promoter_pct"), errors="coerce")
    pub_first = pd.to_numeric(first.get("public_pct"), errors="coerce")
    pub_last = pd.to_numeric(last.get("public_pct"), errors="coerce")

    if pd.isna(p_first) or pd.isna(p_last):
        return {
            "quarters": len(df),
            "data_available": False,
            "promoter_delta_pp": None,
            "public_delta_pp": None,
            "promoter_falling": False,
            "provenance": prov,
        }

    p_delta = float(p_last - p_first)
    pub_delta = float(pub_last - pub_first) if (pd.notna(pub_first) and pd.notna(pub_last)) else None
    return {
        "quarters": len(df),
        "data_available": True,
        "promoter_delta_pp": round(p_delta, 2),
        "public_delta_pp": round(pub_delta, 2) if pub_delta is not None else None,
        "promoter_falling": p_delta <= -3.0,
        "provenance": prov,
    }


def days_to_lockin_expiry(
    ticker: str,
    as_of: pd.Timestamp,
    universe: pd.DataFrame | None = None,
) -> int | None:
    """Days until lock-in expiry (None if unknown)."""
    from src.ingest.market_data import load_universe
    uni = universe if universe is not None else load_universe()
    row = uni[uni.ticker == ticker]
    if row.empty or pd.isna(row.iloc[0].lockin_expiry):
        return None
    return int((row.iloc[0].lockin_expiry - as_of).days)
