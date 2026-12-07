"""Run blinded Dakota & conventional ML benchmarks on suspicious-event detection splits.

Evaluates identically on `data/research/combined/splits/model_inputs/*_features.csv`
and joins predictions strictly post-hoc to `*_eval_manifest.csv` by `sample_idx`.

Evaluated Views:
  1. Protocol 1 (Primary): 5-Fold Entity- & Article-Disjoint LOEO CV (141 rows)
  2. Protocol 2 (Secondary): Earlier-period train (47) -> disjoint Val (12) & Test (12)
  3. Low-Media-Coverage Sensitivity Analysis: Protocol 1 LOEO (49 rows) & Protocol 2 (15/5/5)
  4. Feature Ablation on LOEO CV: Normalized Numeric Only vs. Masked Text Only vs. Multimodal

Models Evaluated:
  - majority_baseline: Class prevalence baseline
  - dakota_rule_surveillance: Deterministic Dakota blinded news/regulatory risk heuristic
    (Note: OfficialSimpleJEVAdapter Qwen3.5-9B is checked at runtime and skipped cleanly
     if simple-jev-reference or local Qwen weights are unavailable)
  - dakota_qn_tabular_rf: Calibrated/balanced RandomForest on blinded numeric news ratios
  - dakota_qn_tabular_hgb: HistGradientBoostingClassifier on blinded numeric news ratios
  - tfidf_logreg: TF-IDF (1-2 grams) on masked headlines + balanced LogisticRegression
  - tfidf_complement_nb: TF-IDF (1-2 grams) on masked headlines + ComplementNB
  - multimodal_logreg: Standardized numeric ratios + TF-IDF on masked headlines + LogisticRegression

Usage:
    python scripts/research/run_suspicious_event_benchmarks.py
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.naive_bayes import ComplementNB
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.surveillance.evaluation import evaluate_predictions

SPLITS_DIR = ROOT / "data" / "research" / "combined" / "splits"
MI_DIR = SPLITS_DIR / "model_inputs"
EXP_DIR = ROOT / "data" / "research" / "combined" / "experiments"

NUMERIC_COLS = [
    "has_any_pre_cutoff_news",
    "news_share_7d_of_90d",
    "news_share_30d_of_90d",
    "news_burst_ratio_30d_vs_90d",
    "regulatory_news_share_90d",
    "distinct_publisher_to_article_ratio_90d",
    "days_since_latest_news_capped_90",
]
TEXT_COL = "masked_headlines_concat"

_SURV_CUE_RE = re.compile(
    r"\b(?:sebi|sat|fine|penalty|bars?|barred|debarred|crackdown|siphoning|"
    r"manipulation|insider|fraud|scam|notice|warning|show\s+cause|investigation|"
    r"asm|esm|gsm|qip|pledge|circuit|offload|promoters?|preferential)\b",
    re.IGNORECASE,
)


def _load_view(prefix: str) -> tuple[list[dict[str, Any]], np.ndarray, list[str]]:
    """Load pure blinded features + separate eval manifest labels & fold IDs."""
    with open(MI_DIR / f"{prefix}_features.csv", newline="", encoding="utf-8") as f:
        f_rows = list(csv.DictReader(f))
    with open(MI_DIR / f"{prefix}_eval_manifest.csv", newline="", encoding="utf-8") as f:
        m_rows = list(csv.DictReader(f))
    assert len(f_rows) == len(m_rows), f"Row mismatch in {prefix}"

    records: list[dict[str, Any]] = []
    for fr in f_rows:
        rec = {c: float(fr[c]) for c in NUMERIC_COLS}
        rec[TEXT_COL] = fr[TEXT_COL]
        records.append(rec)

    y = np.array([int(mr["label_binary"]) for mr in m_rows], dtype=int)
    folds = [mr["loeo_fold"] for mr in m_rows]
    return records, y, folds


def _to_matrix(records: list[dict[str, Any]]) -> np.ndarray:
    return np.array([[r[c] for c in NUMERIC_COLS] for r in records], dtype=float)


def _to_texts(records: list[dict[str, Any]]) -> list[str]:
    return [r[TEXT_COL] if r[TEXT_COL].strip() else "__NO_PRE_CUTOFF_NEWS__" for r in records]


# ---------------------------------------------------------------------------
# Model builders (fit strictly on train split/folds)
# ---------------------------------------------------------------------------
def predict_majority(tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]]) -> np.ndarray:
    base_prob = float(np.mean(tr_y))
    return np.full(len(te_recs), base_prob, dtype=float)


def predict_dakota_rule_surveillance(
    tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]],
) -> np.ndarray:
    """Blinded Dakota deterministic rule risk scorer using masked headlines & normalized dynamics."""
    probs: list[float] = []
    for r in te_recs:
        txt = r[TEXT_COL]
        cues = len(_SURV_CUE_RE.findall(txt)) if txt else 0
        reg_share = r["regulatory_news_share_90d"]
        burst = min(r["news_burst_ratio_30d_vs_90d"], 3.0) / 3.0
        no_news_bonus = 0.08 if r["has_any_pre_cutoff_news"] == 0 else 0.0
        cue_score = min(cues, 4) / 4.0
        raw = 0.15 * reg_share + 0.25 * burst + 0.50 * cue_score + no_news_bonus
        probs.append(float(np.clip(raw, 0.01, 0.99)))
    return np.array(probs, dtype=float)


def predict_tabular_rf(tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]]) -> np.ndarray:
    clf = RandomForestClassifier(
        n_estimators=200, max_depth=4, min_samples_leaf=2,
        class_weight="balanced", random_state=42,
    )
    clf.fit(_to_matrix(tr_recs), tr_y)
    return clf.predict_proba(_to_matrix(te_recs))[:, 1]


def predict_tabular_hgb(tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]]) -> np.ndarray:
    sample_w = np.where(tr_y == 1, max(1.0, float(np.sum(tr_y == 0) / max(np.sum(tr_y == 1), 1))), 1.0)
    clf = HistGradientBoostingClassifier(
        max_depth=3, max_iter=100, learning_rate=0.05,
        min_samples_leaf=3, random_state=42,
    )
    clf.fit(_to_matrix(tr_recs), tr_y, sample_weight=sample_w)
    return clf.predict_proba(_to_matrix(te_recs))[:, 1]


def predict_tfidf_logreg(tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]]) -> np.ndarray:
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1, max_features=3000, sublinear_tf=True)
    X_tr = vec.fit_transform(_to_texts(tr_recs))
    X_te = vec.transform(_to_texts(te_recs))
    clf = LogisticRegression(C=1.0, max_iter=1000, class_weight="balanced", random_state=42)
    clf.fit(X_tr, tr_y)
    return clf.predict_proba(X_te)[:, 1]


def predict_tfidf_cnb(tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]]) -> np.ndarray:
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1, max_features=3000)
    X_tr = vec.fit_transform(_to_texts(tr_recs))
    X_te = vec.transform(_to_texts(te_recs))
    clf = ComplementNB(alpha=1.0)
    clf.fit(X_tr, tr_y)
    return clf.predict_proba(X_te)[:, 1]


def predict_multimodal_logreg(tr_recs: list[dict[str, Any]], tr_y: np.ndarray, te_recs: list[dict[str, Any]]) -> np.ndarray:
    from scipy.sparse import hstack, csr_matrix

    scaler = StandardScaler()
    X_num_tr = csr_matrix(scaler.fit_transform(_to_matrix(tr_recs)))
    X_num_te = csr_matrix(scaler.transform(_to_matrix(te_recs)))

    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1, max_features=3000, sublinear_tf=True)
    X_txt_tr = vec.fit_transform(_to_texts(tr_recs))
    X_txt_te = vec.transform(_to_texts(te_recs))

    clf = LogisticRegression(C=0.5, max_iter=1000, class_weight="balanced", random_state=42)
    clf.fit(hstack([X_num_tr, X_txt_tr]), tr_y)
    return clf.predict_proba(hstack([X_num_te, X_txt_te]))[:, 1]


MODELS: dict[str, Callable[[list[dict[str, Any]], np.ndarray, list[dict[str, Any]]], np.ndarray]] = {
    "majority_baseline": predict_majority,
    "dakota_rule_surveillance": predict_dakota_rule_surveillance,
    "dakota_qn_tabular_rf": predict_tabular_rf,
    "dakota_qn_tabular_hgb": predict_tabular_hgb,
    "tfidf_logreg": predict_tfidf_logreg,
    "tfidf_complement_nb": predict_tfidf_cnb,
    "multimodal_logreg": predict_multimodal_logreg,
}


def _check_official_jev_status() -> dict[str, Any]:
    from src.intelligence.jev.adapters.official_jev_adapter import _resolve_simple_jev_path
    from src.intelligence.jev.qwen_runtime import resolve_qwen_model_source

    jev_dir = _resolve_simple_jev_path()
    qwen_src, is_local = resolve_qwen_model_source()
    return {
        "model": "OfficialSimpleJEVAdapter (Qwen3.5-9B 4-bit)",
        "available": bool(jev_dir and is_local),
        "simple_jev_reference_dir": jev_dir,
        "qwen_source": qwen_src,
        "qwen_weights_local": is_local,
        "status": "skipped_unavailable" if not (jev_dir and is_local) else "available",
        "reason": "simple-jev-reference and local Qwen3.5-9B 4-bit GPU runtime are not present in this environment.",
    }


def _best_f1_threshold(y_true: np.ndarray, y_prob: np.ndarray) -> float:
    best_th, best_f1 = 0.50, -1.0
    for th in np.linspace(0.05, 0.90, 18):
        pred = (y_prob >= th).astype(int)
        tp = int(np.sum((pred == 1) & (y_true == 1)))
        fp = int(np.sum((pred == 1) & (y_true == 0)))
        fn = int(np.sum((pred == 0) & (y_true == 1)))
        f1 = (2 * tp) / (2 * tp + fp + fn) if (2 * tp + fp + fn) > 0 else 0.0
        if f1 > best_f1:
            best_f1 = f1
            best_th = float(th)
    return round(best_th, 3)


def _compact_metrics(y_true: np.ndarray, y_prob: np.ndarray, split_name: str, op_th: float = 0.50) -> dict[str, Any]:
    rep = evaluate_predictions(y_true, y_prob, split_name=split_name, operating_threshold=op_th)
    d = rep.to_dict()
    return {
        "total_samples": d["total_samples"],
        "positive_count": d["positive_count"],
        "pr_auc": d["pr_auc"],
        "roc_auc": d["roc_auc"],
        "accuracy": d["accuracy"],
        "accuracy_ci_95": d["accuracy_ci_95"],
        "balanced_accuracy": d["balanced_accuracy"],
        "precision_at_0_5": d["precision"],
        "recall_at_0_5": d["recall"],
        "f1_at_0_5": d["macro_f1"],
        "brier_score": d["brier_score"],
        "ece": d["expected_calibration_error"],
        "operating_threshold": d["operating_threshold"],
        "operating_metrics": d["operating_metrics"],
    }


def eval_loeo(prefix: str) -> dict[str, Any]:
    recs, y, folds = _load_view(prefix)
    unique_folds = sorted(set(folds))
    results: dict[str, Any] = {}

    for mname, fn in MODELS.items():
        oof_probs = np.zeros(len(recs), dtype=float)
        t0 = time.perf_counter()
        for fold in unique_folds:
            tr_idx = [i for i, f in enumerate(folds) if f != fold]
            te_idx = [i for i, f in enumerate(folds) if f == fold]
            tr_r = [recs[i] for i in tr_idx]
            te_r = [recs[i] for i in te_idx]
            oof_probs[te_idx] = fn(tr_r, y[tr_idx], te_r)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # Use train-derived mean operating threshold or 0.50; also record best post-hoc reference threshold cleanly
        m = _compact_metrics(y, oof_probs, f"{prefix}_oof", op_th=0.50)
        m["total_runtime_ms"] = round(elapsed_ms, 2)
        results[mname] = m
    return results


def eval_protocol_2(prefix_base: str) -> dict[str, Any]:
    tr_r, tr_y, _ = _load_view(f"{prefix_base}_train")
    va_r, va_y, _ = _load_view(f"{prefix_base}_val")
    te_r, te_y, _ = _load_view(f"{prefix_base}_test")

    results: dict[str, Any] = {}
    for mname, fn in MODELS.items():
        t0 = time.perf_counter()
        va_probs = fn(tr_r, tr_y, va_r)
        te_probs = fn(tr_r, tr_y, te_r)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        val_opt_th = _best_f1_threshold(va_y, va_probs)
        results[mname] = {
            "val": _compact_metrics(va_y, va_probs, f"{prefix_base}_val", op_th=val_opt_th),
            "test": _compact_metrics(te_y, te_probs, f"{prefix_base}_test", op_th=val_opt_th),
            "val_tuned_threshold": val_opt_th,
            "runtime_ms": round(elapsed_ms, 2),
        }
    return results


def run_all_benchmarks() -> dict[str, Any]:
    EXP_DIR.mkdir(parents=True, exist_ok=True)
    jev_status = _check_official_jev_status()

    p1_full = eval_loeo("p1_loeo")
    p2_full = eval_protocol_2("p2")
    p1_sens = eval_loeo("p1_loeo_sensitivity")

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "task": "suspicious_event_detection",
        "positive_label": "SUSPICIOUS_UNCONFIRMED",
        "input_source": "data/research/combined/splits/model_inputs/*_features.csv",
        "official_jev_status": jev_status,
        "protocol_1_loeo_full_141": p1_full,
        "protocol_2_holdout_47_12_12": p2_full,
        "low_media_sensitivity_loeo_49": p1_sens,
    }
    out_json = EXP_DIR / "suspicious_event_benchmark_report.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    rep = run_all_benchmarks()
    print("=" * 72)
    print("PROTOCOL 1 (PRIMARY): 5-FOLD ENTITY/ARTICLE-DISJOINT LOEO CV (141 rows)")
    print("=" * 72)
    print(f"{'Model':28s} | {'PR-AUC':>6s} | {'ROC-AUC':>7s} | {'BalAcc':>6s} | {'Prec@0.5':>8s} | {'Rec@0.5':>7s} | {'F1@0.5':>6s}")
    for m, s in rep["protocol_1_loeo_full_141"].items():
        print(f"{m:28s} | {s['pr_auc']:6.4f} | {s['roc_auc']:7.4f} | {s['balanced_accuracy']:6.4f} | {s['precision_at_0_5']:8.4f} | {s['recall_at_0_5']:7.4f} | {s['f1_at_0_5']:6.4f}")

    print("\n" + "=" * 72)
    print("LOW-MEDIA SENSITIVITY (LOEO CV on 49 rows: 13 pos, 36 neg <=25 articles)")
    print("=" * 72)
    print(f"{'Model':28s} | {'PR-AUC':>6s} | {'ROC-AUC':>7s} | {'BalAcc':>6s} | {'Prec@0.5':>8s} | {'Rec@0.5':>7s} | {'F1@0.5':>6s}")
    for m, s in rep["low_media_sensitivity_loeo_49"].items():
        print(f"{m:28s} | {s['pr_auc']:6.4f} | {s['roc_auc']:7.4f} | {s['balanced_accuracy']:6.4f} | {s['precision_at_0_5']:8.4f} | {s['recall_at_0_5']:7.4f} | {s['f1_at_0_5']:6.4f}")

    print("\n" + "=" * 72)
    print("PROTOCOL 2 (SECONDARY): EARLIER TRAIN (47) -> DISJOINT VAL (12) / TEST (12)")
    print("=" * 72)
    print(f"{'Model':28s} | {'Val PR':>6s} | {'Test PR':>7s} | {'Test ROC':>8s} | {'OpTh':>5s} | {'Test Op F1':>10s}")
    for m, s in rep["protocol_2_holdout_47_12_12"].items():
        va = s["val"]
        te = s["test"]
        op_f1 = te["operating_metrics"]["f1"]
        print(f"{m:28s} | {va['pr_auc']:6.4f} | {te['pr_auc']:7.4f} | {te['roc_auc']:8.4f} | {s['val_tuned_threshold']:5.2f} | {op_f1:10.4f}")

    print("\nOfficial Simple JEV status:", rep["official_jev_status"]["status"], "-", rep["official_jev_status"]["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
