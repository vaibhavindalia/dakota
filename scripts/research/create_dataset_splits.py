"""Create and audit train/val/test, 5-fold LOEO splits, low-media sensitivity files,
and shared blinded model-input tables for suspicious-event detection.

Safeguards & Methodology:
  1. Task definition: Supervised task is **suspicious-event detection**
     (`SUSPICIOUS_UNCONFIRMED` vs `NO_KNOWN_CONFIRMED_CASE`). Historical
     `CONFIRMED_MANIPULATION` cases (2015-2025, pre-news) are kept separate.
  2. Protocol 1 (Primary): 5-fold entity- and article-disjoint Leave-One-Event-Out
     (LOEO) CV across all 141 clean 2026 labeled records (68 entity clusters).
  3. Protocol 2 (Secondary): `earlier_period_train_with_disjoint_future_eval`
     - An earlier-period training set (2026-04-15 -> 2026-08-31) paired with two
       entity- and article-disjoint future evaluation subsets (`val`: 2026-09-30
       -> 2026-10-15; `test`: 2026-09-30 -> 2026-10-18).
     - `val` and `test` are entity- and article-disjoint from each other, NOT
       strictly chronological relative to each other (both include 2026-09-30
       control records).
  4. SME vs. Mainboard Confounding:
     - All 5 positive 2026 events are SME stocks; all 63 clean controls are
       mainboard stocks. Materializes `sensitivity_low_media/` (17 controls with
       <= 25 total articles + 5 positives), explicitly retaining the SME vs.
       mainboard confounding limitation.
  5. Complete Model-Input Blinding & Anti-Leakage Contract:
     - Split CSVs preserve all original metadata/label-provenance columns for
       traceability ONLY.
     - `model_inputs/*_features.csv` excludes ALL identity, provenance, label,
       timestamp, `post_cutoff_*`, status, empty annotation, stale raw-count,
       and `2026-10-06` stock snapshot fields, recomputes normalized features
       strictly from final deduped pre-cutoff `*_news_links.csv` files, and
       masks company names, tickers, exchanges, and aliases in headlines.
     - `record_id` and `label_binary` live strictly in separate `*_eval_manifest.csv`
       files aligned 1:1 with `*_features.csv`.

Usage:
    python scripts/research/create_dataset_splits.py
    python scripts/research/create_dataset_splits.py --audit-only
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.collect_historical_news as chn

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
UNIVERSE_72_CSV = ROOT / "config" / "universe.csv"
COMBINED_DIR = ROOT / "data" / "research" / "combined"
COMBINED_EVENTS_CSV = COMBINED_DIR / "combined_manipulation_news_events.csv"
COMBINED_LINKS_CSV = COMBINED_DIR / "combined_news_stock_links.csv"
DEFAULT_SPLITS_DIR = COMBINED_DIR / "splits"

RANDOM_SEED = 42
PRIOR_OFFENDER_TICKERS: frozenset[str] = frozenset({"CLOUD", "ASRL", "TRAFIKSOL"})
LOW_MEDIA_THRESHOLD_ARTICLES = 25
MAX_HEADLINES_PER_RECORD = 25

# Positive 2026 event clusters ordered chronologically by event completion date
TRAIN_POS_TICKERS: tuple[str, ...] = ("EXHICON", "BAHETI", "DRONACHRYA")
VAL_POS_TICKERS: tuple[str, ...] = ("BASILIC",)
TEST_POS_TICKERS: tuple[str, ...] = ("AFCOM",)
ALL_POS_TICKERS: tuple[str, ...] = TRAIN_POS_TICKERS + VAL_POS_TICKERS + TEST_POS_TICKERS

# Generic sector words excluded from masking to preserve real domain vocabulary
_GENERIC_STOPWORDS: frozenset[str] = chn._NAME_STOPWORDS | frozenset({
    "coal", "steel", "cement", "chemicals", "natural", "baroda",
    "motors", "catering", "tourism", "railway", "mobile", "route", "shop",
    "retail", "platforms", "events", "media", "aerial", "recycling", "studio",
    "depository", "central", "commerce", "avenue", "supermarts", "pharmaceutical",
    "consultancy", "national", "punjab", "auto", "hero", "grid", "bharat",
    "petroleum", "communications", "laboratories", "axis", "ports", "green",
})

# ALL columns excluded from Dakota and conventional ML model inputs
EXCLUDED_METADATA_AND_PROVENANCE_COLUMNS: tuple[str, ...] = (
    # Identity, metadata, & provenance
    "record_source", "record_id", "group_id",
    "canonical_ticker", "raw_ticker", "company_name", "exchange", "segment", "isin",
    "event_start_utc", "cutoff_at_utc",
    # Labels & label provenance
    "manipulation_label", "behavior_category", "evidence_strength",
    "label_available_at_utc", "label_source_url", "label_authority",
    "human_reviewed_label", "review_status",
    # Empty annotation-only fields (0 non-empty rows in supervised 2026 cohort)
    "channel", "message_type", "corroboration_status", "has_market_telemetry",
    "latest_price", "volume", "delivery_pct",
    # 2026-10-06 stock snapshot oracle (excluded completely from this experiment)
    "stock_match_status", "stock_trade_date", "stock_open", "stock_high",
    "stock_low", "stock_close", "stock_previous_close", "stock_volume",
    "stock_delivery_pct", "stock_price_band", "stock_source_file",
    # Future leakage counts & status/timestamp proxies
    "post_cutoff_stock_excluded", "post_cutoff_news_excluded",
    "news_match_status", "news_in_coverage_window",
    "earliest_feature_news_utc", "latest_feature_news_utc",
    # Unmasked raw headline/URL/hash payloads & stale pre-dedup raw counts
    "latest_news_headline", "latest_news_url", "latest_news_publisher",
    "linked_news_hashes_json", "linked_news_articles_json",
    "news_count_7d", "news_count_30d", "news_count_90d",
    "news_count_total_pre_cutoff", "news_distinct_days_30d", "regulatory_news_count_90d",
)

# Exact blinded schema shared identically by Dakota & conventional ML models
BLINDED_MODEL_FEATURE_COLUMNS: tuple[str, ...] = (
    "has_any_pre_cutoff_news",
    "news_share_7d_of_90d",
    "news_share_30d_of_90d",
    "news_burst_ratio_30d_vs_90d",
    "regulatory_news_share_90d",
    "distinct_publisher_to_article_ratio_90d",
    "days_since_latest_news_capped_90",
    "masked_headlines_concat",
)

EVAL_MANIFEST_COLUMNS: tuple[str, ...] = (
    "sample_idx",
    "record_id",
    "group_id",
    "label_binary",
    "manipulation_label",
    "loeo_fold",
    "is_low_media_sensitivity",
    "features_row_sha256",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _row_sha256(row: dict[str, Any], columns: tuple[str, ...]) -> str:
    payload = "|".join(str(row[c]) for c in columns)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _write_csv_atomic(rows: list[dict[str, Any]], fieldnames: list[str], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".csv.tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    os.replace(tmp_path, out_path)


def _write_json_atomic(payload: Any, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, out_path)


def _distribution_stats(values: list[int]) -> dict[str, float | int]:
    if not values:
        return {"count": 0, "min": 0, "p25": 0.0, "median": 0.0, "p75": 0.0, "max": 0, "mean": 0.0}
    s = sorted(values)
    n = len(s)
    return {
        "count": n,
        "min": s[0],
        "p25": round(s[max(0, int(0.25 * (n - 1)))], 2),
        "median": round(float(statistics.median(s)), 2),
        "p75": round(s[min(n - 1, int(0.75 * (n - 1)))], 2),
        "max": s[-1],
        "mean": round(float(statistics.mean(s)), 2),
    }


# ---------------------------------------------------------------------------
# Deterministic Headline Masking (identical for Dakota & conventional ML)
# ---------------------------------------------------------------------------
class HeadlineMasker:
    """Masks company names, tickers, BSE codes, exchanges, and aliases to placeholders."""

    _PUBLISHER_SUFFIX_RE = re.compile(r"\s*[-\u2013\u2014|]\s*(?:https?://\S+|[\w./:][\w\s./:]{0,45})$")

    def __init__(self, universe_csv: Path = UNIVERSE_72_CSV) -> None:
        companies = chn.load_companies(universe_csv)
        ci_terms: set[str] = set()
        cs_terms: set[str] = set()

        orig_stop = chn._NAME_STOPWORDS
        try:
            chn._NAME_STOPWORDS = _GENERIC_STOPWORDS
            for c in companies:
                ci_terms.add(c.name.strip())
                short = re.sub(r"\s+(?:private\s+)?(?:limited|ltd\.?)$", "", c.name.strip(), flags=re.I).strip()
                if len(short) >= 4:
                    ci_terms.add(short)
                parts = short.split()
                if len(parts) >= 2:
                    prefix2 = " ".join(parts[:2])
                    if len(prefix2) >= 6 and prefix2.lower() not in _GENERIC_STOPWORDS:
                        ci_terms.add(prefix2)
                if c.ticker.upper() in chn.AMBIGUOUS_TICKERS:
                    cs_terms.add(c.ticker.upper())
                else:
                    ci_terms.add(c.ticker)
                if c.market_id.isdigit() and len(c.market_id) >= 5:
                    ci_terms.add(c.market_id)
                for al in chn.COMPANY_ALIASES.get(c.ticker.upper(), ()):
                    ci_terms.add(al)
                words, phrases = chn._relevance_tokens(c)
                for w in words:
                    if len(w) >= 4:
                        ci_terms.add(w)
                for p in phrases:
                    ci_terms.add(p)
        finally:
            chn._NAME_STOPWORDS = orig_stop

        ci_terms.update({"droneacharya", "eternal", "hdfc", "icici", "kotak", "hcl", "tata", "adani", "bajaj", "mahindra"})
        self.ci_terms = sorted(ci_terms, key=lambda x: (-len(x), x.lower()))
        self.cs_terms = sorted(cs_terms, key=lambda x: (-len(x), x))
        self._ci_re = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in self.ci_terms) + r")\b", re.IGNORECASE)
        self._cs_re = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in self.cs_terms) + r")\b")
        self._ex_re = re.compile(r"\b(?:NSE|BSE|BOM)\b")

    def mask(self, headline: str) -> str:
        """Mask publisher suffix, exchanges, and company/ticker/alias mentions."""
        s = self._PUBLISHER_SUFFIX_RE.sub("", headline or "").strip()
        s = re.sub(r"\.(?:NS|BO)\b", "", s)
        s = self._ex_re.sub("<EXCHANGE>", s)
        s = self._ci_re.sub("<COMPANY>", s)
        s = self._cs_re.sub("<COMPANY>", s)
        s = re.sub(r"(?:<COMPANY>\s*)+", "<COMPANY> ", s)
        s = re.sub(r"<EXCHANGE>\s*:\s*<COMPANY>", "<EXCHANGE>:<COMPANY>", s)
        s = re.sub(r"\s+([,:;'’)])", r"\1", s)
        s = re.sub(r"\(\s+", "(", s)
        return " ".join(s.split())


def build_blinded_tables(
    rows: list[dict[str, str]],
    deduped_links: list[dict[str, str]],
    masker: HeadlineMasker,
    loeo_fold_by_id: dict[str, str],
    sensitivity_tickers: set[str],
    out_dir: Path,
    prefix: str,
) -> dict[str, Any]:
    """Recompute blinded normalized + masked-text features from deduped links only."""
    links_by_rid: dict[str, list[dict[str, str]]] = defaultdict(list)
    for l in deduped_links:
        links_by_rid[l["record_id"]].append(l)

    feature_rows: list[dict[str, Any]] = []
    manifest_rows: list[dict[str, Any]] = []

    for idx, r in enumerate(rows):
        rid = r["record_id"]
        rec_links = sorted(
            links_by_rid.get(rid, []),
            key=lambda x: x["published_at_utc"],
            reverse=True,
        )

        # All links in deduped_links already satisfy published_at_utc <= cutoff_at_utc
        n_total = len(rec_links)
        l_7d = [l for l in rec_links if float(l["days_before_cutoff"]) <= 7.0]
        l_30d = [l for l in rec_links if float(l["days_before_cutoff"]) <= 30.0]
        l_90d = [l for l in rec_links if float(l["days_before_cutoff"]) <= 90.0]

        n_7d = len(l_7d)
        n_30d = len(l_30d)
        n_90d = len(l_90d)
        reg_90d = sum(1 for l in l_90d if l["is_regulatory_news"] == "True")
        pubs_90d = {l["publisher"].strip().lower() for l in l_90d if (l.get("publisher") or "").strip()}
        min_days = min((float(l["days_before_cutoff"]) for l in rec_links), default=90.0)

        masked_list = [masker.mask(l["headline"]) for l in rec_links[:MAX_HEADLINES_PER_RECORD]]
        masked_concat = " || ".join(m for m in masked_list if m)

        feat = {
            "has_any_pre_cutoff_news": 1 if n_total > 0 else 0,
            "news_share_7d_of_90d": round(n_7d / n_90d, 6) if n_90d > 0 else 0.0,
            "news_share_30d_of_90d": round(n_30d / n_90d, 6) if n_90d > 0 else 0.0,
            "news_burst_ratio_30d_vs_90d": round(n_30d / max(n_90d / 3.0, 1.0), 6),
            "regulatory_news_share_90d": round(reg_90d / n_90d, 6) if n_90d > 0 else 0.0,
            "distinct_publisher_to_article_ratio_90d": round(len(pubs_90d) / n_90d, 6) if n_90d > 0 else 0.0,
            "days_since_latest_news_capped_90": round(min(max(min_days, 0.0), 90.0), 4) if n_total > 0 else 90.0,
            "masked_headlines_concat": masked_concat,
        }
        feature_rows.append(feat)

        label_bin = 1 if r["manipulation_label"] == "SUSPICIOUS_UNCONFIRMED" else 0
        manifest_rows.append({
            "sample_idx": idx,
            "record_id": rid,
            "group_id": r["group_id"],
            "label_binary": label_bin,
            "manipulation_label": r["manipulation_label"],
            "loeo_fold": loeo_fold_by_id.get(rid, ""),
            "is_low_media_sensitivity": str(r["canonical_ticker"] in sensitivity_tickers),
            "features_row_sha256": _row_sha256(feat, BLINDED_MODEL_FEATURE_COLUMNS),
        })

    feat_path = out_dir / f"{prefix}_features.csv"
    man_path = out_dir / f"{prefix}_eval_manifest.csv"
    _write_csv_atomic(feature_rows, list(BLINDED_MODEL_FEATURE_COLUMNS), feat_path)
    _write_csv_atomic(manifest_rows, list(EVAL_MANIFEST_COLUMNS), man_path)
    return {
        "features_csv": str(feat_path),
        "eval_manifest_csv": str(man_path),
        "rows": len(feature_rows),
        "positives": sum(1 for m in manifest_rows if m["label_binary"] == 1),
        "negatives": sum(1 for m in manifest_rows if m["label_binary"] == 0),
    }


def _dedup_links_across_buckets(
    links_by_bucket: dict[str, list[dict[str, str]]],
    bucket_priority: list[str],
) -> tuple[dict[str, list[dict[str, str]]], dict[str, int]]:
    """Assign each shared url_hash and normalized headline to at most ONE bucket."""
    url_buckets: dict[str, set[str]] = defaultdict(set)
    hl_buckets: dict[str, set[str]] = defaultdict(set)

    for b, b_rows in links_by_bucket.items():
        for r in b_rows:
            uh = r["url_hash"]
            nh = chn._normalize_headline(r["headline"])
            url_buckets[uh].add(b)
            if nh:
                hl_buckets[nh].add(b)

    url_owner: dict[str, str] = {}
    non_top_toggle = 0
    for uh, bset in sorted(url_buckets.items()):
        if len(bset) == 1:
            url_owner[uh] = next(iter(bset))
        elif bucket_priority[0] in bset:
            url_owner[uh] = bucket_priority[0]
        else:
            candidates = [b for b in bucket_priority[1:] if b in bset]
            url_owner[uh] = candidates[non_top_toggle % len(candidates)]
            non_top_toggle += 1

    hl_after_url_buckets: dict[str, set[str]] = defaultdict(set)
    for b in bucket_priority:
        for r in links_by_bucket.get(b, []):
            if url_owner.get(r["url_hash"]) != b:
                continue
            nh = chn._normalize_headline(r["headline"])
            if nh:
                hl_after_url_buckets[nh].add(b)

    hl_owner: dict[str, str] = {}
    non_top_hl_toggle = 0
    for nh, bset in sorted(hl_after_url_buckets.items()):
        if len(bset) == 1:
            hl_owner[nh] = next(iter(bset))
        elif bucket_priority[0] in bset:
            hl_owner[nh] = bucket_priority[0]
        else:
            candidates = [b for b in bucket_priority[1:] if b in bset]
            hl_owner[nh] = candidates[non_top_hl_toggle % len(candidates)]
            non_top_hl_toggle += 1

    cleaned: dict[str, list[dict[str, str]]] = {b: [] for b in bucket_priority}
    dropped = 0
    for b in bucket_priority:
        for r in links_by_bucket.get(b, []):
            uh = r["url_hash"]
            nh = chn._normalize_headline(r["headline"])
            if url_owner.get(uh) != b:
                dropped += 1
                continue
            if nh and hl_owner.get(nh) != b:
                dropped += 1
                continue
            cleaned[b].append(r)

    return cleaned, {
        "shared_url_hashes_across_buckets": sum(1 for s in url_buckets.values() if len(s) > 1),
        "shared_norm_headlines_across_buckets": sum(1 for s in hl_buckets.values() if len(s) > 1),
        "cross_bucket_duplicate_links_dropped": dropped,
    }


def generate_splits(
    events_csv: Path = COMBINED_EVENTS_CSV,
    links_csv: Path = COMBINED_LINKS_CSV,
    out_dir: Path = DEFAULT_SPLITS_DIR,
    seed: int = RANDOM_SEED,
) -> dict[str, Any]:
    """Partition combined dataset, materialize sensitivity CSVs, and build blinded model inputs."""
    with open(events_csv, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        event_fields = list(reader.fieldnames or [])
        all_rows = list(reader)

    with open(links_csv, newline="", encoding="utf-8") as f:
        l_reader = csv.DictReader(f)
        link_fields = list(l_reader.fieldnames or [])
        all_links = list(l_reader)

    # 1. Partition cohorts preserving original rows verbatim
    historical_pre_news: list[dict[str, str]] = []
    unlabeled_live_eval: list[dict[str, str]] = []
    excluded_prior_offenders: list[dict[str, str]] = []
    supervised_2026: list[dict[str, str]] = []

    for r in all_rows:
        src = r["record_source"]
        ct = r["canonical_ticker"]
        if src == "annotation_inventory":
            unlabeled_live_eval.append(r)
        elif r["cutoff_at_utc"] < "2025-11-30":
            historical_pre_news.append(r)
        elif ct in PRIOR_OFFENDER_TICKERS:
            excluded_prior_offenders.append(r)
        else:
            supervised_2026.append(r)

    # 2. Identify 63 clean controls & assign 43 : 10 : 10 deterministically
    clean_ctrl_tickers = sorted({
        r["canonical_ticker"] for r in supervised_2026
        if r["canonical_ticker"] not in ALL_POS_TICKERS
    })
    rng = random.Random(seed)
    shuffled_ctrl = list(clean_ctrl_tickers)
    rng.shuffle(shuffled_ctrl)
    train_ctrl = set(shuffled_ctrl[:43])
    val_ctrl = set(shuffled_ctrl[43:53])
    test_ctrl = set(shuffled_ctrl[53:])

    # 3. Assign Protocol 2 (`earlier_period_train_with_disjoint_future_eval`)
    train_rows: list[dict[str, str]] = []
    val_rows: list[dict[str, str]] = []
    test_rows: list[dict[str, str]] = []
    excluded_temporal_overlap: list[dict[str, str]] = []

    for r in supervised_2026:
        ct = r["canonical_ticker"]
        d = r["cutoff_at_utc"][:10]
        if ct in TRAIN_POS_TICKERS:
            (train_rows if d <= "2026-08-31" else excluded_temporal_overlap).append(r)
        elif ct in VAL_POS_TICKERS or ct in val_ctrl:
            (val_rows if (d >= "2026-09-30" if ct in VAL_POS_TICKERS else d == "2026-09-30") else excluded_temporal_overlap).append(r)
        elif ct in TEST_POS_TICKERS or ct in test_ctrl:
            (test_rows if (d >= "2026-09-30" if ct in TEST_POS_TICKERS else d == "2026-09-30") else excluded_temporal_overlap).append(r)
        elif ct in train_ctrl:
            (train_rows if d == "2026-04-15" else excluded_temporal_overlap).append(r)
        else:
            raise ValueError(f"Unassigned supervised ticker: {ct}")

    # 4. Deduplicate news links across ALL THREE Protocol 2 splits
    train_ids = {r["record_id"] for r in train_rows}
    val_ids = {r["record_id"] for r in val_rows}
    test_ids = {r["record_id"] for r in test_rows}

    p2_raw_links = {
        "train": [l for l in all_links if l["record_id"] in train_ids],
        "val": [l for l in all_links if l["record_id"] in val_ids],
        "test": [l for l in all_links if l["record_id"] in test_ids],
    }
    p2_clean_links, p2_link_dedup_stats = _dedup_links_across_buckets(
        p2_raw_links, ["train", "val", "test"]
    )

    # 5. Build Protocol 1 (Primary): 5-Fold Entity- & Article-Disjoint LOEO CV on all 141 rows
    loeo_folds_meta: dict[str, dict[str, Any]] = {}
    fold_ids_map: dict[str, set[str]] = {}
    loeo_fold_by_id: dict[str, str] = {}
    ctrl_per_fold = [
        shuffled_ctrl[0:13],
        shuffled_ctrl[13:26],
        shuffled_ctrl[26:39],
        shuffled_ctrl[39:51],
        shuffled_ctrl[51:63],
    ]
    loeo_ordered_pos = ("EXHICON", "BAHETI", "DRONACHRYA", "BASILIC", "AFCOM")
    for idx, pos_t in enumerate(loeo_ordered_pos):
        fold_name = f"fold_{idx}"
        fold_tickers = {pos_t} | set(ctrl_per_fold[idx])
        fold_recs = [r for r in supervised_2026 if r["canonical_ticker"] in fold_tickers]
        fold_ids_map[fold_name] = {r["record_id"] for r in fold_recs}
        for r in fold_recs:
            loeo_fold_by_id[r["record_id"]] = fold_name
        loeo_folds_meta[fold_name] = {
            "held_out_positive_ticker": pos_t,
            "held_out_control_tickers": sorted(ctrl_per_fold[idx]),
            "record_ids": [r["record_id"] for r in fold_recs],
            "total_rows": len(fold_recs),
            "positive_rows": sum(1 for r in fold_recs if r["manipulation_label"] == "SUSPICIOUS_UNCONFIRMED"),
            "negative_rows": sum(1 for r in fold_recs if r["manipulation_label"] == "NO_KNOWN_CONFIRMED_CASE"),
        }

    loeo_fold_names = [f"fold_{i}" for i in range(5)]
    loeo_raw_links = {
        fn: [l for l in all_links if l["record_id"] in fold_ids_map[fn]]
        for fn in loeo_fold_names
    }
    loeo_clean_links, loeo_link_dedup_stats = _dedup_links_across_buckets(loeo_raw_links, loeo_fold_names)
    loeo_all_links = [r for fn in loeo_fold_names for r in loeo_clean_links[fn]]

    # 6. Identify 17-control Low-Media-Coverage Sensitivity Subsample (<= 25 total pre-cutoff news)
    low_media_ctrl_tickers = sorted([
        t for t in clean_ctrl_tickers
        if max(
            int(r["news_count_total_pre_cutoff"])
            for r in supervised_2026 if r["canonical_ticker"] == t
        ) <= LOW_MEDIA_THRESHOLD_ARTICLES
    ])
    low_media_sensitivity_tickers = set(ALL_POS_TICKERS) | set(low_media_ctrl_tickers)

    # 7. Write traceability split CSVs
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv_atomic(train_rows, event_fields, out_dir / "train.csv")
    _write_csv_atomic(val_rows, event_fields, out_dir / "val.csv")
    _write_csv_atomic(test_rows, event_fields, out_dir / "test.csv")
    _write_csv_atomic(p2_clean_links["train"], link_fields, out_dir / "train_news_links.csv")
    _write_csv_atomic(p2_clean_links["val"], link_fields, out_dir / "val_news_links.csv")
    _write_csv_atomic(p2_clean_links["test"], link_fields, out_dir / "test_news_links.csv")

    _write_csv_atomic(supervised_2026, event_fields, out_dir / "loeo_cv_all_141.csv")
    _write_csv_atomic(loeo_all_links, link_fields, out_dir / "loeo_cv_news_links.csv")

    _write_csv_atomic(excluded_temporal_overlap, event_fields, out_dir / "excluded_temporal_overlap.csv")
    _write_csv_atomic(excluded_prior_offenders, event_fields, out_dir / "excluded_prior_offenders.csv")
    _write_csv_atomic(historical_pre_news, event_fields, out_dir / "historical_pre_news.csv")
    _write_csv_atomic(unlabeled_live_eval, event_fields, out_dir / "unlabeled_live_eval.csv")

    # 8. Materialize Low-Media Sensitivity CSVs (preserving exact split assignments & deduped links)
    sens_dir = out_dir / "sensitivity_low_media"
    sens_p2_train = [r for r in train_rows if r["canonical_ticker"] in low_media_sensitivity_tickers]
    sens_p2_val = [r for r in val_rows if r["canonical_ticker"] in low_media_sensitivity_tickers]
    sens_p2_test = [r for r in test_rows if r["canonical_ticker"] in low_media_sensitivity_tickers]
    sens_p1_loeo = [r for r in supervised_2026 if r["canonical_ticker"] in low_media_sensitivity_tickers]

    sens_tr_ids = {r["record_id"] for r in sens_p2_train}
    sens_va_ids = {r["record_id"] for r in sens_p2_val}
    sens_te_ids = {r["record_id"] for r in sens_p2_test}
    sens_lo_ids = {r["record_id"] for r in sens_p1_loeo}

    sens_p2_tr_links = [l for l in p2_clean_links["train"] if l["record_id"] in sens_tr_ids]
    sens_p2_va_links = [l for l in p2_clean_links["val"] if l["record_id"] in sens_va_ids]
    sens_p2_te_links = [l for l in p2_clean_links["test"] if l["record_id"] in sens_te_ids]
    sens_p1_lo_links = [l for l in loeo_all_links if l["record_id"] in sens_lo_ids]

    _write_csv_atomic(sens_p2_train, event_fields, sens_dir / "p2_train_low_media.csv")
    _write_csv_atomic(sens_p2_val, event_fields, sens_dir / "p2_val_low_media.csv")
    _write_csv_atomic(sens_p2_test, event_fields, sens_dir / "p2_test_low_media.csv")
    _write_csv_atomic(sens_p1_loeo, event_fields, sens_dir / "p1_loeo_low_media.csv")
    _write_csv_atomic(sens_p2_tr_links, link_fields, sens_dir / "p2_train_low_media_links.csv")
    _write_csv_atomic(sens_p2_va_links, link_fields, sens_dir / "p2_val_low_media_links.csv")
    _write_csv_atomic(sens_p2_te_links, link_fields, sens_dir / "p2_test_low_media_links.csv")
    _write_csv_atomic(sens_p1_lo_links, link_fields, sens_dir / "p1_loeo_low_media_links.csv")

    # 9. Build identical blinded model-input feature tables + separate eval manifests
    masker = HeadlineMasker()
    mi_dir = out_dir / "model_inputs"
    mi_summaries = {
        "p2_train": build_blinded_tables(train_rows, p2_clean_links["train"], masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p2_train"),
        "p2_val": build_blinded_tables(val_rows, p2_clean_links["val"], masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p2_val"),
        "p2_test": build_blinded_tables(test_rows, p2_clean_links["test"], masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p2_test"),
        "p1_loeo": build_blinded_tables(supervised_2026, loeo_all_links, masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p1_loeo"),
        "p2_train_sensitivity": build_blinded_tables(sens_p2_train, sens_p2_tr_links, masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p2_train_sensitivity"),
        "p2_val_sensitivity": build_blinded_tables(sens_p2_val, sens_p2_va_links, masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p2_val_sensitivity"),
        "p2_test_sensitivity": build_blinded_tables(sens_p2_test, sens_p2_te_links, masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p2_test_sensitivity"),
        "p1_loeo_sensitivity": build_blinded_tables(sens_p1_loeo, sens_p1_lo_links, masker, loeo_fold_by_id, low_media_sensitivity_tickers, mi_dir, "p1_loeo_sensitivity"),
    }

    def _split_summary(rows: list[dict[str, str]], links: list[dict[str, str]]) -> dict[str, Any]:
        dates = sorted(r["cutoff_at_utc"][:10] for r in rows)
        pos = sum(1 for r in rows if r["manipulation_label"] == "SUSPICIOUS_UNCONFIRMED")
        neg = sum(1 for r in rows if r["manipulation_label"] == "NO_KNOWN_CONFIRMED_CASE")
        return {
            "rows": len(rows),
            "unique_tickers": len({r["canonical_ticker"] for r in rows}),
            "suspicious_unconfirmed_rows": pos,
            "no_known_confirmed_case_rows": neg,
            "positive_rate": round(pos / len(rows), 4) if rows else 0.0,
            "cutoff_min": dates[0] if dates else "",
            "cutoff_max": dates[-1] if dates else "",
            "deduped_news_links": len(links),
        }

    split_plan = {
        "schema_version": "2.0",
        "task_definition": "suspicious_event_detection",
        "positive_label": "SUSPICIOUS_UNCONFIRMED",
        "negative_label": "NO_KNOWN_CONFIRMED_CASE",
        "random_seed": seed,
        "source_dataset_sha256": _sha256_file(events_csv),
        "model_input_contract": {
            "traceability_note": (
                "Traceability split CSVs retain all original columns. Dakota and all conventional ML models "
                "must consume ONLY `model_inputs/*_features.csv` paired with `*_eval_manifest.csv` by sample_idx."
            ),
            "common_blinded_feature_columns": list(BLINDED_MODEL_FEATURE_COLUMNS),
            "separate_eval_manifest_columns": list(EVAL_MANIFEST_COLUMNS),
            "excluded_from_model_inputs": list(EXCLUDED_METADATA_AND_PROVENANCE_COLUMNS),
            "stock_snapshot_2026_10_06_excluded": True,
            "text_masking_policy": (
                "Recomputed from final deduped pre-cutoff news_links CSVs; trailing publisher suffixes removed; "
                "all 72 universe names, tickers, BSE codes, aliases, and exchanges (NSE/BSE/BOM) replaced with <COMPANY>/<EXCHANGE>."
            ),
            "imperfect_masking_and_confounding_limitations": [
                "All 5 positive 2026 events are SME stocks and all 63 clean controls are mainboard stocks.",
                "Rule-based headline masking removes universe names/tickers/aliases/exchanges, but indirect sector/product "
                "cues (e.g., aircraft freighters, exhibition booths, cigarette tax) or executive/subsidiary names cannot be exhaustively hidden without full NER.",
                "Single-date 2026-10-06 stock snapshot fields are excluded completely to avoid cutoff-date target leakage.",
            ],
            "generated_model_input_tables": mi_summaries,
        },
        "protocol_1_primary": {
            "name": "5_fold_entity_disjoint_loeo_cv",
            "description": "Cross-event entity- and article-disjoint 5-fold Leave-One-Event-Out CV across all 141 clean 2026 records (not strictly chronological across folds).",
            "total_rows": len(supervised_2026),
            "folds": loeo_folds_meta,
            "cross_fold_link_dedup": loeo_link_dedup_stats,
        },
        "protocol_2_secondary": {
            "name": "earlier_period_train_with_disjoint_future_eval",
            "description": (
                "An earlier-period training set (2026-04-15 -> 2026-08-31) paired with two entity- and "
                "article-disjoint future evaluation subsets (val: 2026-09-30 -> 2026-10-15; test: 2026-09-30 -> 2026-10-18). "
                "Val and Test are entity- and article-disjoint from each other, not strictly chronological relative to each other."
            ),
            "splits": {
                "train": {**_split_summary(train_rows, p2_clean_links["train"]), "record_ids": [r["record_id"] for r in train_rows]},
                "val": {**_split_summary(val_rows, p2_clean_links["val"]), "record_ids": [r["record_id"] for r in val_rows]},
                "test": {**_split_summary(test_rows, p2_clean_links["test"]), "record_ids": [r["record_id"] for r in test_rows]},
            },
            "cross_split_link_dedup": p2_link_dedup_stats,
        },
        "low_media_coverage_sensitivity_analysis": {
            "description": (
                "Low-media-coverage sensitivity analysis (NOT a segment-matched evaluation): restricts clean controls to "
                f"the {len(low_media_ctrl_tickers)} mainboard controls with <= {LOW_MEDIA_THRESHOLD_ARTICLES} total pre-cutoff articles."
            ),
            "threshold_total_articles": LOW_MEDIA_THRESHOLD_ARTICLES,
            "control_tickers": low_media_ctrl_tickers,
            "all_sensitivity_tickers": sorted(low_media_sensitivity_tickers),
            "materialized_counts": {
                "protocol_1_loeo": _split_summary(sens_p1_loeo, sens_p1_lo_links),
                "protocol_2_train": _split_summary(sens_p2_train, sens_p2_tr_links),
                "protocol_2_val": _split_summary(sens_p2_val, sens_p2_va_links),
                "protocol_2_test": _split_summary(sens_p2_test, sens_p2_te_links),
            },
            "article_count_distributions": {
                "positives_5_smes_90d": _distribution_stats([
                    int(r["news_count_90d"]) for r in supervised_2026
                    if r["manipulation_label"] == "SUSPICIOUS_UNCONFIRMED"
                ]),
                "positives_5_smes_total": _distribution_stats([
                    int(r["news_count_total_pre_cutoff"]) for r in supervised_2026
                    if r["manipulation_label"] == "SUSPICIOUS_UNCONFIRMED"
                ]),
                "all_63_controls_90d": _distribution_stats([
                    int(r["news_count_90d"]) for r in supervised_2026
                    if r["canonical_ticker"] in clean_ctrl_tickers
                ]),
                "all_63_controls_total": _distribution_stats([
                    int(r["news_count_total_pre_cutoff"]) for r in supervised_2026
                    if r["canonical_ticker"] in clean_ctrl_tickers
                ]),
                "sensitivity_17_low_media_controls_total": _distribution_stats([
                    int(r["news_count_total_pre_cutoff"]) for r in supervised_2026
                    if r["canonical_ticker"] in low_media_ctrl_tickers
                ]),
            },
        },
        "sidecars": {
            "excluded_temporal_overlap": {"rows": len(excluded_temporal_overlap)},
            "excluded_prior_offenders": {"rows": len(excluded_prior_offenders), "tickers": sorted(PRIOR_OFFENDER_TICKERS)},
            "historical_pre_news": {"rows": len(historical_pre_news), "label": "CONFIRMED_MANIPULATION"},
            "unlabeled_live_eval": {"rows": len(unlabeled_live_eval), "label": "UNLABELED_LIVE_TIP"},
        },
    }
    _write_json_atomic(split_plan, out_dir / "split_plan.json")

    audit = audit_dataset_splits(events_csv=events_csv, splits_dir=out_dir)
    return {"split_plan": split_plan, "audit": audit}


def audit_dataset_splits(
    events_csv: Path = COMBINED_EVENTS_CSV,
    splits_dir: Path = DEFAULT_SPLITS_DIR,
) -> dict[str, Any]:
    """Verify leakage, blinding, headline masking, sensitivity parity, and 242-row reconciliation."""
    def _load(rel_path: str) -> tuple[list[str], list[dict[str, str]]]:
        with open(splits_dir / rel_path, newline="", encoding="utf-8") as f:
            r = csv.DictReader(f)
            return list(r.fieldnames or []), list(r)

    with open(events_csv, newline="", encoding="utf-8") as f:
        master = list(csv.DictReader(f))

    _, train = _load("train.csv")
    _, val = _load("val.csv")
    _, test = _load("test.csv")
    _, excl_temp = _load("excluded_temporal_overlap.csv")
    _, excl_prior = _load("excluded_prior_offenders.csv")
    _, hist = _load("historical_pre_news.csv")
    _, unlabeled = _load("unlabeled_live_eval.csv")
    _, loeo_all = _load("loeo_cv_all_141.csv")

    _, t_links = _load("train_news_links.csv")
    _, v_links = _load("val_news_links.csv")
    _, te_links = _load("test_news_links.csv")
    _, loeo_links = _load("loeo_cv_news_links.csv")
    plan = json.loads((splits_dir / "split_plan.json").read_text(encoding="utf-8"))

    checks: dict[str, dict[str, Any]] = {}

    def _record_check(name: str, passed: bool, detail: Any) -> None:
        checks[name] = {"passed": bool(passed), "detail": detail}

    # 1. Exact 242-row & ID/label reconciliation
    all_part_rows = train + val + test + excl_temp + excl_prior + hist + unlabeled
    master_by_id = {r["record_id"]: r for r in master}
    part_by_id = {r["record_id"]: r for r in all_part_rows}
    missing_ids = sorted(set(master_by_id) - set(part_by_id))
    extra_ids = sorted(set(part_by_id) - set(master_by_id))
    label_mismatches = [
        rid for rid in set(master_by_id) & set(part_by_id)
        if master_by_id[rid]["manipulation_label"] != part_by_id[rid]["manipulation_label"]
        or master_by_id[rid]["group_id"] != part_by_id[rid]["group_id"]
    ]
    _record_check(
        "reconciliation_242_rows",
        len(all_part_rows) == len(master) == 242 and not missing_ids and not extra_ids and not label_mismatches,
        {"master_rows": len(master), "partitioned_rows_sum": len(all_part_rows), "missing_ids": missing_ids, "extra_ids": extra_ids, "label_or_group_mismatches": label_mismatches},
    )

    # 2. Label purity
    sup_labels = Counter(r["manipulation_label"] for r in (train + val + test + loeo_all))
    _record_check(
        "suspicious_label_purity",
        set(sup_labels.keys()) == {"SUSPICIOUS_UNCONFIRMED", "NO_KNOWN_CONFIRMED_CASE"},
        dict(sup_labels),
    )

    # 3. Protocol 2 chronological precedence
    max_train = max(r["cutoff_at_utc"] for r in train)
    min_val = min(r["cutoff_at_utc"] for r in val)
    min_test = min(r["cutoff_at_utc"] for r in test)
    _record_check(
        "protocol_2_train_strictly_before_val_and_test",
        max_train < min_val and max_train < min_test,
        {"max_train_cutoff": max_train, "min_val_cutoff": min_val, "min_test_cutoff": min_test},
    )

    # 4. Pairwise ticker, group, url_hash, norm_headline disjointness
    p2_data = {"train": (train, t_links), "val": (val, v_links), "test": (test, te_links)}
    for a_name, b_name in (("train", "val"), ("train", "test"), ("val", "test")):
        rows_a, links_a = p2_data[a_name]
        rows_b, links_b = p2_data[b_name]
        t_ov = sorted({r["canonical_ticker"] for r in rows_a} & {r["canonical_ticker"] for r in rows_b})
        g_ov = sorted({r["group_id"] for r in rows_a} & {r["group_id"] for r in rows_b})
        u_ov = sorted({l["url_hash"] for l in links_a} & {l["url_hash"] for l in links_b})
        h_ov = sorted(
            {chn._normalize_headline(l["headline"]) for l in links_a if l["headline"]}
            & {chn._normalize_headline(l["headline"]) for l in links_b if l["headline"]}
        )
        _record_check(f"pairwise_ticker_disjoint_{a_name}_{b_name}", len(t_ov) == 0, t_ov)
        _record_check(f"pairwise_group_disjoint_{a_name}_{b_name}", len(g_ov) == 0, g_ov)
        _record_check(f"pairwise_url_hash_disjoint_{a_name}_{b_name}", len(u_ov) == 0, u_ov)
        _record_check(f"pairwise_norm_headline_disjoint_{a_name}_{b_name}", len(h_ov) == 0, h_ov)

    # 5. LOEO fold pair disjointness
    folds = plan["protocol_1_primary"]["folds"]
    fold_names = sorted(folds.keys())
    loeo_row_by_id = {r["record_id"]: r for r in loeo_all}
    links_by_rid: dict[str, list[dict[str, str]]] = defaultdict(list)
    for l in loeo_links:
        links_by_rid[l["record_id"]].append(l)

    max_f_t = max_f_u = max_f_h = 0
    for i in range(len(fold_names)):
        for j in range(i + 1, len(fold_names)):
            rids_i = folds[fold_names[i]]["record_ids"]
            rids_j = folds[fold_names[j]]["record_ids"]
            max_f_t = max(max_f_t, len({loeo_row_by_id[rid]["canonical_ticker"] for rid in rids_i} & {loeo_row_by_id[rid]["canonical_ticker"] for rid in rids_j}))
            max_f_u = max(max_f_u, len({l["url_hash"] for rid in rids_i for l in links_by_rid[rid]} & {l["url_hash"] for rid in rids_j for l in links_by_rid[rid]}))
            max_f_h = max(max_f_h, len({chn._normalize_headline(l["headline"]) for rid in rids_i for l in links_by_rid[rid] if l["headline"]} & {chn._normalize_headline(l["headline"]) for rid in rids_j for l in links_by_rid[rid] if l["headline"]}))
    _record_check("loeo_all_fold_pairs_disjoint", max_f_t == 0 and max_f_u == 0 and max_f_h == 0, {"max_ticker_overlap": max_f_t, "max_url_overlap": max_f_u, "max_hl_overlap": max_f_h})

    # 6. Point-in-time news & stock cutoff checks
    post_news = sum(1 for l in (t_links + v_links + te_links + loeo_links) if l["published_at_utc"] > l["cutoff_at_utc"])
    post_stock = sum(1 for r in all_part_rows if r["stock_trade_date"] and (r["stock_trade_date"] + "T10:00:00+00:00") > r["cutoff_at_utc"])
    _record_check("point_in_time_news_no_future_leak", post_news == 0, {"future_news_links": post_news})
    _record_check("point_in_time_stock_no_future_leak", post_stock == 0, {"future_stock_rows": post_stock})

    # 7. Blinded model-input contract & zero identity/label leakage in model_inputs/*_features.csv
    excluded_set = set(EXCLUDED_METADATA_AND_PROVENANCE_COLUMNS) | {"label_binary", "sample_idx", "loeo_fold"}
    masker = HeadlineMasker()
    identity_scan_re = masker._ci_re
    exchange_scan_re = masker._ex_re
    cs_scan_re = masker._cs_re

    mi_prefixes = [
        ("p2_train", train), ("p2_val", val), ("p2_test", test), ("p1_loeo", loeo_all),
        ("p2_train_sensitivity", _load("sensitivity_low_media/p2_train_low_media.csv")[1]),
        ("p2_val_sensitivity", _load("sensitivity_low_media/p2_val_low_media.csv")[1]),
        ("p2_test_sensitivity", _load("sensitivity_low_media/p2_test_low_media.csv")[1]),
        ("p1_loeo_sensitivity", _load("sensitivity_low_media/p1_loeo_low_media.csv")[1]),
    ]

    bad_cols: list[str] = []
    parity_mismatches: list[str] = []
    unmasked_leaks: list[str] = []
    numeric_missing: list[str] = []
    num_cols = [c for c in BLINDED_MODEL_FEATURE_COLUMNS if c != "masked_headlines_concat"]

    for prefix, orig_rows in mi_prefixes:
        f_cols, f_rows = _load(f"model_inputs/{prefix}_features.csv")
        m_cols, m_rows = _load(f"model_inputs/{prefix}_eval_manifest.csv")
        if f_cols != list(BLINDED_MODEL_FEATURE_COLUMNS) or (set(f_cols) & excluded_set):
            bad_cols.append(prefix)
        if m_cols != list(EVAL_MANIFEST_COLUMNS):
            bad_cols.append(f"{prefix}_manifest")
        if len(f_rows) != len(m_rows) or len(f_rows) != len(orig_rows):
            parity_mismatches.append(f"{prefix}: rows f={len(f_rows)} m={len(m_rows)} orig={len(orig_rows)}")
            continue
        for idx, (fr, mr, orow) in enumerate(zip(f_rows, m_rows, orig_rows)):
            if mr["record_id"] != orow["record_id"] or int(mr["sample_idx"]) != idx:
                parity_mismatches.append(f"{prefix}[{idx}] rid mismatch")
            elif _row_sha256(fr, BLINDED_MODEL_FEATURE_COLUMNS) != mr["features_row_sha256"]:
                parity_mismatches.append(f"{prefix}[{idx}] sha256 mismatch")
            for nc in num_cols:
                if (fr.get(nc) or "").strip() == "":
                    numeric_missing.append(f"{prefix}[{idx}].{nc}")
            hl = fr["masked_headlines_concat"]
            if hl and (identity_scan_re.search(hl) or exchange_scan_re.search(hl) or cs_scan_re.search(hl)):
                unmasked_leaks.append(f"{prefix}[{idx}]")

    _record_check("model_inputs_strict_exclusion_and_schema", len(bad_cols) == 0, bad_cols)
    _record_check("model_inputs_parity_and_manifest_alignment", len(parity_mismatches) == 0, parity_mismatches)
    _record_check("model_inputs_zero_missing_numeric_values", len(numeric_missing) == 0, numeric_missing[:10])
    _record_check("model_inputs_zero_universe_identity_in_masked_text", len(unmasked_leaks) == 0, unmasked_leaks[:10])

    # 8. Sensitivity subset split preservation check
    sens_tickers = set(plan["low_media_coverage_sensitivity_analysis"]["all_sensitivity_tickers"])
    _, s_tr = _load("sensitivity_low_media/p2_train_low_media.csv")
    _, s_va = _load("sensitivity_low_media/p2_val_low_media.csv")
    _, s_te = _load("sensitivity_low_media/p2_test_low_media.csv")
    _, s_lo = _load("sensitivity_low_media/p1_loeo_low_media.csv")
    sens_ok = (
        {r["record_id"] for r in s_tr} == {r["record_id"] for r in train if r["canonical_ticker"] in sens_tickers}
        and {r["record_id"] for r in s_va} == {r["record_id"] for r in val if r["canonical_ticker"] in sens_tickers}
        and {r["record_id"] for r in s_te} == {r["record_id"] for r in test if r["canonical_ticker"] in sens_tickers}
        and {r["record_id"] for r in s_lo} == {r["record_id"] for r in loeo_all if r["canonical_ticker"] in sens_tickers}
    )
    _record_check(
        "sensitivity_low_media_preserves_splits",
        sens_ok,
        {"p1_loeo": len(s_lo), "p2_train": len(s_tr), "p2_val": len(s_va), "p2_test": len(s_te)},
    )

    all_passed = all(c["passed"] for c in checks.values())
    audit_report = {
        "all_assertions_passed": all_passed,
        "checks": checks,
        "counts_summary": {
            "protocol_2": {"train": len(train), "val": len(val), "test": len(test), "excluded_temporal_overlap": len(excl_temp)},
            "protocol_1_loeo_rows": len(loeo_all),
            "sensitivity_low_media": {"p1_loeo": len(s_lo), "p2_train": len(s_tr), "p2_val": len(s_va), "p2_test": len(s_te)},
            "excluded_prior_offenders": len(excl_prior),
            "historical_pre_news": len(hist),
            "unlabeled_live_eval": len(unlabeled),
            "total_reconciled": len(all_part_rows),
        },
    }
    _write_json_atomic(audit_report, splits_dir / "split_audit_report.json")
    return audit_report


def main() -> int:
    parser = argparse.ArgumentParser(description="Create and audit leakage-free blinded splits for Dakota.")
    parser.add_argument("--splits-dir", type=Path, default=DEFAULT_SPLITS_DIR)
    parser.add_argument("--audit-only", action="store_true", help="Audit existing splits without rewriting them.")
    args = parser.parse_args()

    if args.audit_only:
        audit = audit_dataset_splits(splits_dir=args.splits_dir)
    else:
        res = generate_splits(out_dir=args.splits_dir)
        audit = res["audit"]

    print("=" * 60)
    print("SPLIT & MODEL-INPUT AUDIT RESULTS")
    print("=" * 60)
    for name, info in audit["checks"].items():
        status = "PASS" if info["passed"] else "FAIL"
        print(f"  [{status}] {name}")
    print(f"\nAll assertions passed: {audit['all_assertions_passed']}")
    return 0 if audit["all_assertions_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
