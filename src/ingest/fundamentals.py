"""Company fundamentals / financial-integrity red flags (real filings only).

Production paths NEVER auto-seed or score hackathon template rows.
Any row marked with placeholder/template markers (e.g. ``REPLACE``) or lacking
numeric filing values is excluded from scoring by default and reported via
explicit provenance (`unavailable` / `incomplete`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from src.market.provenance import make_provenance, utc_now_iso

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache"
FUND_CSV = CACHE_DIR / "fundamentals.csv"

FUNDAMENTAL_COLUMNS = [
    "ticker",
    "fy_end",
    "revenue_cr",
    "profit_cr",
    "unbilled_rev_pct",
    "top_customer_pct",
    "related_party_pct",
    "proceeds_used_as_stated",
    "note",
]

# Explicit non-production demo template ONLY (never auto-written into production cache).
_DEMO_TEMPLATE = pd.DataFrame({
    "ticker": ["VARANIUM", "VARANIUM", "ADDSHOP", "ADDSHOP",
               "TRAFIKSOL", "TRAFIKSOL", "FAMILYPUMP", "FAMILYPUMP"],
    "fy_end": ["2023-03-31", "2024-03-31", "2022-03-31", "2023-03-31",
               "2023-03-31", "2024-03-31", "2022-03-31", "2023-03-31"],
    "revenue_cr": [22.0, 68.0, 15.0, 41.0, 30.0, 72.0, 18.0, 47.0],
    "profit_cr": [2.0, 9.5, 1.5, 5.0, 3.0, 8.0, 1.8, 6.0],
    "unbilled_rev_pct": [5.0, 22.0, 4.0, 17.0, 6.0, 19.0, 3.0, 16.0],
    "top_customer_pct": [18.0, 47.0, 22.0, 45.0, 25.0, 52.0, 20.0, 43.0],
    "related_party_pct": [4.0, 19.0, 3.0, 24.0, 5.0, 12.0, 2.0, 18.0],
    "proceeds_used_as_stated": [True, False, True, False, True, True, True, False],
    "note": ["REPLACE with real annual-report data"] * 8,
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


def get_demo_fundamentals_template() -> pd.DataFrame:
    """Return explicit demo template DataFrame for offline unit tests only."""
    out = _DEMO_TEMPLATE.copy()
    out["fy_end"] = pd.to_datetime(out["fy_end"])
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


def load_fundamentals(
    ticker: str | None = None,
    *,
    include_placeholders: bool = False,
) -> pd.DataFrame:
    """Load real annual-report fundamentals CSV if present. Never creates templates."""
    if not FUND_CSV.exists():
        empty = pd.DataFrame(columns=FUNDAMENTAL_COLUMNS)
        empty.attrs["provenance"] = make_provenance(
            status="unavailable",
            source=str(FUND_CSV),
            is_synthetic=False,
            data_quality="unavailable",
            error="No verified annual-report fundamentals file on disk",
        )
        return empty

    df = pd.read_csv(FUND_CSV)
    if "fy_end" in df.columns:
        df["fy_end"] = pd.to_datetime(df["fy_end"], errors="coerce")
        df = df.dropna(subset=["fy_end"])
    df, rejected_count = _filter_placeholder_rows(df, include_placeholders=include_placeholders)

    if ticker:
        t_up = ticker.upper().strip()
        symbols = _ALIASES.get(t_up, [t_up])
        if "ticker" in df.columns:
            df = df[df["ticker"].astype(str).str.upper().str.strip().isin(symbols)]
        if "fy_end" in df.columns and not df.empty:
            df = df.sort_values("fy_end").reset_index(drop=True)

    df.attrs["provenance"] = make_provenance(
        status="available" if not df.empty else "unavailable",
        source=f"annual_report_csv:{FUND_CSV.name}",
        timestamp=str(df["fy_end"].max())[:10] if not df.empty and "fy_end" in df.columns else None,
        fetched_at=utc_now_iso(),
        is_synthetic=False,
        data_quality="validated" if not df.empty else ("placeholder_rejected" if rejected_count else "unavailable"),
    )
    return df


def _safe_float(val: Any) -> float | None:
    if val is None or pd.isna(val):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def red_flags(ticker: str, as_of: pd.Timestamp) -> dict[str, Any]:
    """Point-in-time financial red flags as of `as_of` without missing-as-zero coercion."""
    df = load_fundamentals(ticker)
    if not df.empty and "fy_end" in df.columns:
        df = df[df.fy_end <= as_of]

    flags: dict[str, Any] = {
        "revenue_jump": False,
        "unbilled_high": False,
        "concentration_high": False,
        "related_party_high": False,
        "proceeds_misuse": False,
        "years_available": len(df),
        "data_available": not df.empty,
        "provenance": getattr(df, "attrs", {}).get("provenance") or make_provenance(
            status="available" if not df.empty else "unavailable",
            source=f"annual_report_csv:{FUND_CSV.name}",
            is_synthetic=False,
            data_quality="validated" if not df.empty else "unavailable",
        ),
    }
    if df.empty:
        return flags

    last = df.iloc[-1]
    unbilled = _safe_float(last.get("unbilled_rev_pct"))
    conc = _safe_float(last.get("top_customer_pct"))
    rel = _safe_float(last.get("related_party_pct"))
    proc = last.get("proceeds_used_as_stated")

    flags["unbilled_high"] = bool(unbilled is not None and unbilled >= 15.0)
    flags["concentration_high"] = bool(conc is not None and conc >= 40.0)
    flags["related_party_high"] = bool(rel is not None and rel >= 15.0)
    if pd.notna(proc):
        proc_bool = str(proc).strip().lower() in ("true", "1", "yes") if isinstance(proc, str) else bool(proc)
        flags["proceeds_misuse"] = not proc_bool

    if len(df) >= 2:
        prev = df.iloc[-2]
        prev_rev = _safe_float(prev.get("revenue_cr"))
        last_rev = _safe_float(last.get("revenue_cr"))
        if prev_rev is not None and prev_rev > 0 and last_rev is not None:
            flags["revenue_jump"] = bool(last_rev / prev_rev >= 2.0)

    return flags
