import { readFile } from "node:fs/promises";
import path from "node:path";

type Cohort = {
  rows: number;
  dates: number;
  first_origin: string;
  last_origin: string;
};

type ForecastScores = {
  mae: number[];
  equal_date_mae: number[];
  direction_accuracy_nonflat: number;
  balanced_direction_accuracy_nonflat: number;
  direction_coverage_nonflat: number;
  dates_beating_zero_return_and_persistence: number[];
};

type AuditCohort = Cohort & {
  metrics: Record<string, ForecastScores>;
  train_majority_direction_accuracy_nonflat: number;
};

export type ForecastAudit = {
  targets: string[];
  original: AuditCohort;
  forward: AuditCohort;
  ridge_prepared_row_latency_us: Record<string, number>;
  checkpoint_sha256: Record<string, string>;
};

type BenchmarkScores = {
  validation_mae: number[];
  test_mae: number[];
  fit_seconds?: number;
  single_row_warm_p95_ms?: number;
};

export type Benchmark = {
  targets: string[];
  lookback_sessions: number;
  horizon_sessions: number;
  archive_session_count: number;
  complete_windows: number;
  possible_windows_after_lookback: number;
  splits: Record<string, Cohort>;
  persistence: BenchmarkScores;
  models: Record<string, BenchmarkScores>;
  validation_selected: string;
  fused_ridge: { single_row_warm_p95_ms: number; max_absolute_prediction_difference: number };
};

export type Informer = {
  targets: string[];
  device: string;
  seed: number;
  selected_epoch: number;
  training_rows: number;
  validation_rows: number;
  test_rows: number;
  fit_and_validation_seconds: number;
  single_row_warm_p95_ms: number;
  validation_mae_by_epoch: number[][];
  test_mae: number[];
  checkpoint_sha256: string;
};

type Confusion = Record<"tn" | "fp" | "fn" | "tp", number>;

type Threshold = {
  precision: number;
  recall: number;
  f1: number;
  true_positives: number;
  false_positives: number;
  false_negatives: number;
};

type SurveillanceSplit = {
  total_samples: number;
  positive_count: number;
  roc_auc: number;
  pr_auc: number;
  brier_score: number;
  expected_calibration_error: number;
  operating_metrics: Pick<Threshold, "precision" | "recall" | "f1"> & {
    balanced_accuracy: number;
    confusion_matrix: Confusion;
  };
  threshold_metrics: Record<string, Threshold>;
};

export type Surveillance = {
  model_version: string;
  architecture: string;
  trained_at: string;
  training_duration_seconds: number;
  feature_importances: Record<string, number>;
  operating_threshold: number;
  train_samples: number;
  validation_metrics: SurveillanceSplit;
  holdout_test_metrics: SurveillanceSplit;
};

export type TextScore = {
  total_samples: number;
  accuracy: number | null;
  ci_95?: number[];
  macro_f1?: number;
  mean_latency_ms?: number;
  peak_vram_gib?: number;
  model_id?: string;
  status?: string;
  per_class?: Record<string, { precision: number; recall: number; f1: number; support: number }>;
};

export type TextEvaluation = {
  evaluation_timestamp: string;
  target_label_field: string;
  total_records_evaluated: number;
  results: Record<string, TextScore>;
};

type DataQuality = {
  total_records_audited: number;
  human_reviewed_records: number;
  checks: { check: string; status: string; details: string }[];
};

export const sources = {
  audit: "data/research/bse_forecast_audit_results.json",
  benchmark: "data/research/bse_forecast_dev_results.json",
  informer: "data/research/bse_informer_dev_results.json",
  surveillance: "data/models/qn_manipulation_v1.meta.json",
  text: "data/research/experiment_manifest.json",
  quality: "data/research/data_quality_report.json",
} as const;

// The normal Dakota launcher runs Next from frontend/. Read only known reports,
// so refreshing the page can pick up new exports without rebuilding Next.
async function readReport<T>(key: keyof typeof sources, fields: (keyof T)[]): Promise<T | null> {
  try {
    const root = path.resolve(process.cwd(), "..");
    const reportPath = path.join(/* turbopackIgnore: true */ root, sources[key]);
    const raw = await readFile(/* turbopackIgnore: true */ reportPath, "utf8");
    const value: unknown = JSON.parse(raw.replace(/^\uFEFF/, ""));
    return value && typeof value === "object" && fields.every((field) => field in value)
      ? value as T
      : null;
  } catch {
    return null;
  }
}

export async function loadReports() {
  const [audit, benchmark, informer, surveillance, text, quality] = await Promise.all([
    readReport<ForecastAudit>("audit", ["targets", "original", "forward"]),
    readReport<Benchmark>("benchmark", ["models", "splits", "targets"]),
    readReport<Informer>("informer", ["targets", "validation_mae_by_epoch", "test_mae"]),
    readReport<Surveillance>("surveillance", ["validation_metrics", "holdout_test_metrics", "feature_importances"]),
    readReport<TextEvaluation>("text", ["results", "total_records_evaluated"]),
    readReport<DataQuality>("quality", ["checks", "human_reviewed_records"]),
  ]);

  return { audit, benchmark, informer, surveillance, text, quality };
}
