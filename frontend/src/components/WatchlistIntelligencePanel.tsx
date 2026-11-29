"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  ExternalLink,
  Newspaper,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { API } from "@/lib/api";

type WatchlistAlert = {
  alert_id: string;
  ticker: string;
  title: string;
  message: string;
  severity: string;
  status: string;
  trigger_value?: number | null;
  threshold_value?: number | null;
  data_freshness?: string;
  created_at: string;
};

type WatchlistNewsItem = {
  headline: string;
  source: string;
  published_at?: string | null;
  link?: string | null;
};

type WatchlistEvent = {
  ticker: string;
  source: string;
  timestamp?: string | null;
  data_freshness: string;
  event_type: string;
  title: string;
  summary: string;
};

type WatchlistIntelItem = {
  ticker: string;
  name?: string | null;
  exchange?: string | null;
  score?: number | null;
  band?: string | null;
  score_change?: number | null;
  change_reason?: string | null;
  latest_price?: number | null;
  change_pct?: number | null;
  data_freshness?: string | null;
  market_data_as_of?: string | null;
  target_price?: number | null;
  alert_above?: number | null;
  alert_below?: number | null;
  above_triggered?: boolean;
  below_triggered?: boolean;
  notes?: string;
  active_alert_count?: number;
  news_status?: string;
  news?: WatchlistNewsItem[];
  target_proximity?: {
    target_distance_pct?: number | null;
    alert_above_distance_pct?: number | null;
    alert_below_distance_pct?: number | null;
    approaching?: boolean;
  };
};

type WatchlistIntelResponse = {
  count: number;
  items: WatchlistIntelItem[];
  events: WatchlistEvent[];
  alerts: WatchlistAlert[];
  freshness_summary?: {
    fresh: number;
    cached: number;
    stale: number;
    unavailable: number;
  };
  as_of?: string;
};

interface Props {
  onWatchlistUpdated?: () => void;
  refreshKey?: number;
}

function formatInr(val?: number | null): string {
  if (val === null || val === undefined) return "—";
  return `₹${val.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function freshnessPillClass(freshness?: string | null): string {
  const f = (freshness || "cached").toLowerCase();
  if (f === "fresh" || f === "live_rss" || f === "verified_archive") {
    return "border-emerald-500/30 bg-emerald-500/10 text-emerald-300";
  }
  if (f === "stale") {
    return "border-amber-500/30 bg-amber-500/10 text-amber-300";
  }
  if (f === "unavailable" || f === "missing") {
    return "border-rose-500/30 bg-rose-500/10 text-rose-300";
  }
  return "border-sky-500/30 bg-sky-500/10 text-sky-300";
}

export default function WatchlistIntelligencePanel({ onWatchlistUpdated, refreshKey = 0 }: Props) {
  const [data, setData] = useState<WatchlistIntelResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [evaluating, setEvaluating] = useState(false);
  const [evalNotice, setEvalNotice] = useState("");
  const [editingTicker, setEditingTicker] = useState<string | null>(null);
  const [formTarget, setFormTarget] = useState("");
  const [formAbove, setFormAbove] = useState("");
  const [formBelow, setFormBelow] = useState("");
  const [formNotes, setFormNotes] = useState("");
  const [saving, setSaving] = useState(false);

  const refreshIntelligence = useCallback(async (signal?: AbortSignal) => {
    try {
      const res = await fetch(`${API}/api/watchlist/intelligence`, {
        cache: "no-store",
        signal,
      });
      const json = await res.json();
      if (!res.ok) {
        throw new Error(json?.detail || "Could not load watchlist intelligence.");
      }
      if (!signal?.aborted) {
        setData(json);
        setError("");
      }
    } catch (err) {
      if (err instanceof Error && err.name === "AbortError") return;
      if (!signal?.aborted) {
        setError(err instanceof Error ? err.message : "Could not load watchlist intelligence.");
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    async function loadOnEffect() {
      try {
        const res = await fetch(`${API}/api/watchlist/intelligence`, {
          cache: "no-store",
          signal: controller.signal,
        });
        const json = await res.json();
        if (!res.ok) {
          throw new Error(json?.detail || "Could not load watchlist intelligence.");
        }
        if (!controller.signal.aborted) {
          setData(json);
          setError("");
        }
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Could not load watchlist intelligence.");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void loadOnEffect();
    return () => controller.abort();
  }, [refreshKey]);

  async function handleEvaluateNow() {
    if (evaluating) return;
    setEvaluating(true);
    setEvalNotice("");
    setError("");
    try {
      const res = await fetch(`${API}/api/watchlist/evaluate`, { method: "POST" });
      const json = await res.json();
      if (!res.ok) {
        throw new Error(json?.detail || "Watchlist alert evaluation failed.");
      }
      const n = Number(json.alerts_generated || 0);
      setEvalNotice(
        n > 0
          ? `Triggered ${n} new price crossing alert(s).`
          : "Evaluated all targets: no new price crossings detected."
      );
      await refreshIntelligence();
      onWatchlistUpdated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Watchlist evaluation failed.");
    } finally {
      setEvaluating(false);
    }
  }

  async function handleAcknowledge(alertId: string) {
    try {
      const res = await fetch(`${API}/api/alerts/${encodeURIComponent(alertId)}/acknowledge`, {
        method: "POST",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body?.detail || "Failed acknowledging alert.");
      }
      await refreshIntelligence();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed acknowledging alert.");
    }
  }

  function startEdit(item: WatchlistIntelItem) {
    if (editingTicker === item.ticker) {
      setEditingTicker(null);
      return;
    }
    setEditingTicker(item.ticker);
    setFormTarget(item.target_price != null ? String(item.target_price) : "");
    setFormAbove(item.alert_above != null ? String(item.alert_above) : "");
    setFormBelow(item.alert_below != null ? String(item.alert_below) : "");
    setFormNotes(item.notes || "");
  }

  async function saveTargets(ticker: string, e: React.FormEvent) {
    e.preventDefault();
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      const parseOpt = (raw: string): number | null => {
        const trimmed = raw.trim();
        if (!trimmed) return null;
        const n = Number(trimmed);
        if (!Number.isFinite(n) || n <= 0) {
          throw new Error("Price targets must be positive numbers.");
        }
        return n;
      };

      const payload = {
        ticker,
        target_price: parseOpt(formTarget),
        alert_above: parseOpt(formAbove),
        alert_below: parseOpt(formBelow),
        notes: formNotes.trim(),
      };

      const res = await fetch(`${API}/api/watchlist`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const json = await res.json();
      if (!res.ok) {
        throw new Error(json?.detail || "Could not save watchlist targets.");
      }
      setEditingTicker(null);
      setEvalNotice(`Saved price targets for ${ticker}.`);
      await refreshIntelligence();
      onWatchlistUpdated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save watchlist targets.");
    } finally {
      setSaving(false);
    }
  }

  const items = data?.items ?? [];
  const alerts = data?.alerts ?? [];
  const events = data?.events ?? [];
  const fresh = data?.freshness_summary;

  return (
    <section
      aria-label="Watchlist Intelligence & Price Alerts"
      className="mb-6 rounded-2xl border border-white/[0.08] bg-[#0a0e17] p-5 shadow-xl space-y-5"
    >
      {/* Top Bar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b border-white/[0.08] pb-4">
        <div>
          <div className="flex items-center gap-2">
            <Bell className="w-4 h-4 text-amber-400" />
            <h2 className="text-sm font-mono font-bold uppercase tracking-wider text-white">
              Watchlist Intelligence &amp; Target Alerts
            </h2>
            <span className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[10px] font-mono text-slate-300 tabular-nums">
              {items.length} Tracked
            </span>
          </div>
          {fresh && (
            <p className="mt-1 text-[11px] font-mono text-slate-400 tabular-nums">
              Data Freshness: {fresh.fresh} fresh · {fresh.cached} cached · {fresh.stale} stale · {fresh.unavailable} unavailable
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleEvaluateNow}
            disabled={evaluating || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-mono font-semibold text-amber-300 hover:bg-amber-500/20 disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${evaluating ? "animate-spin" : ""}`} />
            <span>{evaluating ? "Evaluating..." : "Check alerts now"}</span>
          </button>

          <Link
            href="/intelligence?tab=copilot&q=Summarize+the+most+important+news+and+risk+changes+affecting+my+watchlist."
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-xs font-mono font-semibold text-cyan-300 hover:bg-cyan-500/20 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
          >
            <Sparkles className="w-3.5 h-3.5" />
            <span>Ask AI Copilot</span>
          </Link>
        </div>
      </div>

      {/* Notices & Errors */}
      {error && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300 flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
          <span>{error}</span>
        </div>
      )}
      {evalNotice && (
        <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
          <span>{evalNotice}</span>
        </div>
      )}

      {loading && !data ? (
        <div className="py-8 text-center text-xs font-mono text-slate-400">
          Loading watchlist targets, alert history, and event intelligence...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-6 text-center text-xs text-slate-400">
          Your watchlist is empty. Star any equity in the screener below to track target prices, crossing alerts, risk shifts, and news.
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
          {/* Column 1-2: Tracked Equities & Price Targets */}
          <div className="lg:col-span-2 space-y-3">
            {items.map((item) => {
              const isEditing = editingTicker === item.ticker;
              const prox = item.target_proximity;
              const scChg = item.score_change;

              return (
                <div
                  key={item.ticker}
                  className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-4 space-y-3"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          href={`/stocks/${item.ticker}`}
                          className="font-mono text-sm font-bold text-white hover:text-cyan-300 inline-flex items-center gap-1"
                        >
                          <span>{item.ticker}</span>
                          <ExternalLink className="w-3 h-3 text-slate-500" />
                        </Link>
                        <span className="text-xs text-slate-400">{item.name}</span>
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-mono ${freshnessPillClass(
                            item.data_freshness
                          )}`}
                        >
                          {(item.data_freshness || "cached").toUpperCase()}
                        </span>
                        {prox?.approaching && (
                          <span className="rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-mono text-amber-300">
                            Approaching Target
                          </span>
                        )}
                      </div>

                      <div className="mt-1.5 flex flex-wrap items-center gap-3 font-mono text-xs tabular-nums">
                        <span className="font-bold text-white">{formatInr(item.latest_price)}</span>
                        {item.change_pct != null && (
                          <span
                            className={`inline-flex items-center gap-0.5 font-semibold ${
                              item.change_pct >= 0 ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {item.change_pct >= 0 ? (
                              <TrendingUp className="w-3 h-3" />
                            ) : (
                              <TrendingDown className="w-3 h-3" />
                            )}
                            {item.change_pct > 0 ? "+" : ""}
                            {item.change_pct.toFixed(2)}%
                          </span>
                        )}
                        <span className="text-slate-400">
                          Risk:{" "}
                          <strong className="text-white">
                            {item.score != null ? `${item.score}/100` : "—"}
                          </strong>{" "}
                          ({item.band || "Pending"})
                        </span>
                        {scChg != null && scChg !== 0 && (
                          <span
                            className={`text-[11px] font-semibold ${
                              scChg > 0 ? "text-rose-400" : "text-emerald-400"
                            }`}
                          >
                            {scChg > 0 ? `+${scChg.toFixed(1)}` : scChg.toFixed(1)} pts
                          </span>
                        )}
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() => startEdit(item)}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] font-mono text-slate-300 hover:border-cyan-400/40 hover:text-white transition"
                    >
                      <SlidersHorizontal className="w-3 h-3" />
                      <span>{isEditing ? "Close" : "Set targets"}</span>
                    </button>
                  </div>

                  {/* Configured Target / Alert Summary */}
                  <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono tabular-nums">
                    <span className="rounded bg-black/40 border border-white/[0.06] px-2 py-1 text-slate-300">
                      Research Target: <strong className="text-white">{formatInr(item.target_price)}</strong>
                      {prox?.target_distance_pct != null && (
                        <span className="text-slate-400 ml-1">
                          ({prox.target_distance_pct > 0 ? "+" : ""}
                          {prox.target_distance_pct}%)
                        </span>
                      )}
                    </span>

                    <span
                      className={`rounded border px-2 py-1 ${
                        item.above_triggered
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-white/[0.06] bg-black/40 text-slate-300"
                      }`}
                    >
                      Alert Above: <strong>{formatInr(item.alert_above)}</strong>
                      {item.alert_above != null && (
                        <span className="ml-1 text-[10px]">
                          [{item.above_triggered ? "TRIGGERED" : "ARMED"}]
                        </span>
                      )}
                    </span>

                    <span
                      className={`rounded border px-2 py-1 ${
                        item.below_triggered
                          ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                          : "border-white/[0.06] bg-black/40 text-slate-300"
                      }`}
                    >
                      Alert Below: <strong>{formatInr(item.alert_below)}</strong>
                      {item.alert_below != null && (
                        <span className="ml-1 text-[10px]">
                          [{item.below_triggered ? "TRIGGERED" : "ARMED"}]
                        </span>
                      )}
                    </span>
                  </div>

                  {/* News Snippet or Explicit Availability State */}
                  <div className="text-[11px] text-slate-400 flex items-start gap-2 pt-1 border-t border-white/[0.04]">
                    <Newspaper className="w-3.5 h-3.5 text-slate-500 shrink-0 mt-0.5" />
                    {item.news && item.news.length > 0 ? (
                      <div className="space-y-0.5">
                        {item.news.slice(0, 2).map((n, idx) => (
                          <div key={idx} className="text-slate-300">
                            {n.headline}{" "}
                            <span className="text-slate-500">({n.source})</span>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <span>
                        {item.news_status === "unavailable"
                          ? "News feed unavailable right now."
                          : "No recent company headlines retrieved."}
                      </span>
                    )}
                  </div>

                  {/* Inline Target Editor */}
                  {isEditing && (
                    <form
                      onSubmit={(e) => saveTargets(item.ticker, e)}
                      className="pt-3 border-t border-white/[0.08] grid grid-cols-1 sm:grid-cols-4 gap-2.5 font-mono text-xs"
                    >
                      <div>
                        <label className="block text-[10px] text-slate-400 mb-1">
                          Target Price (₹)
                        </label>
                        <input
                          type="number"
                          step="any"
                          min="0.01"
                          value={formTarget}
                          onChange={(e) => setFormTarget(e.target.value)}
                          placeholder="e.g. 4200"
                          className="w-full rounded-lg border border-white/10 bg-black/50 px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] text-slate-400 mb-1">
                          Alert Above (₹)
                        </label>
                        <input
                          type="number"
                          step="any"
                          min="0.01"
                          value={formAbove}
                          onChange={(e) => setFormAbove(e.target.value)}
                          placeholder="Crosses above"
                          className="w-full rounded-lg border border-white/10 bg-black/50 px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] text-slate-400 mb-1">
                          Alert Below (₹)
                        </label>
                        <input
                          type="number"
                          step="any"
                          min="0.01"
                          value={formBelow}
                          onChange={(e) => setFormBelow(e.target.value)}
                          placeholder="Falls below"
                          className="w-full rounded-lg border border-white/10 bg-black/50 px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div className="flex items-end gap-2">
                        <button
                          type="submit"
                          disabled={saving}
                          className="w-full rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-bold text-black hover:bg-cyan-400 disabled:opacity-50 transition"
                        >
                          {saving ? "Saving..." : "Save targets"}
                        </button>
                      </div>
                      <div className="sm:col-span-4">
                        <input
                          type="text"
                          value={formNotes}
                          onChange={(e) => setFormNotes(e.target.value)}
                          placeholder="Research thesis / alert note (optional)"
                          maxLength={500}
                          className="w-full rounded-lg border border-white/10 bg-black/50 px-2.5 py-1.5 text-xs text-slate-200 outline-none focus:border-cyan-400"
                        />
                      </div>
                    </form>
                  )}
                </div>
              );
            })}
          </div>

          {/* Column 3: Alert History & Event Stream */}
          <div className="space-y-4">
            {/* Triggered Alerts */}
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-white">
                  Alert History
                </h3>
                <span className="text-[10px] font-mono text-slate-400 tabular-nums">
                  {alerts.length} Total
                </span>
              </div>

              {alerts.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No watchlist alerts triggered yet. Configure Alert Above/Below targets to arm monitoring.
                </p>
              ) : (
                <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                  {alerts.slice(0, 8).map((a) => (
                    <div
                      key={a.alert_id}
                      className="rounded-lg border border-white/[0.06] bg-black/40 p-2.5 text-xs space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono">
                        <span className="font-bold text-white">{a.title}</span>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] uppercase ${
                            a.status === "active"
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-white/[0.06] text-slate-400"
                          }`}
                        >
                          {a.status}
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-400 leading-snug">{a.message}</p>
                      <div className="flex items-center justify-between pt-1 text-[10px] font-mono text-slate-500">
                        <span>{a.created_at.slice(0, 19).replace("T", " ")} UTC</span>
                        {a.status === "active" && (
                          <button
                            type="button"
                            onClick={() => handleAcknowledge(a.alert_id)}
                            className="text-cyan-400 hover:text-cyan-300 font-semibold"
                          >
                            Acknowledge
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Event Intelligence Feed */}
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-white">
                  Event Intelligence
                </h3>
                <span className="text-[10px] font-mono text-slate-400 tabular-nums">
                  {events.length} Events
                </span>
              </div>

              {events.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No major price moves, risk changes, or news events recorded for tracked equities.
                </p>
              ) : (
                <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                  {events.slice(0, 8).map((ev, idx) => (
                    <div
                      key={`${ev.ticker}-${ev.event_type}-${idx}`}
                      className="rounded-lg border border-white/[0.06] bg-black/40 p-2.5 text-xs space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono">
                        <span className="font-bold text-cyan-300">{ev.ticker}</span>
                        <span className="text-[10px] uppercase text-slate-500">
                          {ev.event_type.replace("_", " ")}
                        </span>
                      </div>
                      <div className="text-[11px] font-medium text-white">{ev.title}</div>
                      <div className="text-[10px] font-mono text-slate-500">
                        {ev.source} · {ev.data_freshness}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
