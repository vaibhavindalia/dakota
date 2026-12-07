import type { Metadata } from "next";
import Link from "next/link";
import { ArrowDownRight, ArrowLeft, Box, CircuitBoard } from "lucide-react";
import { ForecastAuditPanel, TrainingRuns } from "./forecast";
import { SurveillancePanel, TextPanel } from "./evaluation";
import { loadReports, sources } from "./reports";
import type { Query } from "./metrics";
import styles from "./training.module.css";

export const metadata: Metadata = {
  title: "Training Lab | Dakota",
  description: "Explore Dakota's model training and evaluation reports.",
};

const sections = [
  { id: "forecasts", label: "Forecast audit" },
  { id: "training-runs", label: "Training runs" },
  { id: "surveillance", label: "Surveillance" },
  { id: "text-eval", label: "Text evaluation" },
  { id: "reports", label: "Reports" },
];

export default async function TrainingPage({ searchParams }: {
  searchParams: Promise<Query>;
}) {
  const [query, reports] = await Promise.all([searchParams, loadReports()]);
  const count = Object.values(reports).filter(Boolean).length;

  return (
    <div className={styles.shell}>
      <header className={styles.masthead}>
        <div className={styles.brand}><CircuitBoard size={22} aria-hidden="true" /> Dakota <span>/ Research</span></div>
        <Link href="/" className={styles.back}><ArrowLeft size={14} aria-hidden="true" /> Workstation</Link>
      </header>

      <main className={styles.main}>
        <div className={styles.hero}>
          <div>
            <h1>Training{" "}<span>Lab.</span></h1>
            <p>Inspect the experiments, benchmarks, and decisions behind Dakota’s models.</p>
          </div>
          <div className={styles.heroStatus}>
            <Box size={20} aria-hidden="true" />
            <div><strong>Recorded experiments</strong><span>{count} of {Object.keys(sources).length} reports available</span></div>
          </div>
        </div>

        <nav className={styles.jump} aria-label="Training sections">
          {sections.map(({ id, label }) => <a href={`#${id}`} key={id}>{label}<ArrowDownRight size={13} aria-hidden="true" /></a>)}
        </nav>

        <ForecastAuditPanel audit={reports.audit} query={query} />
        <TrainingRuns benchmark={reports.benchmark} informer={reports.informer} />
        <SurveillancePanel report={reports.surveillance} query={query} />
        <TextPanel report={reports.text} query={query} />

        <section id="reports" className={styles.section} aria-labelledby="reports-title">
          <h2 id="reports-title">Source reports</h2>
          <ul className={styles.sourceList}>
            {Object.entries(sources).map(([key, file]) => (
              <li key={key}><code>{file}</code><span>{reports[key as keyof typeof sources] ? "Available" : "Unavailable"}</span></li>
            ))}
          </ul>
          {reports.quality ? (
            <details className={styles.details}>
              <summary>Dataset audit · {reports.quality.human_reviewed_records} of {reports.quality.total_records_audited} records human-reviewed</summary>
              <ul className={styles.sourceList}>
                {reports.quality.checks.map((check) => <li key={check.check}><div><strong>{check.check}</strong><p>{check.details}</p></div><span>{check.status}</span></li>)}
              </ul>
            </details>
          ) : null}
        </section>
        <footer className={styles.footer}>
          <span>Dakota Training Lab</span>
          <a href="https://github.com/a3ro-dev/reflex-2048/tree/master/dashboard">Design reference · Reflex 2048 ↗</a>
        </footer>
      </main>
    </div>
  );
}
