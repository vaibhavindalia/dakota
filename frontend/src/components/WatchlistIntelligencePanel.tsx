"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  Bell,
  Check,
  CheckCircle2,
  ExternalLink,
  Newspaper,
  Pause,
  Play,
  RefreshCw,
  Send,
  Settings,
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

type MonitoringStatus = {
  status: string;
  scheduler_running: boolean;
  monitoring_enabled: boolean;
  monitor_interval_seconds: number;
  is_market_open: boolean;
  market_session: string;
  last_run_at?: string | null;
  last_duration_ms?: number;
  run_count?: number;
  events_detected_total?: number;
  unreviewed_events?: number;
  last_error?: string | null;
  telegram?: {
    enabled: boolean;
    configured: boolean;
    has_bot_token: boolean;
    has_alert_chat_id: boolean;
    chat_id_masked?: string | null;
    status: string;
  };
};

type NotificationPreferences = {
  owner_id?: string;
  monitoring_enabled: boolean;
  monitor_interval_seconds: number;
  in_app_enabled: boolean;
  telegram_enabled: boolean;
  min_severity: "info" | "warning" | "critical";
  notify_price_targets: boolean;
  notify_price_moves: boolean;
  notify_volume_spikes: boolean;
  notify_risk_changes: boolean;
  notify_news_events: boolean;
  price_move_threshold_pct: number;
  volume_spike_multiplier: number;
  cooldown_seconds: number;
  last_visited_at?: string | null;
  last_monitor_run_at?: string | null;
};

type MonitoringEvent = {
  event_id: string;
  ticker: string;
  event_type: string;
  severity: string;
  title: string;
  explanation: string;
  previous_value?: string | null;
  current_value?: string | null;
  source: string;
  observation_timestamp?: string | null;
  detected_at: string;
  data_freshness: string;
  reviewed: boolean;
  reviewed_at?: string | null;
};

type NotificationDelivery = {
  delivery_id: number;
  alert_id: string;
  channel: string;
  status: string;
  attempt_timestamp: string;
  payload?: string | null;
  response_or_error?: string | null;
  ticker?: string | null;
  event_id?: string | null;
  event_type?: string | null;
  attempt_count: number;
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
  monitoring_status?: MonitoringStatus;
  preferences?: NotificationPreferences;
  monitoring_events?: MonitoringEvent[];
  notifications?: NotificationDelivery[];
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

function severityPillClass(severity?: string | null): string {
  const s = (severity || "info").toLowerCase();
  if (s === "critical") {
    return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  }
  if (s === "warning") {
    return "border-amber-500/40 bg-amber-500/15 text-amber-300";
  }
  return "border-cyan-500/30 bg-cyan-500/10 text-cyan-300";
}

function defaultPrefs(): NotificationPreferences {
  return {
    monitoring_enabled: true,
    monitor_interval_seconds: 300,
    in_app_enabled: true,
    telegram_enabled: false,
    min_severity: "info",
    notify_price_targets: true,
    notify_price_moves: true,
    notify_volume_spikes: true,
    notify_risk_changes: true,
    notify_news_events: true,
    price_move_threshold_pct: 3.0,
    volume_spike_multiplier: 2.0,
    cooldown_seconds: 1800,
  };
}

export default function WatchlistIntelligencePanel({ onWatchlistUpdated, refreshKey = 0 }: Props) {
  const [data, setData] = useState<WatchlistIntelResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [evaluating, setEvaluating] = useState(false);
  const [runningMonitor, setRunningMonitor] = useState(false);
  const [evalNotice, setEvalNotice] = useState("");
  const [editingTicker, setEditingTicker] = useState<string | null>(null);
  const [formTarget, setFormTarget] = useState("");
  const [formAbove, setFormAbove] = useState("");
  const [formBelow, setFormBelow] = useState("");
  const [formNotes, setFormNotes] = useState("");
  const [saving, setSaving] = useState(false);
  const [prefsOpen, setPrefsOpen] = useState(false);
  const [prefsDraft, setPrefsDraft] = useState<NotificationPreferences>(defaultPrefs);
  const [savingPrefs, setSavingPrefs] = useState(false);
  const [reviewingId, setReviewingId] = useState<string | null>(null);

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

  async function handleRunMonitor() {
    if (runningMonitor) return;
    setRunningMonitor(true);
    setEvalNotice("");
    setError("");
    try {
      const res = await fetch(`${API}/api/watchlist/monitor/run`, { method: "POST" });
      const json = await res.json();
      if (!res.ok) {
        throw new Error(json?.detail || "Watchlist monitoring cycle failed.");
      }
      const evCount = Number(json.events_detected || 0);
      const notifCount = Number(json.notifications_dispatched || 0);
      setEvalNotice(
        evCount > 0
          ? `Monitoring cycle detected ${evCount} event(s) and processed ${notifCount} notification(s).`
          : "Monitoring cycle completed: no new material changes detected."
      );
      await refreshIntelligence();
      onWatchlistUpdated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Watchlist monitoring cycle failed.");
    } finally {
      setRunningMonitor(false);
    }
  }

  function handleTogglePrefsDrawer() {
    if (!prefsOpen) {
      const p = data?.preferences;
      setPrefsDraft({
        ...defaultPrefs(),
        ...(p || {}),
        min_severity: (p?.min_severity || "info") as "info" | "warning" | "critical",
      });
    }
    setPrefsOpen((prev) => !prev);
  }

  async function handleToggleMonitoringEnabled() {
    if (savingPrefs) return;
    const current = data?.preferences?.monitoring_enabled ?? data?.monitoring_status?.monitoring_enabled ?? true;
    setSavingPrefs(true);
    setError("");
    setEvalNotice("");
    try {
      const res = await fetch(`${API}/api/watchlist/preferences`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ monitoring_enabled: !current }),
      });
      const json = await res.json();
      if (!res.ok) {
        throw new Error(json?.detail || "Could not update monitoring toggle.");
      }
      setEvalNotice(!current ? "Watchlist background monitoring enabled." : "Watchlist background monitoring paused.");
      await refreshIntelligence();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update monitoring toggle.");
    } finally {
      setSavingPrefs(false);
    }
  }

  async function handleSavePreferences(e: React.FormEvent) {
    e.preventDefault();
    if (savingPrefs) return;
    setSavingPrefs(true);
    setError("");
    setEvalNotice("");
    try {
      if (prefsDraft.monitor_interval_seconds < 60) {
        throw new Error("Monitoring interval must be at least 60 seconds.");
      }
      if (prefsDraft.price_move_threshold_pct <= 0) {
        throw new Error("Price move threshold must be positive.");
      }
      if (prefsDraft.volume_spike_multiplier < 1.1) {
        throw new Error("Volume spike multiplier must be at least 1.1x.");
      }
      const res = await fetch(`${API}/api/watchlist/preferences`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          monitoring_enabled: prefsDraft.monitoring_enabled,
          monitor_interval_seconds: Number(prefsDraft.monitor_interval_seconds),
          in_app_enabled: prefsDraft.in_app_enabled,
          telegram_enabled: prefsDraft.telegram_enabled,
          min_severity: prefsDraft.min_severity,
          notify_price_targets: prefsDraft.notify_price_targets,
          notify_price_moves: prefsDraft.notify_price_moves,
          notify_volume_spikes: prefsDraft.notify_volume_spikes,
          notify_risk_changes: prefsDraft.notify_risk_changes,
          notify_news_events: prefsDraft.notify_news_events,
          price_move_threshold_pct: Number(prefsDraft.price_move_threshold_pct),
          volume_spike_multiplier: Number(prefsDraft.volume_spike_multiplier),
          cooldown_seconds: Number(prefsDraft.cooldown_seconds),
        }),
      });
      const json = await res.json();
      if (!res.ok) {
        throw new Error(json?.detail || "Could not save notification preferences.");
      }
      setPrefsOpen(false);
      setEvalNotice("Saved watchlist monitoring & notification preferences.");
      await refreshIntelligence();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save notification preferences.");
    } finally {
      setSavingPrefs(false);
    }
  }

  async function handleReviewEvent(eventId: string) {
    if (reviewingId) return;
    setReviewingId(eventId);
    setError("");
    try {
      const res = await fetch(
        `${API}/api/watchlist/events/${encodeURIComponent(eventId)}/review`,
        { method: "POST" }
      );
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body?.detail || "Could not mark event reviewed.");
      }
      await refreshIntelligence();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not mark event reviewed.");
    } finally {
      setReviewingId(null);
    }
  }

  async function handleReviewAllEvents() {
    if (reviewingId) return;
    setReviewingId("__all__");
    setError("");
    try {
      const res = await fetch(`${API}/api/watchlist/events/review-all`, { method: "POST" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body?.detail || "Could not mark all events reviewed.");
      }
      setEvalNotice("Marked all watchlist monitoring events as reviewed.");
      await refreshIntelligence();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not mark all events reviewed.");
    } finally {
      setReviewingId(null);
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
  const monitoringEvents = data?.monitoring_events ?? [];
  const notifications = data?.notifications ?? [];
  const monitorStatus = data?.monitoring_status;
  const prefs = data?.preferences;
  const fresh = data?.freshness_summary;
  const monitoringEnabled = prefs?.monitoring_enabled ?? monitorStatus?.monitoring_enabled ?? true;
  const unreviewedCount =
    monitorStatus?.unreviewed_events ?? monitoringEvents.filter((ev) => !ev.reviewed).length;
  const telegramStatus = monitorStatus?.telegram?.status || "disabled";

  return (
    <section
      aria-label="Watchlist Intelligence & Price Alerts"
      className="mb-6 rounded-2xl border border-white/[0.08] bg-[#0a0e17] p-5 shadow-xl space-y-5"
    >
      {/* Top Bar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b border-white/[0.08] pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Bell className="w-4 h-4 text-amber-400" />
            <h2 className="text-sm font-mono font-bold uppercase tracking-wider text-white">
              Watchlist Intelligence &amp; Event Monitor
            </h2>
            <span className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[10px] font-mono text-slate-300 tabular-nums">
              {items.length} Tracked
            </span>
            {unreviewedCount > 0 && (
              <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-mono font-semibold text-amber-300 tabular-nums">
                {unreviewedCount} Unreviewed
              </span>
            )}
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
            onClick={handleRunMonitor}
            disabled={runningMonitor || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-mono font-semibold text-emerald-300 hover:bg-emerald-500/20 disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400"
          >
            <Activity className={`w-3.5 h-3.5 ${runningMonitor ? "animate-pulse" : ""}`} />
            <span>{runningMonitor ? "Monitoring..." : "Run monitor"}</span>
          </button>

          <button
            type="button"
            onClick={handleEvaluateNow}
            disabled={evaluating || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-mono font-semibold text-amber-300 hover:bg-amber-500/20 disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${evaluating ? "animate-spin" : ""}`} />
            <span>{evaluating ? "Evaluating..." : "Check alerts now"}</span>
          </button>

          <button
            type="button"
            onClick={handleTogglePrefsDrawer}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-mono font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
              prefsOpen
                ? "border-cyan-400/50 bg-cyan-500/20 text-cyan-200"
                : "border-white/10 bg-white/[0.04] text-slate-300 hover:border-cyan-400/40 hover:text-white"
            }`}
          >
            <Settings className="w-3.5 h-3.5" />
            <span>Preferences</span>
          </button>

          <Link
            href="/intelligence?tab=copilot&q=What+needs+my+attention+on+my+watchlist+since+my+last+visit%3F"
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-xs font-mono font-semibold text-cyan-300 hover:bg-cyan-500/20 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
          >
            <Sparkles className="w-3.5 h-3.5" />
            <span>Ask AI Copilot</span>
          </Link>
        </div>
      </div>

      {/* Event-Driven Monitoring Status Strip */}
      <div className="rounded-xl border border-white/[0.07] bg-black/40 px-4 py-3 flex flex-col md:flex-row md:items-center justify-between gap-3 text-[11px] font-mono">
        <div className="flex flex-wrap items-center gap-2.5">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-semibold ${
              monitoringEnabled
                ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-300"
                : "border-slate-500/35 bg-slate-500/10 text-slate-300"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                monitoringEnabled ? "bg-emerald-400 animate-pulse" : "bg-slate-400"
              }`}
            />
            {monitoringEnabled ? "Monitoring Active" : "Monitoring Paused"}
          </span>

          <span
            className={`rounded border px-2 py-0.5 ${
              monitorStatus?.is_market_open
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-white/10 bg-white/[0.04] text-slate-400"
            }`}
          >
            {monitorStatus?.is_market_open ? "NSE OPEN" : "MARKET CLOSED"}
          </span>

          <span className="text-slate-400 tabular-nums">
            Interval: <strong className="text-slate-200">{monitorStatus?.monitor_interval_seconds ?? 300}s</strong>
          </span>

          <span className="text-slate-400 tabular-nums">
            Last Run:{" "}
            <strong className="text-slate-200">
              {monitorStatus?.last_run_at
                ? `${monitorStatus.last_run_at.slice(0, 19).replace("T", " ")} UTC`
                : "Pending"}
            </strong>
          </span>

          <span className="inline-flex items-center gap-1 text-slate-400">
            <Send className="w-3 h-3 text-slate-500" />
            Telegram:{" "}
            <strong
              className={
                telegramStatus === "configured" ? "text-emerald-300" : "text-slate-300"
              }
            >
              {telegramStatus}
            </strong>
          </span>
        </div>

        <button
          type="button"
          onClick={handleToggleMonitoringEnabled}
          disabled={savingPrefs || loading}
          className="inline-flex items-center gap-1.5 self-start md:self-auto rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1 text-[11px] font-mono text-slate-200 hover:border-cyan-400/40 hover:text-white disabled:opacity-50 transition"
        >
          {monitoringEnabled ? (
            <>
              <Pause className="w-3 h-3 text-amber-300" />
              <span>Pause monitor</span>
            </>
          ) : (
            <>
              <Play className="w-3 h-3 text-emerald-300" />
              <span>Enable monitor</span>
            </>
          )}
        </button>
      </div>

      {monitorStatus?.last_error && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs font-mono text-amber-200 flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
          <span>Last monitor cycle issue: {monitorStatus.last_error}</span>
        </div>
      )}

      {/* Notification & Monitoring Preferences Drawer */}
      {prefsOpen && (
        <form
          onSubmit={handleSavePreferences}
          className="rounded-xl border border-cyan-500/25 bg-black/50 p-4 space-y-4 font-mono text-xs"
        >
          <div className="flex items-center justify-between border-b border-white/[0.08] pb-2">
            <span className="font-bold uppercase tracking-wider text-cyan-300">
              Monitoring &amp; Notification Preferences
            </span>
            <span className="text-[11px] text-slate-400">
              Telegram env status: {telegramStatus}
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
            <div>
              <label className="block text-[10px] text-slate-400 mb-1">Min Severity</label>
              <select
                value={prefsDraft.min_severity}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({
                    ...prev,
                    min_severity: e.target.value as "info" | "warning" | "critical",
                  }))
                }
                className="w-full rounded-lg border border-white/10 bg-[#0a0e17] px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
              >
                <option value="info">info (all)</option>
                <option value="warning">warning+</option>
                <option value="critical">critical only</option>
              </select>
            </div>

            <div>
              <label className="block text-[10px] text-slate-400 mb-1">Interval (sec)</label>
              <input
                type="number"
                min={60}
                max={86400}
                value={prefsDraft.monitor_interval_seconds}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({
                    ...prev,
                    monitor_interval_seconds: Number(e.target.value || 300),
                  }))
                }
                className="w-full rounded-lg border border-white/10 bg-[#0a0e17] px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
              />
            </div>

            <div>
              <label className="block text-[10px] text-slate-400 mb-1">Daily Move (%)</label>
              <input
                type="number"
                step="0.5"
                min={0.5}
                max={50}
                value={prefsDraft.price_move_threshold_pct}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({
                    ...prev,
                    price_move_threshold_pct: Number(e.target.value || 3.0),
                  }))
                }
                className="w-full rounded-lg border border-white/10 bg-[#0a0e17] px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
              />
            </div>

            <div>
              <label className="block text-[10px] text-slate-400 mb-1">Volume Spike (x)</label>
              <input
                type="number"
                step="0.1"
                min={1.1}
                max={20}
                value={prefsDraft.volume_spike_multiplier}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({
                    ...prev,
                    volume_spike_multiplier: Number(e.target.value || 2.0),
                  }))
                }
                className="w-full rounded-lg border border-white/10 bg-[#0a0e17] px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
              />
            </div>

            <div>
              <label className="block text-[10px] text-slate-400 mb-1">Cooldown (sec)</label>
              <input
                type="number"
                min={0}
                max={86400}
                value={prefsDraft.cooldown_seconds}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({
                    ...prev,
                    cooldown_seconds: Number(e.target.value || 0),
                  }))
                }
                className="w-full rounded-lg border border-white/10 bg-[#0a0e17] px-2.5 py-1.5 text-white outline-none focus:border-cyan-400"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-300">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.in_app_enabled}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, in_app_enabled: e.target.checked }))
                }
              />
              <span>In-App Notifications</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.telegram_enabled}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, telegram_enabled: e.target.checked }))
                }
              />
              <span>Telegram Channel</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.notify_price_targets}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, notify_price_targets: e.target.checked }))
                }
              />
              <span>Price Targets</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.notify_price_moves}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, notify_price_moves: e.target.checked }))
                }
              />
              <span>Daily Moves</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.notify_volume_spikes}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, notify_volume_spikes: e.target.checked }))
                }
              />
              <span>Volume Spikes</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.notify_risk_changes}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, notify_risk_changes: e.target.checked }))
                }
              />
              <span>Risk Shifts</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={prefsDraft.notify_news_events}
                onChange={(e) =>
                  setPrefsDraft((prev) => ({ ...prev, notify_news_events: e.target.checked }))
                }
              />
              <span>News &amp; Regulatory</span>
            </label>
          </div>

          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => setPrefsOpen(false)}
              className="rounded-lg border border-white/10 px-3 py-1.5 text-xs text-slate-300 hover:text-white transition"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={savingPrefs}
              className="rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-bold text-black hover:bg-cyan-400 disabled:opacity-50 transition"
            >
              {savingPrefs ? "Saving..." : "Save preferences"}
            </button>
          </div>
        </form>
      )}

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

            {/* Detected Monitoring Events (Persistent + Reviewable) */}
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-white">
                  Monitoring Events
                </h3>
                <div className="flex items-center gap-2">
                  <span className="text-[10px] font-mono text-slate-400 tabular-nums">
                    {monitoringEvents.length} Logged
                  </span>
                  {unreviewedCount > 0 && (
                    <button
                      type="button"
                      onClick={handleReviewAllEvents}
                      disabled={reviewingId === "__all__"}
                      className="text-[10px] font-mono font-semibold text-cyan-400 hover:text-cyan-300 disabled:opacity-50"
                    >
                      Mark all reviewed
                    </button>
                  )}
                </div>
              </div>

              {monitoringEvents.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No persistent monitoring events logged yet. Run monitor or wait for market triggers.
                </p>
              ) : (
                <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                  {monitoringEvents.slice(0, 10).map((ev) => (
                    <div
                      key={ev.event_id}
                      className={`rounded-lg border p-2.5 text-xs space-y-1 ${
                        ev.reviewed
                          ? "border-white/[0.05] bg-black/25 opacity-80"
                          : "border-cyan-500/25 bg-black/50"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 font-mono">
                        <div className="flex items-center gap-1.5">
                          <span className="font-bold text-cyan-300">{ev.ticker}</span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[9px] uppercase ${severityPillClass(
                              ev.severity
                            )}`}
                          >
                            {ev.severity}
                          </span>
                        </div>
                        <span className="text-[10px] uppercase text-slate-500">
                          {ev.event_type.replace(/_/g, " ")}
                        </span>
                      </div>
                      <div className="text-[11px] font-medium text-white">{ev.title}</div>
                      {(ev.previous_value || ev.current_value) && (
                        <div className="text-[10px] font-mono text-amber-300">
                          {ev.previous_value ?? "—"} → {ev.current_value ?? "—"}
                        </div>
                      )}
                      <p className="text-[11px] text-slate-400 leading-snug">{ev.explanation}</p>
                      <div className="flex items-center justify-between pt-1 text-[10px] font-mono text-slate-500">
                        <span>
                          {ev.source} · {ev.data_freshness} · {ev.detected_at.slice(0, 16).replace("T", " ")}
                        </span>
                        {ev.reviewed ? (
                          <span className="inline-flex items-center gap-0.5 text-emerald-400">
                            <Check className="w-3 h-3" />
                            Reviewed
                          </span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => handleReviewEvent(ev.event_id)}
                            disabled={reviewingId === ev.event_id}
                            className="text-cyan-400 hover:text-cyan-300 font-semibold disabled:opacity-50"
                          >
                            Mark reviewed
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Notification Delivery History */}
            <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-white">
                  Notification History
                </h3>
                <span className="text-[10px] font-mono text-slate-400 tabular-nums">
                  {notifications.length} Receipts
                </span>
              </div>

              {notifications.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No notification dispatch receipts recorded yet.
                </p>
              ) : (
                <div className="space-y-2 max-h-52 overflow-y-auto pr-1">
                  {notifications.slice(0, 8).map((n) => (
                    <div
                      key={n.delivery_id}
                      className="rounded-lg border border-white/[0.06] bg-black/40 p-2.5 text-xs space-y-1 font-mono"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-bold text-white">
                          {n.ticker || n.alert_id} · {n.channel}
                        </span>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] uppercase ${
                            n.status === "delivered" || n.status === "sent"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : n.status === "failed"
                              ? "bg-rose-500/15 text-rose-300"
                              : "bg-white/[0.06] text-slate-400"
                          }`}
                        >
                          {n.status}
                        </span>
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {n.event_type ? `${n.event_type.replace(/_/g, " ")} · ` : ""}
                        attempts: {n.attempt_count} · {n.attempt_timestamp.slice(0, 19).replace("T", " ")} UTC
                      </div>
                      {n.response_or_error && (
                        <div className="text-[10px] text-slate-500 truncate" title={n.response_or_error}>
                          {n.response_or_error}
                        </div>
                      )}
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
