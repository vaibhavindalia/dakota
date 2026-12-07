import { ArrowDown } from "lucide-react";
import { Bars, count, DataTable, decimal, label, options, percent, Stats, Switches, type Query } from "./metrics";
import type { Benchmark, ForecastAudit, Informer } from "./reports";
import { EpochCurve } from "./epoch-curve";
import styles from "./training.module.css";

const targetNames: Record<string, string> = {
  log_return: "Return",
  realized_log_volatility: "Volatility",
  log1p_mean_shares: "Log volume",
};
const modelNames: Record<string, string> = {
  zero_return_and_persistence: "Zero return + persistence",
  persistence: "Persistence",
  ridge: "Fused ridge",
  trees: "Boosted trees",
  informer: "Informer encoder",
  ridge_1: "Ridge (α = 1)",
  ridge_100: "Ridge (α = 100)",
  boosted_trees: "Boosted trees",
  mlp_32: "MLP (32 units)",
};

export function ForecastAuditPanel({ audit, query }: { audit: ForecastAudit | null; query: Query }) {
  const cohortKey = query.cohort === "original" ? "original" : "forward";
  const targets = audit?.targets ?? [];
  const target = targets.find((key) => key === query.target) ?? targets[0];
  const index = targets.indexOf(target);
  const cohort = audit?.[cohortKey];
  const rows = Object.entries(cohort?.metrics ?? {}).sort(([, a], [, b]) => a.mae[index] - b.mae[index]);
  const first = rows[0];
  const reference = cohort?.metrics.zero_return_and_persistence?.mae[index];
  const improvement = first && reference ? (reference - first[1].mae[index]) / reference : null;
  const trained = rows.find(([key]) => key !== "zero_return_and_persistence" && key !== "persistence");
  const gap = trained && reference ? (trained[1].mae[index] - reference) / reference : null;
  const comparison = first?.[0] === "zero_return_and_persistence" && trained && gap !== null
    ? `Best trained model: ${modelNames[trained[0]] ?? label(trained[0])}, ${percent(gap)} higher MAE.`
    : improvement !== null && improvement > 0
      ? `${percent(improvement)} lower MAE than the reference.`
      : "Pooled mean absolute error.";

  return (
    <section id="forecasts" className={styles.section} aria-labelledby="forecasts-title">
      <div className={styles.sectionHead}>
        <div><h2 id="forecasts-title">Forecast audit</h2><p>Frozen checkpoints · Five-session BSE forecasts</p></div>
        {audit ? <Switches title="Evaluation period" options={options(query, "cohort", [["original", "Original test"], ["forward", "Later period"]], cohortKey)} /> : null}
      </div>
      {cohort && first ? (
        <>
          <div className={styles.forecastGrid}>
            <aside className={styles.scorecard}>
              <span className={styles.eyebrow}>Lowest {targetNames[target]?.toLowerCase() ?? label(target)} error</span>
              <strong className={styles.score}>{decimal(first[1].mae[index])}</strong>
              <span className={styles.winner}>{modelNames[first[0]] ?? label(first[0])}</span>
              <p>{comparison}</p>
              <div className={styles.cohort}>
                <strong>{count(cohort.rows)} windows</strong>
                <span>{cohort.dates} origin dates · {cohort.first_origin} to {cohort.last_origin}</span>
              </div>
            </aside>
            <div className={styles.plot}>
              <div className={styles.plotHead}>
                <h3>Mean absolute error <ArrowDown size={15} aria-hidden="true" /></h3>
                <Switches title="Forecast target" options={options(query, "target", targets.map((key) => [key, targetNames[key] ?? label(key)]), target)} />
              </div>
              <Bars title="Pooled mean absolute error by forecaster" rows={rows.map(([key, scores], rowIndex) => ({ name: modelNames[key] ?? label(key), value: scores.mae[index], highlighted: rowIndex === 0 }))} format={decimal} />
            </div>
          </div>
          <details className={styles.details}>
            <summary>Audit scores and direction coverage</summary>
            <p>Direction metrics use non-flat returns. The training-majority direction scored {percent(cohort.train_majority_direction_accuracy_nonflat)} on this period.</p>
            <DataTable title="Forecast audit scores" headers={["Forecaster", "Pooled MAE", "Equal-date MAE", "Dates beating reference", "Direction accuracy", "Balanced direction", "Direction coverage"]} rows={rows.map(([key, s]) => ({
              name: modelNames[key] ?? label(key),
              cells: [decimal(s.mae[index]), decimal(s.equal_date_mae[index]), `${s.dates_beating_zero_return_and_persistence[index]} / ${cohort.dates}`, s.direction_coverage_nonflat > 0 ? percent(s.direction_accuracy_nonflat) : "Abstains", s.direction_coverage_nonflat > 0 ? percent(s.balanced_direction_accuracy_nonflat) : "—", percent(s.direction_coverage_nonflat)],
            }))} />
          </details>
        </>
      ) : <p className={styles.empty}>The forecast audit report is unavailable.</p>}
    </section>
  );
}

export function TrainingRuns({ benchmark, informer }: { benchmark: Benchmark | null; informer: Informer | null }) {
  return (
    <section id="training-runs" className={styles.section} aria-labelledby="runs-title">
      <div className={styles.sectionHead}><div><h2 id="runs-title">Training runs</h2><p>BSE forecasting development pilot</p></div></div>
      {informer ? (
        <>
          <div className={styles.subhead}><h3>Informer encoder</h3><span>Selected epoch {informer.selected_epoch} · {informer.device.toUpperCase()} · Seed {informer.seed}</span></div>
          <Stats items={[
            { label: "Train / validation windows", value: `${count(informer.training_rows)} / ${count(informer.validation_rows)}` },
            { label: "Fit + validation", value: `${decimal(informer.fit_and_validation_seconds, 2)} s` },
            { label: "Warm inference p95", value: `${decimal(informer.single_row_warm_p95_ms, 2)} ms`, note: "One prepared history" },
          ]} />
          <div className={styles.curves}>
            {informer.targets.map((target, index) => (
              <div key={target} className={styles.curve}>
                <h4>{targetNames[target] ?? label(target)}</h4>
                <p><strong>{decimal(informer.test_mae[index])}</strong> test MAE</p>
                <EpochCurve title={`${targetNames[target] ?? label(target)} validation MAE by epoch`} data={informer.validation_mae_by_epoch.map((values, epoch) => ({ epoch: epoch + 1, mae: values[index] }))} selected={informer.selected_epoch} />
              </div>
            ))}
          </div>
          <details className={styles.details}>
            <summary>Epoch scores and checkpoint</summary>
            <DataTable title="Informer validation mean absolute error per epoch" headers={["Epoch", ...informer.targets.map((target) => targetNames[target] ?? label(target))]} rows={informer.validation_mae_by_epoch.map((values, index) => ({
              name: `Epoch ${index + 1}`, cells: values.map((value) => decimal(value)), highlighted: index + 1 === informer.selected_epoch,
            }))} />
            <p>{count(informer.test_rows)} test windows · Checkpoint SHA-256 <code>{informer.checkpoint_sha256}</code></p>
          </details>
        </>
      ) : <p className={styles.empty}>The Informer run report is unavailable.</p>}

      {benchmark ? (
        <div className={styles.benchmark}>
          <div className={styles.subhead}><h3>Classical baselines</h3><span>{benchmark.lookback_sessions} input sessions · {benchmark.horizon_sessions} forecast sessions</span></div>
          <p>{count(benchmark.complete_windows)} of {count(benchmark.possible_windows_after_lookback)} windows complete before purging · {benchmark.archive_session_count} archive sessions.</p>
          <DataTable title="Classical benchmark scores and latency" headers={["Forecaster", ...benchmark.targets.map((target) => `${targetNames[target] ?? label(target)} test MAE`), "Fit (s)", "Warm p95 (ms)"]} rows={Object.entries({ persistence: benchmark.persistence, ...benchmark.models }).map(([key, s]) => ({
            name: modelNames[key] ?? label(key), cells: [...s.test_mae.map((value) => decimal(value)), decimal(s.fit_seconds, 3), decimal(s.single_row_warm_p95_ms, 4)], highlighted: key === benchmark.validation_selected,
          }))} />
          <p>Validation selected {modelNames[benchmark.validation_selected] ?? label(benchmark.validation_selected)}. Fused ridge ran at {decimal(benchmark.fused_ridge.single_row_warm_p95_ms * 1000, 1)} μs p95 on one prepared row.</p>
          <details className={styles.details}>
            <summary>Validation scores and dataset splits</summary>
            <DataTable title="Classical benchmark validation MAE" headers={["Forecaster", ...benchmark.targets.map((target) => targetNames[target] ?? label(target))]} rows={Object.entries({ persistence: benchmark.persistence, ...benchmark.models }).map(([key, s]) => ({
              name: modelNames[key] ?? label(key), cells: s.validation_mae.map((value) => decimal(value)), highlighted: key === benchmark.validation_selected,
            }))} />
            <DataTable title="Forecast dataset splits" headers={["Split", "Windows", "Dates", "First origin", "Last origin"]} rows={Object.entries(benchmark.splits).map(([key, s]) => ({
              name: label(key), cells: [count(s.rows), s.dates, s.first_origin, s.last_origin],
            }))} />
          </details>
        </div>
      ) : <p className={styles.empty}>The classical baseline report is unavailable.</p>}
    </section>
  );
}
