"""Phase 2 Data Integrity, Provenance & Reliability Test Suite (Isolated tmp_path fixtures)."""
from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.market.provenance import (
    atomic_write_parquet,
    make_provenance,
    parse_mixed_dates,
    validate_ohlcv_dataframe,
)


# ---------------------------------------------------------------------------
# A. Synthetic Data Isolation Tests
# ---------------------------------------------------------------------------
def test_load_ohlcv_and_intraday_default_allow_synthetic_false():
    from src.ingest import market_data

    sig_daily = inspect.signature(market_data.load_ohlcv)
    sig_intra = inspect.signature(market_data.load_intraday_ohlcv)
    assert sig_daily.parameters["allow_synthetic"].default is False
    assert sig_intra.parameters["allow_synthetic"].default is False


def test_load_ohlcv_rejects_synthetic_parquet_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.ingest import market_data

    monkeypatch.setattr(market_data, "CACHE_DIR", tmp_path)
    syn_df = market_data.make_synthetic_ohlcv("TESTSYN", start="2026-01-01", end="2026-02-01")
    syn_df.to_parquet(tmp_path / "ohlcv_TESTSYN.parquet")

    def _fail_live(*args, **kwargs):
        raise RuntimeError("offline provider")

    monkeypatch.setattr(market_data, "fetch_ohlcv", _fail_live)

    with pytest.raises(RuntimeError):
        market_data.load_ohlcv("TESTSYN", allow_synthetic=False)


def test_make_synthetic_intraday_honestly_labeled():
    from src.ingest.market_data import make_synthetic_intraday

    df, meta = make_synthetic_intraday("TESTSYN", base_price=123.45)
    assert df["synthetic"].all()
    assert meta["is_synthetic"] is True
    assert meta["source"] == "synthetic_replay"
    assert meta["data_quality"] == "synthetic_only"
    assert "Oct 09, 2026" not in str(meta.get("session_date", ""))
    assert meta["provenance"]["is_synthetic"] is True


def test_dataset_builder_rejects_synthetic_parquet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.ingest.market_data import make_synthetic_ohlcv
    from src.surveillance import dataset_builder

    monkeypatch.setattr(dataset_builder, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(dataset_builder, "MARKET_HISTORY_CSV", tmp_path / "missing.csv")
    syn = make_synthetic_ohlcv("TESTCASE", start="2025-01-01", end="2025-03-01")
    syn.to_parquet(tmp_path / "ohlcv_TESTCASE.parquet")

    out = dataset_builder.load_ticker_ohlcv("TESTCASE", allow_synthetic=False)
    assert out.empty
    assert out.attrs.get("provenance") == "UNAVAILABLE_DELISTED"


def test_stock_chart_unavailable_returns_no_fake_candles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import backend.main as bmain
    from src.ingest import market_data

    monkeypatch.setattr(market_data, "CACHE_DIR", tmp_path)

    def _fail_fetch(*args, **kwargs):
        raise RuntimeError("No exchange listing")

    monkeypatch.setattr(market_data, "fetch_intraday_ohlcv", _fail_fetch)
    monkeypatch.setattr(market_data, "fetch_ohlcv", _fail_fetch)

    res = bmain.stock_chart("NOSYMBOL", period="1d")
    assert res["status"] == "unavailable"
    assert res["points"] == []
    assert res["latest_price"] is None
    assert res["is_synthetic"] is False
    assert res["provenance"]["status"] == "unavailable"


# ---------------------------------------------------------------------------
# B. Parquet Validation & Repair Tests
# ---------------------------------------------------------------------------
def test_corrupted_zero_byte_and_garbage_parquets_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.ingest import market_data

    monkeypatch.setattr(market_data, "CACHE_DIR", tmp_path)
    (tmp_path / "ohlcv_ZEROBYTE.parquet").write_bytes(b"")
    (tmp_path / "ohlcv_GARBAGE.parquet").write_bytes(b"not-a-valid-parquet-footer")

    monkeypatch.setattr(market_data, "fetch_ohlcv", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))

    for sym in ("ZEROBYTE", "GARBAGE"):
        with pytest.raises(RuntimeError):
            market_data.load_ohlcv(sym, allow_synthetic=False)


def test_ohlcv_validator_catches_invariants_and_accepts_atomic_clean(tmp_path: Path):
    dates = pd.date_range("2026-01-01", periods=5, freq="B")
    valid_df = pd.DataFrame({
        "date": dates,
        "open": [100.0, 101.0, 102.0, 103.0, 104.0],
        "high": [102.0, 103.0, 104.0, 105.0, 106.0],
        "low": [99.0, 100.0, 101.0, 102.0, 103.0],
        "close": [101.0, 102.0, 103.0, 104.0, 105.0],
        "volume": [1000, 1100, 1200, 1300, 1400],
        "synthetic": [False] * 5,
    })
    ok, issues = validate_ohlcv_dataframe(valid_df, allow_synthetic=False)
    assert ok, f"Expected valid OHLCV, got {issues}"

    p = tmp_path / "clean.parquet"
    atomic_write_parquet(valid_df, p)
    re_read = pd.read_parquet(p)
    assert len(re_read) == 5

    bad_hl = valid_df.copy()
    bad_hl.loc[2, "high"] = 90.0  # high < low
    ok_bad, issues_bad = validate_ohlcv_dataframe(bad_hl, allow_synthetic=False)
    assert not ok_bad
    assert any("OHLC invariant" in x for x in issues_bad)

    bad_dup = pd.concat([valid_df, valid_df.iloc[[0]]], ignore_index=True)
    ok_dup, issues_dup = validate_ohlcv_dataframe(bad_dup, allow_synthetic=False)
    assert not ok_dup
    assert any("duplicate timestamps" in x for x in issues_dup)


def test_production_cache_contains_zero_unreadable_or_synthetic_parquets():
    cache_dir = Path(__file__).resolve().parents[1] / "data" / "cache"
    files = sorted(cache_dir.glob("ohlcv_*.parquet"))
    assert len(files) >= 2600
    unreadable = []
    synthetic = []
    for f in files:
        try:
            df = pd.read_parquet(f)
            if df.empty or "close" not in df.columns:
                unreadable.append(f.name)
            elif "synthetic" in df.columns and df["synthetic"].fillna(False).astype(bool).any():
                synthetic.append(f.name)
        except Exception as exc:
            unreadable.append(f"{f.name}: {exc}")
    assert not unreadable, f"Corrupted Parquets remain: {unreadable[:10]}"
    assert not synthetic, f"Synthetic Parquets in production cache: {synthetic[:10]}"


# ---------------------------------------------------------------------------
# C. Placeholder Removal, Missing vs Zero & Sector-Aware Fundamentals
# ---------------------------------------------------------------------------
def test_placeholders_never_auto_created_or_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.ingest import fundamentals, shareholding

    f_path = tmp_path / "fundamentals.csv"
    s_path = tmp_path / "shareholding.csv"
    monkeypatch.setattr(fundamentals, "FUND_CSV", f_path)
    monkeypatch.setattr(fundamentals, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(shareholding, "SH_CSV", s_path)
    monkeypatch.setattr(shareholding, "CACHE_DIR", tmp_path)

    df_f = fundamentals.load_fundamentals("VARANIUM")
    df_s = shareholding.load_shareholding("VARANIUM")
    assert df_f.empty and not f_path.exists()
    assert df_s.empty and not s_path.exists()
    assert df_f.attrs["provenance"]["status"] == "unavailable"
    assert df_s.attrs["provenance"]["status"] == "unavailable"

    # Even if a placeholder CSV exists on disk, rows tagged REPLACE are rejected
    fundamentals.get_demo_fundamentals_template().to_csv(f_path, index=False)
    shareholding.get_demo_shareholding_template().to_csv(s_path, index=False)
    assert fundamentals.load_fundamentals("VARANIUM").empty
    assert shareholding.load_shareholding("VARANIUM").empty


def test_missing_vs_zero_fundamentals_and_bank_leverage(monkeypatch: pytest.MonkeyPatch):
    import yfinance as yf
    from src.ingest import free_data_fetcher

    class _FakeTicker:
        def __init__(self, sym: str):
            self.sym = sym
            if sym.startswith("MISSINGREV"):
                self.info = {
                    "marketCap": 2_900_000_000,  # 290 Cr
                    "regularMarketPrice": 120.0,
                    "totalRevenue": None,
                    "totalDebt": None,
                    "netIncomeToCommon": None,
                    "sector": "Industrials",
                    "industry": "Metal Fabrication",
                }
            elif sym.startswith("AXISBANK"):
                self.info = {
                    "marketCap": 3_500_000_000_000,
                    "regularMarketPrice": 1150.0,
                    "totalRevenue": 800_000_000_000,
                    "totalDebt": 3_200_000_000_000,  # 4x revenue, normal for bank
                    "netIncomeToCommon": 250_000_000_000,
                    "sector": "Financial Services",
                    "industry": "Banks - Regional",
                }
            else:
                self.info = {
                    "marketCap": 500_000_000,  # 50 Cr
                    "regularMarketPrice": 50.0,
                    "totalRevenue": 0.0,
                    "totalDebt": 2_000_000_000,
                    "netIncomeToCommon": -10_000_000,
                    "sector": "Manufacturing",
                    "industry": "Textiles",
                }

    monkeypatch.setattr(yf, "Ticker", _FakeTicker)

    missing = free_data_fetcher._fetch_yfinance("MISSINGREV", "NSE")
    assert missing is not None
    assert missing["revenue_cr"] is None
    assert missing["total_debt_cr"] is None
    assert missing["zero_revenue_flag"] is False
    assert missing["data_quality"] == "incomplete"

    bank = free_data_fetcher._fetch_yfinance("AXISBANK", "NSE")
    assert bank is not None
    assert bank["high_debt_flag"] is False
    assert bank["data_quality"] == "validated"

    shell = free_data_fetcher._fetch_yfinance("EXPLICITSHELL", "NSE")
    assert shell is not None
    assert shell["revenue_cr"] == 0.0
    assert shell["zero_revenue_flag"] is True


def test_shareholding_composite_upsert_preserves_quarters_and_zero_pct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from src.ingest import free_data_fetcher

    sh_csv = tmp_path / "shareholding_live.csv"
    fund_csv = tmp_path / "fundamentals_live.csv"
    monkeypatch.setattr(free_data_fetcher, "SH_LIVE_CSV", sh_csv)
    monkeypatch.setattr(free_data_fetcher, "FUND_LIVE_CSV", fund_csv)
    monkeypatch.setattr(free_data_fetcher, "CACHE_DIR", tmp_path)

    pd.DataFrame([{
        "ticker": "TESTCO",
        "fetched_at": "2026-08-01T10:00:00+00:00",
        "source": "yfinance",
        "quarter_label": "Q3-2026",
        "promoter_pct": 60.0,
        "promoter_delta_pp": None,
        "promoter_dumping_flag": False,
        "public_pct": 40.0,
        "data_quality": "validated",
        "notes": "Prior quarter",
    }]).to_csv(sh_csv, index=False)

    monkeypatch.setattr(
        free_data_fetcher,
        "fetch_stock_data",
        lambda t, e: {
            "ticker": t,
            "fetched_at": "2026-11-28T10:00:00+00:00",
            "source": "yfinance",
            "sector": "Technology",
            "industry": "Software",
            "revenue_cr": 100.0,
            "profit_cr": 10.0,
            "total_debt_cr": 1.0,
            "market_cap_cr": 1000.0,
            "pe_ratio": 25.0,
            "price_52w_change_pct": 5.0,
            "insider_pct": 0.0,  # Explicit 0.0% must NOT be skipped
            "insider_pct_source": "yfinance",
            "zero_revenue_flag": False,
            "high_debt_flag": False,
            "price_pump_flag": False,
            "data_quality": "validated",
            "notes": "test",
        },
    )

    monkeypatch.setattr(free_data_fetcher, "_compute_quarter_label", lambda: "Q4-2026")
    free_data_fetcher.fetch_all_and_save([{"ticker": "TESTCO", "exchange": "NSE"}])
    # Repeat same-day call must preserve -60.0 delta against Q3-2026 rather than resetting to 0.0
    free_data_fetcher.fetch_all_and_save([{"ticker": "TESTCO", "exchange": "NSE"}])

    res = pd.read_csv(sh_csv)
    assert len(res) == 2
    q4 = res[res["quarter_label"] == "Q4-2026"].iloc[0]
    assert float(q4["promoter_pct"]) == 0.0
    assert float(q4["promoter_delta_pp"]) == -60.0
    assert bool(q4["promoter_dumping_flag"]) is True


def test_decision_engine_no_optimistic_defaults_when_unavailable(monkeypatch: pytest.MonkeyPatch):
    from src.ingest import free_data_fetcher, market_data
    from src.market.decision_engine import evaluate_investment_stance

    monkeypatch.setattr(market_data, "load_ohlcv", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(free_data_fetcher, "load_live_fundamentals", lambda *a, **k: pd.DataFrame())

    res = evaluate_investment_stance("CTRLTEST", risk_data={"score": 5.0, "band": "Low", "reasons": []})
    assert res["pillars"]["technical"]["status"] == "UNAVAILABLE"
    assert res["pillars"]["fundamental"]["status"] == "UNAVAILABLE"
    assert res["stance"] != "FAVORABLE_SETUP"
    checks = {c["id"]: c for c in res["checklist"]}
    assert checks["trend_200_sma"]["passed"] is False
    assert checks["supertrend"]["passed"] is False
    assert checks["balance_sheet"]["passed"] is False


# ---------------------------------------------------------------------------
# D. Exchange Parsers & Symbol Normalization Tests
# ---------------------------------------------------------------------------
def test_mixed_dates_preserve_iso_and_dayfirst():
    s = pd.Series(["2026-10-06", "06-Oct-2026", "06-10-2026"])
    parsed = parse_mixed_dates(s)
    expected = pd.Timestamp("2026-10-06")
    assert all(ts == expected for ts in parsed)


def test_bse_ltp_not_mapped_to_low_and_nse_series_filtered(tmp_path: Path):
    from src.market import history, real_history

    raw_bse = pd.DataFrame({
        "DATE": ["2026-10-06"],
        "OPEN": [100.0],
        "HIGH": [110.0],
        "CLOSE": [108.0],
        "LTP": [109.0],
        "VOLUME": [5000],
    })
    norm_bse = real_history._normalise_bse_history(raw_bse, "TESTCO")
    assert pd.isna(norm_bse.loc[0, "low"]), "LTP must NOT be misread as LOW"

    nse_dir = tmp_path / "nse"
    nse_dir.mkdir(parents=True)
    pd.DataFrame({
        "TradDt": ["2026-10-06", "2026-10-06"],
        "TckrSymb": ["TESTCO", "TESTCO"],
        "SctySrs": ["N1", "EQ"],
        "OpnPric": [999.0, 100.0],
        "HghPric": [999.0, 105.0],
        "LwPric": [999.0, 99.0],
        "ClsPric": [999.0, 103.0],
        "TtlTradgVol": [10, 50000],
    }).to_csv(nse_dir / "bhav.csv", index=False)

    nse_hist = history.load_history("TESTCO", "NSE", data_root=tmp_path)
    assert len(nse_hist) == 1
    assert float(nse_hist.loc[0, "close"]) == 103.0


def test_bse_name_matching_avoids_substring_collision():
    from src.market.normalizer import find_bse_row

    df = pd.DataFrame({
        "FinInstrmNm": ["INDUSIND BANK LTD", "SUPERTEX INDUSTRIES LTD"],
        "TckrSymb": ["INDUSINDBK", "SUPERTEX"],
    })
    with pytest.raises(ValueError):
        find_bse_row(df, ticker="IEX")


def test_normalize_symbol_strictly_idempotent():
    from src.surveillance.universe import normalize_symbol

    samples = [
        "BCG", "BRIGHTCOM", "ALOKTEXT", "ALOKINDS", "RUCHISOYA",
        "PATANJALI", "SADHNA", "SADHNABROAD", "SADHNANIQ",
        "M&M", "M_M", "VARANIUM", "CLOUD", "ADDSHOP", "ASRL",
        "AFCOM", "FAMILYPUMP", "INFY.NS", "TCS.BO", "BAHETI-SM.NS",
    ]
    for s in samples:
        once = normalize_symbol(s)
        twice = normalize_symbol(once)
        assert once == twice, f"Non-idempotent symbol mapping: {s} -> {once} -> {twice}"


# ---------------------------------------------------------------------------
# E. API & Provenance Response Integrity Tests
# ---------------------------------------------------------------------------
def test_portfolio_valuation_fails_honestly_on_unavailable_quotes(monkeypatch: pytest.MonkeyPatch):
    from src.ingest import market_data
    from src.portfolio.valuation import enrich_and_value_portfolio

    monkeypatch.setattr(market_data, "load_ohlcv", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    res = enrich_and_value_portfolio([{"ticker": "UNAVAIL", "quantity": 10, "average_buy_price": 100.0}], force_refresh=True)
    h = res["holdings"][0]
    assert h["current_price"] is None
    assert h["quote_status"] == "unavailable"
    assert h["is_synthetic"] is False
    assert res["summary"]["unpriced_count"] == 1
    assert res["summary"]["is_partial_valuation"] is True


def test_api_endpoints_expose_provenance_and_never_fabricate_jev_data(monkeypatch: pytest.MonkeyPatch):
    import backend.main as bmain
    from src.intelligence.jev import api as jev_api
    from src.ingest import market_data

    monkeypatch.setattr(market_data, "load_ohlcv", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    sample = jev_api._build_real_telemetry_sample("INFY", "Test claim")
    assert sample["latest_price"] is None
    assert sample["delivery_pct"] is None
    assert sample["volume"] is None
    assert sample["technicals"]["trend_vs_ema20"] == "unavailable"

    idx = bmain.market_indices()
    assert "provenance" in idx
    conn = bmain.connector_status()
    assert "provenance" in conn and conn["provenance"]["is_synthetic"] is False
