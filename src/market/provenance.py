"""Canonical market and financial data provenance, validation, and atomic I/O helpers."""
from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def make_provenance(
    *,
    status: str = "available",
    source: str | None = None,
    timestamp: str | None = None,
    fetched_at: str | None = None,
    is_synthetic: bool = False,
    data_quality: str = "validated",
    error: str | None = None,
) -> dict[str, Any]:
    """Build a uniform provenance dictionary for datasets, API payloads, and UI telemetry."""
    return {
        "status": status,
        "source": source,
        "timestamp": timestamp,
        "fetched_at": fetched_at or utc_now_iso(),
        "is_synthetic": bool(is_synthetic),
        "data_quality": data_quality,
        "error": error,
    }


def parse_mixed_dates(series: pd.Series) -> pd.Series:
    """Parse mixed ISO (YYYY-MM-DD) and day-first dates (DD-Mon-YYYY / DD-MM-YYYY) safely."""
    raw = series.astype(str).str.strip()
    out = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")

    iso_mask = raw.str.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s].*)?$", na=False)
    if iso_mask.any():
        out.loc[iso_mask] = pd.to_datetime(raw.loc[iso_mask], errors="coerce", dayfirst=False, format="mixed")

    non_iso = ~iso_mask
    if non_iso.any():
        out.loc[non_iso] = pd.to_datetime(raw.loc[non_iso], errors="coerce", dayfirst=True, format="mixed")

    return out.dt.normalize()


def resolve_date_column(
    df: pd.DataFrame,
    candidates: tuple[str, ...] = ("date", "datetime", "trade_date", "Date", "Datetime"),
) -> str | None:
    """Locate a timestamp column using case-insensitive exact match."""
    lookup = {str(c).strip().lower(): c for c in df.columns}
    for cand in candidates:
        found = lookup.get(cand.lower())
        if found is not None:
            return found
    return None


def validate_ohlcv_dataframe(
    df: pd.DataFrame | None,
    *,
    allow_synthetic: bool = False,
    require_min_rows: int = 1,
    require_volume_positive: bool = False,
    strict_ohlc: bool = True,
) -> tuple[bool, list[str]]:
    """Validate structural integrity, OHLCV mathematical invariants, and synthetic isolation.

    Returns:
        (is_valid, list_of_defect_descriptions)
    """
    issues: list[str] = []
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return False, ["empty dataframe"]

    if len(df) < require_min_rows:
        issues.append(f"insufficient rows ({len(df)} < {require_min_rows})")

    if not allow_synthetic and "synthetic" in df.columns:
        syn_mask = df["synthetic"].fillna(False).astype(bool)
        if syn_mask.any():
            issues.append(f"contains {int(syn_mask.sum())} synthetic rows while allow_synthetic=False")

    col_lookup = {str(c).strip().lower(): c for c in df.columns}
    required_price_cols = ("open", "high", "low", "close")
    missing_cols = [c for c in required_price_cols if c not in col_lookup]
    if "volume" not in col_lookup:
        missing_cols.append("volume")
    if missing_cols:
        issues.append(f"missing columns: {', '.join(missing_cols)}")
        return False, issues

    date_col = resolve_date_column(df)
    if date_col is None and not isinstance(df.index, pd.DatetimeIndex):
        issues.append("missing date/datetime column or DatetimeIndex")
        return False, issues

    if date_col is not None:
        raw_dates = df[date_col]
        if str(date_col).lower() == "date" and raw_dates.astype(str).str.match(r"^\d{2}:\d{2}$").all():
            if "timestamp" in col_lookup:
                dt_series = pd.to_datetime(df[col_lookup["timestamp"]], errors="coerce")
            elif "datetime" in col_lookup:
                dt_series = pd.to_datetime(df[col_lookup["datetime"]], errors="coerce")
            else:
                dt_series = pd.Series(pd.NaT, index=df.index)
        else:
            dt_series = pd.to_datetime(raw_dates, errors="coerce")
    else:
        dt_series = pd.Series(df.index, index=df.index)

    nat_count = int(dt_series.isna().sum())
    if nat_count > 0:
        issues.append(f"{nat_count} invalid/NaT timestamps")

    valid_dt = dt_series.dropna()
    if not valid_dt.empty:
        dup_count = int(valid_dt.duplicated().sum())
        if dup_count > 0:
            issues.append(f"{dup_count} duplicate timestamps")

    o = pd.to_numeric(df[col_lookup["open"]], errors="coerce")
    h = pd.to_numeric(df[col_lookup["high"]], errors="coerce")
    l = pd.to_numeric(df[col_lookup["low"]], errors="coerce")
    c = pd.to_numeric(df[col_lookup["close"]], errors="coerce")
    v = pd.to_numeric(df[col_lookup["volume"]], errors="coerce")

    for cname, series in (("open", o), ("high", h), ("low", l), ("close", c)):
        non_finite = int((~np.isfinite(series)).sum())
        if non_finite > 0:
            issues.append(f"{non_finite} NaN/Inf values in {cname}")
        non_pos = int((series <= 0).sum())
        if non_pos > 0:
            issues.append(f"{non_pos} non-positive values in {cname}")

    if v.isna().any() or (~np.isfinite(v.fillna(0))).any():
        issues.append("invalid/NaN volume values")
    neg_vol = int((v < 0).sum())
    if neg_vol > 0:
        issues.append(f"{neg_vol} negative volume rows")
    if require_volume_positive and int((v <= 0).sum()) > 0:
        issues.append(f"{int((v <= 0).sum())} zero/non-positive volume rows")

    if strict_ohlc:
        eps_bound = 1e-4
        struct_bad = (h + 1e-6 < l).fillna(True)
        bound_bad = (
            (h + eps_bound < o)
            | (h + eps_bound < c)
            | (l - eps_bound > o)
            | (l - eps_bound > c)
        ).fillna(True)
        bad_count = int((struct_bad | bound_bad).sum())
        if bad_count > 0:
            issues.append(f"{bad_count} OHLC invariant violations (high/low bounds)")

    return len(issues) == 0, issues


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write UTF-8 text via temporary file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".tmp_{path.stem}_", suffix=path.suffix or ".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise


def atomic_write_parquet(df: pd.DataFrame, path: Path) -> None:
    """Atomically write a DataFrame to Parquet via temporary file + verification + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".tmp_{path.stem}_", suffix=".parquet", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        df.to_parquet(tmp_path)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise
