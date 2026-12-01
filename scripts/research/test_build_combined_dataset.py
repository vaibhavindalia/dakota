"""Unit and anti-leakage tests for scripts/research/build_combined_dataset.py."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.collect_historical_news as chn
import scripts.research.build_combined_dataset as bcd


def test_canonical_ticker_aliasing() -> None:
    assert bcd.canonical_ticker("varanium") == "CLOUD"
    assert bcd.canonical_ticker("VARANIUM") == "CLOUD"
    assert bcd.canonical_ticker("m_m") == "M&M"
    assert bcd.canonical_ticker("CDSL") == "CDSL"


def test_parse_utc_date_and_ist_close() -> None:
    dt_close = bcd.parse_utc("2026-09-30", date_only_ist_close=True)
    assert dt_close is not None
    assert dt_close.isoformat() == "2026-09-30T10:00:00+00:00"

    dt_z = bcd.parse_utc("2026-10-08T12:00:00Z")
    assert dt_z is not None
    assert dt_z.isoformat() == "2026-10-08T12:00:00+00:00"


def test_strict_relevance_filters_noise_and_weak_words() -> None:
    bpcl = chn.Company("BPCL", "Bharat Petroleum Corporation Limited", "NSE", "BPCL")
    ok, _ = bcd._strict_is_relevant("India hikes petrol prices - ETV Bharat", "", "google_news", bpcl)
    assert not ok, "Publisher suffix '- ETV Bharat' must not match BPCL"
    ok2, _ = bcd._strict_is_relevant("Bharat Petroleum reports strong Q2 profit", "", "google_news", bpcl)
    assert ok2

    tcs = chn.Company("TCS", "Tata Consultancy Services Limited", "NSE", "TCS")
    ok_yf, _ = bcd._strict_is_relevant(
        "Thoroughbred Championship Series Expands", "TCS series expands", "yahoo_finance", tcs
    )
    assert not ok_yf

    ongc = chn.Company("ONGC", "Oil and Natural Gas Corporation Limited", "NSE", "ONGC")
    ok_ongc, _ = bcd._strict_is_relevant(
        "SAM Advises ONGC on Reliance Infrastructure Deal - SCC Online", "", "google_news", ongc
    )
    assert ok_ongc

    rel = chn.Company("RELIANCE", "Reliance Industries Limited", "NSE", "RELIANCE")
    ok_rel, _ = bcd._strict_is_relevant(
        "SAM Advises ONGC on Reliance Infrastructure Deal - SCC Online", "", "google_news", rel
    )
    assert not ok_rel


def test_leakage_prevention_news_and_stock() -> None:
    rec_pre = {
        "record_source": "surveillance_window_2026",
        "record_id": "WIN-CDSL-20260930",
        "group_id": "CTRL-CDSL",
        "canonical_ticker": "CDSL",
        "raw_ticker": "CDSL",
        "company_name": "CDSL",
        "exchange": "NSE",
        "segment": "main",
        "event_start_utc": "2026-07-02T10:00:00+00:00",
        "cutoff_at_utc": "2026-09-30T10:00:00+00:00",
        "manipulation_label": "NO_KNOWN_CONFIRMED_CASE",
        "behavior_category": "none_detected",
        "evidence_strength": "UNKNOWN",
        "label_available_at_utc": "2026-09-30T10:00:00+00:00",
        "label_source_url": "",
        "label_authority": "",
        "human_reviewed_label": "NO_KNOWN_CONFIRMED_CASE",
        "review_status": "UNFLAGGED_CONTROL",
        "is_primary_confirmed": False,
    }
    rec_post = dict(rec_pre, record_id="ANN-LIVE-017", cutoff_at_utc="2026-10-10T09:58:00+00:00")

    cleaned_news = [
        {
            "canonical_ticker": "CDSL",
            "published_at_utc": "2026-09-25T08:00:00+00:00",
            "published_date": "2026-09-25",
            "headline": "CDSL pre-cutoff news",
            "url": "https://example.com/pre",
            "publisher": "ET",
            "provider": "google_news",
            "is_regulatory_news": "False",
            "url_hash": "pre_hash_1",
        },
        {
            "canonical_ticker": "CDSL",
            "published_at_utc": "2026-09-30T10:00:01+00:00",
            "published_date": "2026-09-30",
            "headline": "CDSL post-cutoff news",
            "url": "https://example.com/post",
            "publisher": "ET",
            "provider": "google_news",
            "is_regulatory_news": "True",
            "url_hash": "post_hash_leak",
        },
    ]
    mh = {
        "CDSL": [
            (
                datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc),
                {
                    "isin": "INE736A01011",
                    "trade_date": "2026-10-06",
                    "open": "1255.0",
                    "high": "1267.9",
                    "low": "1251.5",
                    "close": "1263.4",
                    "previous_close": "1250.0",
                    "volume": "896613",
                    "delivery_pct": "48.85",
                    "price_band": "No Band",
                    "source_bhavcopy": "BhavCopy.csv",
                },
            )
        ]
    }
    merged, links, audit = bcd.attach_leakage_safe_features([rec_pre, rec_post], cleaned_news, mh)
    li = audit["leakage_invariants"]
    assert li["post_cutoff_news_leaked"] == 0
    assert li["post_cutoff_stock_leaked"] == 0

    out_pre, out_post = merged[0], merged[1]
    assert out_pre["news_count_30d"] == 1
    assert out_pre["post_cutoff_news_excluded"] == 1
    assert out_pre["stock_match_status"] == "only_post_cutoff_stock_available"
    assert out_pre["stock_close"] == ""
    assert out_pre["post_cutoff_stock_excluded"] == 1

    assert out_post["stock_match_status"] == "matched"
    assert out_post["stock_close"] == "1263.4"
    assert out_post["isin"] == "INE736A01011"
    assert len(links) == 3  # 1 pre-cutoff link for rec_pre + 2 for rec_post


def main() -> int:
    tests = [
        test_canonical_ticker_aliasing,
        test_parse_utc_date_and_ist_close,
        test_strict_relevance_filters_noise_and_weak_words,
        test_leakage_prevention_news_and_stock,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} combined-dataset tests passed!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
