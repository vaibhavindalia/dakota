"use client";

import { useState } from "react";
import { API } from "@/lib/api";

export type RiskRingProps = {
  score: number;
  contributions?: Record<string, number>;
  contribution_labels?: Record<string, string>;
  weights?: Record<string, number>;
  reasons?: string[];
  ticker?: string;
  defaultExpanded?: boolean;
};

const DEFAULT_WEIGHTS: Record<string, number> = {
  coordination: 25,
  promoter: 25,
  market_footprint: 20,
  financial_integrity: 15,
  structure: 15,
};

const DEFAULT_LABELS: Record<string, string> = {
  coordination: "Coordination & Tip Signals",
  promoter: "Promoter & Shareholding Behaviour",
  market_footprint: "Market Footprint & Abnormal Volume",
  financial_integrity: "Financial Integrity Red Flags",
  structure: "Capital & Ownership Structure",
};

const GROUP_COLORS: Record<string, { bg: string; text: string; bar: string; border: string }> = {
  coordination: {
    bg: "bg-sky-500/15",
    text: "text-sky-300",
    bar: "bg-sky-400",
    border: "border-sky-400/30",
  },
  promoter: {
    bg: "bg-amber-500/15",
    text: "text-amber-300",
    bar: "bg-amber-400",
    border: "border-amber-400/30",
  },
  market_footprint: {
    bg: "bg-teal-500/15",
    text: "text-teal-300",
    bar: "bg-teal-400",
    border: "border-teal-400/30",
  },
  financial_integrity: {
    bg: "bg-rose-500/15",
    text: "text-rose-300",
    bar: "bg-rose-500",
    border: "border-rose-400/30",
  },
  structure: {
    bg: "bg-purple-500/15",
    text: "text-purple-300",
    bar: "bg-purple-400",
    border: "border-purple-400/30",
  },
  override: {
    bg: "bg-orange-500/15",
    text: "text-orange-300",
    bar: "bg-orange-500",
    border: "border-orange-400/30",
  },
};

export default function RiskRing({
  score,
  contributions,
  contribution_labels,
  weights,
  reasons = [],
  ticker,
  defaultExpanded = false,
}: RiskRingProps) {
  const [isExpanded, setIsExpanded] = useState(defaultExpanded);
  const [expansionRateCount, setExpansionRateCount] = useState(0);
  const [trustFeedback, setTrustFeedback] = useState<"helpful" | "unclear" | null>(null);
  const [trustError, setTrustError] = useState<string | null>(null);
  const [trustSubmitting, setTrustSubmitting] = useState(false);
  const [activeTooltip, setActiveTooltip] = useState<string | null>(null);

  const activeWeights = weights || DEFAULT_WEIGHTS;
  const activeLabels = contribution_labels || DEFAULT_LABELS;

  const hasVerifiedBreakdown = Boolean(contributions && Object.keys(contributions).length > 0);
  const resolvedContributions: Record<string, number> = hasVerifiedBreakdown ? contributions! : {};

  async function submitTrustFeedback(choice: "helpful" | "unclear") {
    setTrustSubmitting(true);
    setTrustError(null);
    try {
      const res = await fetch(`${API}/api/intelligence/feedback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answer_id: `risk_${ticker || "unknown"}`,
          query: `Risk breakdown clarity for ${ticker || "stock"} (score ${score})`,
          feedback_type: choice,
          notes: `score=${score}`,
        }),
      });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      setTrustFeedback(choice);
    } catch {
      setTrustError("Could not submit feedback while backend is offline.");
    } finally {
      setTrustSubmitting(false);
    }
  }

  const isHigh = score >= 70;
  const isElevated = score >= 40 && score < 70;

  const color = isHigh
    ? "text-red-400"
    : isElevated
    ? "text-amber-400"
    : "text-emerald-400";

  const ringBorder = isHigh
    ? "border-red-500/50"
    : isElevated
    ? "border-amber-500/50"
    : "border-emerald-500/50";

  const bgGradient = isHigh
    ? "border-red-500/30 bg-gradient-to-b from-red-950/30 via-[#0d0709] to-black"
    : isElevated
    ? "border-amber-500/30 bg-gradient-to-b from-amber-950/30 via-[#0d0b07] to-black"
    : "border-emerald-500/30 bg-gradient-to-b from-emerald-950/30 via-[#070d09] to-black";

  // Calculate sum of components vs regulatory/enforcement overrides
  const componentSum = Object.values(resolvedContributions).reduce((a, b) => a + b, 0);
  const overridePoints = Math.max(0, Math.round((score - componentSum) * 10) / 10);
  const safeBuffer = Math.max(0, Math.round((100 - score) * 10) / 10);

  function handleScoreClick() {
    const nextState = !isExpanded;
    setIsExpanded(nextState);
    if (nextState) {
      setExpansionRateCount((c) => c + 1);
    }
  }

  return (
    <div className={`w-full rounded-xl border p-5 sm:p-6 ${bgGradient}`}>
      {/* Top Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-3">
        <div className="flex items-center gap-2">
          <span className="text-xs font-mono font-semibold uppercase tracking-wider text-zinc-300">
            5-Factor Risk Score
          </span>
          {ticker && <span className="font-mono text-xs font-semibold text-white">({ticker})</span>}
        </div>

        <button
          type="button"
          onClick={handleScoreClick}
          className="rounded-md border border-white/15 bg-white/[0.04] px-2.5 py-1 text-xs font-mono text-sky-300 transition hover:border-sky-400/50 hover:bg-sky-500/10"
        >
          {isExpanded ? "Hide breakdown" : "Show breakdown"}
        </button>
      </div>

      {/* Main Score Center Stage */}
      <div className="mt-5 flex flex-col items-center justify-center text-center">
        <button
          type="button"
          onClick={handleScoreClick}
          title="Toggle 5-factor risk contribution breakdown"
          className={`flex h-32 w-32 cursor-pointer flex-col items-center justify-center rounded-full border-4 ${ringBorder} bg-black/60 transition hover:border-sky-400/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400`}
        >
          <div className={`text-4xl font-bold font-mono tabular-nums tracking-tight ${color}`}>
            {score}
          </div>
          <div className="text-[11px] font-mono text-zinc-500">/ 100</div>
        </button>

        {/* Band Verdict Text */}
        <div className="mt-4">
          <p className={`text-base font-semibold tracking-tight ${color}`}>
            {isHigh
              ? "High Risk — Elevated Manipulation Indicators"
              : isElevated
              ? "Elevated Risk — Unusual Market Signals"
              : "Low Risk — Normal Profile"}
          </p>
        </div>
      </div>

      {/* EXPANDED CONTRIBUTION BREAKDOWN (Opens on click) */}
      {isExpanded && (
        <div className="mt-6 pt-5 border-t border-white/[0.08] space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h4 className="text-sm font-semibold text-white flex items-center gap-2">
              <span>Factor Breakdown</span>
              <span className="rounded bg-white/[0.06] border border-white/10 text-zinc-200 text-xs px-2 py-0.5 font-mono tabular-nums">
                {score} / 100
              </span>
            </h4>
          </div>

          {/* 1. HORIZONTAL MULTI-SEGMENT STACKED BAR */}
          <div>
            <div className="flex items-center justify-between text-xs font-semibold text-zinc-400 mb-2">
              <span>Horizontal Contribution Spectrum (0 to 100):</span>
              <span className="font-mono text-zinc-300">{score}% Risk Load</span>
            </div>

            {/* Continuous Horizontal Bar */}
            <div className="h-4 w-full rounded-full bg-zinc-900 border border-white/10 overflow-hidden flex shadow-inner">
              {Object.entries(resolvedContributions).map(([key, pts]) => {
                const widthPct = Math.max(0, Math.min(pts, 100));
                if (widthPct <= 0) return null;
                const styling = GROUP_COLORS[key] || GROUP_COLORS.coordination;

                return (
                  <div
                    key={key}
                    style={{ width: `${widthPct}%` }}
                    className={`${styling.bar} h-full relative cursor-pointer hover:brightness-125 transition-all`}
                    onMouseEnter={() => setActiveTooltip(key)}
                    onMouseLeave={() => setActiveTooltip(null)}
                    title={`${activeLabels[key] || key}: ${pts} pts (Weight: ${activeWeights[key]}%)`}
                  />
                );
              })}

              {/* Regulatory Override Segment (if score elevated beyond component sum) */}
              {overridePoints > 0 && (
                <div
                  style={{ width: `${overridePoints}%` }}
                  className="bg-orange-500 h-full relative cursor-pointer hover:brightness-125 transition-all"
                  onMouseEnter={() => setActiveTooltip("override")}
                  onMouseLeave={() => setActiveTooltip(null)}
                  title={`Enforcement Override: +${overridePoints} pts (Guaranteed High Risk by SEBI Order)`}
                />
              )}

              {/* Safe Buffer Segment */}
              {safeBuffer > 0 && (
                <div
                  style={{ width: `${safeBuffer}%` }}
                  className="bg-zinc-800/80 h-full"
                  title={`Clear Margin: ${safeBuffer} pts (Unused Risk Capacity)`}
                />
              )}
            </div>

            {/* Bar Legend */}
            <div className="mt-2.5 flex flex-wrap items-center gap-3 text-[11px] text-zinc-400">
              {Object.entries(resolvedContributions).map(([key, pts]) => {
                const styling = GROUP_COLORS[key] || GROUP_COLORS.coordination;
                return (
                  <div key={key} className="flex items-center gap-1.5">
                    <span className={`h-2.5 w-2.5 rounded-sm ${styling.bar}`} />
                    <span className="text-zinc-300 font-medium">{key.replace("_", " ")}</span>
                    <span className="font-mono text-zinc-400">({pts} pts)</span>
                  </div>
                );
              })}
              {overridePoints > 0 && (
                <div className="flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-sm bg-orange-500" />
                  <span className="text-orange-300 font-medium">Regulatory Override</span>
                  <span className="font-mono text-orange-400">(+{overridePoints} pts)</span>
                </div>
              )}
            </div>
          </div>

          {/* 2. DETAILED PER-COMPONENT HORIZONTAL PROGRESS BARS WITH WEIGHTS */}
          <div className="space-y-3.5 pt-2">
            <div className="text-xs font-bold uppercase tracking-wider text-zinc-400">
              Pillar Weight & Component Breakdown
            </div>

            {!hasVerifiedBreakdown ? (
              <div className="rounded-2xl border border-amber-500/20 bg-amber-500/[0.04] p-4 text-xs text-amber-200/80">
                Detailed per-pillar contribution breakdown is unavailable for this cached assessment. Trigger a fresh assessment to compute exact component scores.
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {Object.entries(DEFAULT_WEIGHTS).map(([key, weight]) => {
                  const pts = resolvedContributions[key] ?? 0.0;
                  const ratioPct = Math.min(100, Math.round((pts / (weight || 1)) * 100));
                  const styling = GROUP_COLORS[key] || GROUP_COLORS.coordination;
                  const label = activeLabels[key] || DEFAULT_LABELS[key] || key;

                  return (
                    <div
                      key={key}
                      className={`rounded-2xl border p-4 transition ${
                        pts > 0 ? "border-white/10 bg-white/[0.02]" : "border-white/5 bg-black/40 opacity-70"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="text-xs font-bold text-white truncate">{label}</div>
                          <div className="flex items-center gap-2 mt-0.5">
                            <span className="rounded bg-white/5 border border-white/10 px-1.5 py-0.2 text-[10px] font-mono text-zinc-400">
                              Model Weight: {weight}%
                            </span>
                            <span className="text-[11px] text-zinc-500">
                              {pts === 0 ? "Clean / No Signals" : `${ratioPct}% of max weight`}
                            </span>
                          </div>
                        </div>

                        <div className="text-right shrink-0">
                          <span className={`text-sm font-extrabold font-mono ${pts > 0 ? styling.text : "text-zinc-500"}`}>
                            {pts.toFixed(1)}
                          </span>
                          <span className="text-xs text-zinc-500"> / {weight} pts</span>
                        </div>
                      </div>

                      {/* Horizontal Component Progress Bar */}
                      <div className="mt-2.5 h-2 w-full rounded-full bg-zinc-800 overflow-hidden">
                        <div
                          style={{ width: `${ratioPct}%` }}
                          className={`h-full rounded-full transition-all duration-500 ${styling.bar}`}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* 3. REASONS & REGULATORY OVERRIDE ARGUMENTS */}
          {reasons && reasons.length > 0 && (
            <div className="rounded-2xl border border-white/10 bg-black/50 p-4 space-y-2">
              <div className="text-xs font-bold uppercase tracking-wider text-zinc-400 flex items-center gap-2">
                <span>Documented Evidence Underlying Score</span>
                <span className="text-[10px] text-zinc-500 font-mono">({reasons.length} flags)</span>
              </div>
              <ul className="space-y-1.5 text-xs text-zinc-300">
                {reasons.slice(0, 4).map((r, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <span className="text-amber-400 shrink-0 mt-0.5">▸</span>
                    <span>{r}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* 4. ASSESSMENT CLARITY FEEDBACK */}
          <div className="rounded-2xl border border-sky-500/20 bg-sky-950/20 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
            <div>
              <div className="font-semibold text-sky-200">
                Explanation Clarity Feedback
              </div>
              <div className="text-[11px] text-sky-300/70">
                Does this contribution breakdown clearly explain the {score} score?
              </div>
              {trustError && (
                <div className="mt-1 text-[11px] text-amber-300">{trustError}</div>
              )}
            </div>

            <div className="flex items-center gap-2 shrink-0">
              {trustFeedback === null ? (
                <>
                  <button
                    disabled={trustSubmitting}
                    onClick={() => submitTrustFeedback("helpful")}
                    className="rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-3 py-1 font-semibold text-emerald-300 hover:bg-emerald-500/30 disabled:opacity-50 transition"
                  >
                    👍 Clear & Trustworthy
                  </button>
                  <button
                    disabled={trustSubmitting}
                    onClick={() => submitTrustFeedback("unclear")}
                    className="rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1 font-semibold text-zinc-300 hover:bg-zinc-700 disabled:opacity-50 transition"
                  >
                    🤔 Need more data
                  </button>
                </>
              ) : (
                <span className="font-semibold text-emerald-300 flex items-center gap-1.5">
                  <span>✓</span> Feedback saved ({trustFeedback})
                </span>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
