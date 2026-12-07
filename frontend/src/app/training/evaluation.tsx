import { Bars, count, DataTable, decimal, label, options, percent, Stats, Switches, type Query } from "./metrics";
import type { Surveillance, TextEvaluation } from "./reports";
import styles from "./training.module.css";

export function SurveillancePanel({ report, query }: { report: Surveillance | null; query: Query }) {
  const split = query.split === "validation" ? "validation" : "holdout";
  const scores = split === "validation" ? report?.validation_metrics : report?.holdout_test_metrics;
  const operating = scores?.operating_metrics;
  return (
    <section id="surveillance" className={styles.section} aria-labelledby="surveillance-title">
      <div className={styles.sectionHead}>
        <div><h2 id="surveillance-title">Surveillance</h2><p>QN manipulation detector {report ? `· v${report.model_version}` : ""}</p></div>
        {report ? <Switches title="Surveillance split" options={options(query, "split", [["validation", "Validation"], ["holdout", "Held-out test"]], split)} /> : null}
      </div>
      {report && scores && operating ? (
        <>
          <Stats items={[
            { label: "ROC AUC", value: decimal(scores.roc_auc, 3), note: "Ranking across thresholds" },
            { label: "PR AUC", value: decimal(scores.pr_auc, 3), note: `${count(scores.positive_count)} positives / ${count(scores.total_samples)} samples` },
            { label: "Operating precision", value: percent(operating.precision) },
            { label: "Operating recall", value: percent(operating.recall) },
          ]} />
          <div className={styles.splitGrid}>
            <div className={styles.matrixPanel}>
              <h3>Confusion matrix</h3>
              <p>Decision threshold {percent(report.operating_threshold, 2)}</p>
              <dl className={styles.matrix}>
                <div><dt>True positives</dt><dd>{count(operating.confusion_matrix.tp)}</dd></div>
                <div><dt>False positives</dt><dd>{count(operating.confusion_matrix.fp)}</dd></div>
                <div><dt>False negatives</dt><dd>{count(operating.confusion_matrix.fn)}</dd></div>
                <div><dt>True negatives</dt><dd>{count(operating.confusion_matrix.tn)}</dd></div>
              </dl>
              <p>F1 {decimal(operating.f1, 3)} · Balanced accuracy {percent(operating.balanced_accuracy)}</p>
              <p>Brier {decimal(scores.brier_score, 4)} · Calibration error {decimal(scores.expected_calibration_error, 4)}</p>
            </div>
            <div className={styles.plot}>
              <div className={styles.plotHead}><h3>Top feature importances</h3><span>Share of total importance</span></div>
              <Bars title="Top six feature importances" rows={Object.entries(report.feature_importances).sort(([, a], [, b]) => b - a).slice(0, 6).map(([key, value], index) => ({
                name: label(key), value, highlighted: index === 0,
              }))} format={percent} />
            </div>
          </div>
          <details className={styles.details}>
            <summary>Precision and recall by threshold</summary>
            <DataTable title="Surveillance threshold sweep" headers={["Threshold", "Precision", "Recall", "F1", "True positives", "False positives", "Missed positives"]} rows={Object.entries(scores.threshold_metrics).sort(([a], [b]) => Number(a) - Number(b)).map(([key, s]) => ({
              name: percent(Number(key), 2), cells: [percent(s.precision), percent(s.recall), decimal(s.f1, 3), s.true_positives, s.false_positives, s.false_negatives], highlighted: Number(key) === report.operating_threshold,
            }))} />
          </details>
          <details className={styles.details}>
            <summary>Architecture and feature list</summary>
            <p><code>{report.architecture}</code></p>
            <p>Trained {report.trained_at.slice(0, 10)} · {count(report.train_samples)} samples · {decimal(report.training_duration_seconds, 2)} s</p>
            <DataTable title="Full surveillance feature importance list" headers={["Feature", "Importance"]} rows={Object.entries(report.feature_importances).sort(([, a], [, b]) => b - a).map(([name, value]) => ({ name: label(name), cells: [percent(value, 2)] }))} />
          </details>
        </>
      ) : <p className={styles.empty}>The surveillance model report is unavailable.</p>}
    </section>
  );
}

const textNames: Record<string, string> = {
  majority_class: "Majority class",
  tfidf_logistic_regression: "TF-IDF + logistic regression",
  tfidf_complement_nb: "TF-IDF + complement NB",
  mock_classifier_control: "Mock control",
  official_simple_jev_qwen9b: "Jev · Qwen 9B",
};

export function TextPanel({ report, query }: { report: TextEvaluation | null; query: Query }) {
  const rows = Object.entries(report?.results ?? {});
  const selection = rows.find(([key]) => key === query.model) ?? rows.find(([key]) => key === "tfidf_complement_nb") ?? rows[0];

  return (
    <section id="text-eval" className={styles.section} aria-labelledby="text-title">
      <div className={styles.sectionHead}><div><h2 id="text-title">Text evaluation</h2><p>Financial stance classification and Jev inference</p></div></div>
      {report && selection ? (
        <>
          <p>Reference labels are {report.target_label_field === "ai_suggested_label" ? "AI suggestions" : label(report.target_label_field)}. Sample counts vary by model.</p>
          <DataTable title="Text evaluation by model" headers={["Model", "Samples", "Accuracy", "95% CI", "Macro F1", "Mean latency (ms)"]} rows={rows.map(([key, score]) => ({
            name: textNames[key] ?? label(key),
            cells: [count(score.total_samples), percent(score.accuracy), score.ci_95?.length === 2 ? score.ci_95.map((v) => percent(v)).join(" – ") : "—", decimal(score.macro_f1, 3), decimal(score.mean_latency_ms, 2)],
            highlighted: key === selection[0],
          }))} />
          <div className={styles.benchmark}>
            <div className={styles.subhead}><h3>Model breakdown</h3><span>Report dated {report.evaluation_timestamp.slice(0, 10)}</span></div>
            <Switches title="Text evaluation model" options={options(query, "model", rows.map(([key]) => [key, textNames[key] ?? label(key)]), selection[0])} />
            {selection[1].per_class ? (
              <DataTable title="Test metrics by stance class" headers={["Class", "Precision", "Recall", "F1", "Support"]} rows={Object.entries(selection[1].per_class).map(([name, s]) => ({
                name, cells: [percent(s.precision), percent(s.recall), decimal(s.f1, 3), count(s.support)],
              }))} />
            ) : (
              <div className={styles.note}>
                {selection[1].model_id ? <p><code>{selection[1].model_id}</code></p> : null}
                <p>Per-class scores unavailable in this report.{selection[1].peak_vram_gib != null ? ` Peak VRAM ${decimal(selection[1].peak_vram_gib, 2)} GiB.` : ""}</p>
              </div>
            )}
          </div>
        </>
      ) : <p className={styles.empty}>The text evaluation report is unavailable.</p>}
    </section>
  );
}
