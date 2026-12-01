"""Unit, blinding, parity, and anti-leakage tests for scripts/research/create_dataset_splits.py."""
from __future__ import annotations

import csv
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.research.create_dataset_splits as cds


def test_dedup_links_across_all_three_buckets() -> None:
    """Duplicate articles must never survive across train/val, train/test, or val/test."""
    raw = {
        "train": [
            {"url_hash": "shared_tv", "headline": "HDFC Bank, ICICI Bank rally"},
            {"url_hash": "uniq_t", "headline": "Exhicon wins tender"},
        ],
        "val": [
            {"url_hash": "shared_tv", "headline": "HDFC Bank, ICICI Bank rally"},
            {"url_hash": "shared_vt_1", "headline": "TCS and Infosys Q2 results"},
            {"url_hash": "shared_vt_2", "headline": "SBI and PNB credit growth"},
        ],
        "test": [
            {"url_hash": "shared_vt_1", "headline": "TCS and Infosys Q2 results"},
            {"url_hash": "shared_vt_2", "headline": "SBI and PNB credit growth"},
            {"url_hash": "uniq_te", "headline": "Afcom signs LOI"},
        ],
    }
    cleaned, stats = cds._dedup_links_across_buckets(raw, ["train", "val", "test"])

    u_t = {r["url_hash"] for r in cleaned["train"]}
    u_v = {r["url_hash"] for r in cleaned["val"]}
    u_te = {r["url_hash"] for r in cleaned["test"]}
    assert not (u_t & u_v) and not (u_t & u_te) and not (u_v & u_te)
    assert "shared_vt_1" in u_v and "shared_vt_2" in u_te
    assert stats["cross_bucket_duplicate_links_dropped"] == 3


def test_company_identity_and_exchange_masking() -> None:
    """Company names, tickers, BSE codes, exchanges, aliases, and publisher suffixes are masked."""
    masker = cds.HeadlineMasker()
    cases = [
        ("DroneAcharya Aerial Innovations (BSE:543713) Stock Crash - Simply Wall St", "dronacharya", "543713", "BSE"),
        ("Central Depository Services (India) Limited (NSE:CDSL) Q2 Results - scanx.trade", "cdsl", "central depository", "NSE"),
        ("BAHETI: Baheti Recycling Board Approves NSE Mainboard Migration - Sahi", "baheti", "baheti recycling", "NSE"),
        ("SEBI Slaps Rs 33 Crore Fine on Varanium Cloud - The420", "varanium", "cloud", "The420"),
    ]
    for hl, tok1, tok2, tok3 in cases:
        masked = masker.mask(hl)
        assert tok1.lower() not in masked.lower(), f"{tok1} leaked in: {masked}"
        assert tok2.lower() not in masked.lower(), f"{tok2} leaked in: {masked}"
        assert tok3 not in masked, f"{tok3} leaked in: {masked}"
    assert "SEBI" in masker.mask("SEBI Slaps Rs 33 Crore Fine on Varanium Cloud - The420")


def test_audit_catches_injected_leaks_loudly() -> None:
    """Audit must report failures (never silently fix) for future news, label, and identity leaks."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp) / "splits"
        cds.generate_splits(out_dir=tmp_dir)

        # 1. Inject Val <-> Test duplicate URL leak
        v_path = tmp_dir / "val_news_links.csv"
        te_path = tmp_dir / "test_news_links.csv"
        with open(v_path, newline="", encoding="utf-8") as f:
            v_rows = list(csv.DictReader(f))
        with open(te_path, newline="", encoding="utf-8") as f:
            te_r = csv.DictReader(f)
            te_fields = list(te_r.fieldnames or [])
            te_rows = list(te_r)
        te_rows.append(dict(v_rows[0]))
        cds._write_csv_atomic(te_rows, te_fields, te_path)

        # 2. Inject label_binary column into p2_train_features.csv (label leak test)
        ft_path = tmp_dir / "model_inputs" / "p2_train_features.csv"
        with open(ft_path, newline="", encoding="utf-8") as f:
            fr = csv.DictReader(f)
            f_fields = list(fr.fieldnames or [])
            f_rows = list(fr)
        f_fields.append("label_binary")
        for row in f_rows:
            row["label_binary"] = "0"
        cds._write_csv_atomic(f_rows, f_fields, ft_path)

        # 3. Inject unmasked company identity into p2_val_features.csv
        fv_path = tmp_dir / "model_inputs" / "p2_val_features.csv"
        with open(fv_path, newline="", encoding="utf-8") as f:
            vr = csv.DictReader(f)
            v_fields = list(vr.fieldnames or [])
            v_frows = list(vr)
        v_frows[0]["masked_headlines_concat"] = "Basilic Fly Studio NSE:BASILIC surge"
        cds._write_csv_atomic(v_frows, v_fields, fv_path)

        audit = cds.audit_dataset_splits(splits_dir=tmp_dir)
        assert not audit["all_assertions_passed"]
        assert not audit["checks"]["pairwise_url_hash_disjoint_val_test"]["passed"]
        assert not audit["checks"]["model_inputs_strict_exclusion_and_schema"]["passed"]
        assert not audit["checks"]["model_inputs_zero_universe_identity_in_masked_text"]["passed"]


def test_end_to_end_blinding_parity_and_sensitivity() -> None:
    """Verify full generation: zero leakage, stock exclusion, recomputed features, parity, and sensitivity."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp) / "splits"
        res = cds.generate_splits(out_dir=tmp_dir)
        plan = res["split_plan"]
        audit = res["audit"]

        assert audit["all_assertions_passed"], f"Failed: {[k for k, v in audit['checks'].items() if not v['passed']]}"
        assert plan["model_input_contract"]["stock_snapshot_2026_10_06_excluded"] is True
        assert plan["protocol_2_secondary"]["name"] == "earlier_period_train_with_disjoint_future_eval"
        assert plan["task_definition"] == "suspicious_event_detection"

        # Verify model_inputs contain ONLY blinded feature columns (no labels, IDs, stock_*, post_cutoff_*, timestamps)
        for prefix in ("p2_train", "p2_val", "p2_test", "p1_loeo", "p2_train_sensitivity", "p2_val_sensitivity", "p2_test_sensitivity", "p1_loeo_sensitivity"):
            with open(tmp_dir / "model_inputs" / f"{prefix}_features.csv", newline="", encoding="utf-8") as f:
                cols = list(csv.DictReader(f).fieldnames or [])
                assert cols == list(cds.BLINDED_MODEL_FEATURE_COLUMNS), f"Unexpected cols in {prefix}: {cols}"
                assert "record_id" not in cols and "label_binary" not in cols
                assert not any(c.startswith("stock_") or c.startswith("post_cutoff_") for c in cols)

        # Verify exact sensitivity counts & preserved split labels
        mc = plan["low_media_coverage_sensitivity_analysis"]["materialized_counts"]
        assert mc["protocol_1_loeo"]["rows"] == 49
        assert mc["protocol_1_loeo"]["suspicious_unconfirmed_rows"] == 13
        assert mc["protocol_1_loeo"]["no_known_confirmed_case_rows"] == 36
        assert mc["protocol_2_train"]["rows"] == 15
        assert mc["protocol_2_val"]["rows"] == 5
        assert mc["protocol_2_test"]["rows"] == 5


def main() -> int:
    tests = [
        test_dedup_links_across_all_three_buckets,
        test_company_identity_and_exchange_masking,
        test_audit_catches_injected_leaks_loudly,
        test_end_to_end_blinding_parity_and_sensitivity,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} blinded-split & leakage tests passed!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
