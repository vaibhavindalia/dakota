"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import Navbar from "@/components/Navbar";
import MarketBadges from "@/components/MarketBadges";
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  Briefcase,
  CheckCircle2,
  ExternalLink,
  Search,
  Send,
  ShieldAlert,
  Star,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { API } from "@/lib/api";

const RiskRing = dynamic(() => import("@/components/RiskRing"), { ssr: false });
const StockChart = dynamic(() => import("@/components/StockChart"), { ssr: false });

type ParsedTip = {
  clean_text?: string;
  tickers?: string[];
  price_target?: number | null;
  markers_found?: Record<string, string[]>;
  n_scam_markers?: number;
  urgency?: boolean;
  sebi_reg_claimed?: boolean;
  sebi_reg_number?: string | null;
  sebi_reg_verified?: boolean | null;
  fingerprint?: string;
  is_index?: boolean;
  index_name?: string | null;
};

type StockVerdict = {
  ticker: string;
  as_of?: string;
  score: number;
  band: string;
  verdict: string;
  contributions?: Record<string, number>;
  contribution_labels?: Record<string, string>;
  reasons?: string[];
  market?: { chart?: Array<Record<string, unknown>> };
  next_steps?: string[];
};

type TipResult = {
  parsed?: ParsedTip;
  stock_verdicts?: StockVerdict[];
  headline?: string;
  tip_level_reasons?: string[];
  combined_reasons?: string[];
  market?: Record<string, unknown>;
  next_steps?: string[];
  disclaimer?: string;
};

type OverviewIndex = {
  last_price?: number | null;
  change_pct?: number | null;
  status?: string;
};

type OverviewWatchlistItem = {
  ticker: string;
  name?: string | null;
  latest_price?: number | null;
  change_pct?: number | null;
  score?: number | null;
  band?: string | null;
  data_freshness?: string | null;
  target_proximity?: { target_distance_pct?: number | null };
};

type OverviewEvent = {
  event_id?: string;
  ticker: string;
  severity?: string;
  title: string;
  event_type?: string;
  detected_at?: string;
};

type OverviewHolding = {
  ticker: string;
  quantity: number;
  current_value?: number | null;
  unrealized_return_pct?: number | null;
  risk?: { band?: string; score?: number | null };
};

type OverviewPortfolio = {
  total_positions?: number;
  total_market_value?: number | null;
  total_actual_cost?: number | null;
  total_unrealized_pnl?: number | null;
  total_unrealized_return_pct?: number | null;
  holdings?: OverviewHolding[];
};

const SAMPLE_TIPS = [
  {
    label: "Pump Tip Sample",
    ticker: "VARANIUM",
    text: "URGENT BUY VARANIUM TARGET ₹500. Guaranteed 300% returns in 3 days. SEBI REG: INH000008912. Buy before upper circuit locks! VIP call.",
  },
  {
    label: "Operator Sample",
    ticker: "ZOMATO",
    text: "SURE SHOT BUY ZOMATO CMP 265 TARGET 350. Heavy insider operator buying confirmed by cartel syndicate. 100% jackpot call today.",
  },
  {
    label: "SME Sample",
    ticker: "BASILIC",
    text: "STRONG BUY BASILIC FLY TARGET 320 SL 210. Big FII block deal taking place at market open. Don't miss this multibagger!",
  },
];

function formatInr(val?: number | null): string {
  if (val === null || val === undefined) return "—";
  return `₹${val.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export default function Home() {
  const router = useRouter();
  const [text, setText] = useState("");
  const [result, setResult] = useState<TipResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [researchQuery, setResearchQuery] = useState("");

  // Live Workstation Overview Data
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [sessionStatus, setSessionStatus] = useState("Checking session");
  const [indices, setIndices] = useState<Record<string, OverviewIndex>>({});
  const [watchlistItems, setWatchlistItems] = useState<OverviewWatchlistItem[]>([]);
  const [monitorEvents, setMonitorEvents] = useState<OverviewEvent[]>([]);
  const [portfolioData, setPortfolioData] = useState<OverviewPortfolio | null>(null);
  const [activeAlertsCount, setActiveAlertsCount] = useState<number>(0);

  useEffect(() => {
    const controller = new AbortController();
    async function loadOverview() {
      try {
        const [idxRes, wlRes, portRes, alertRes] = await Promise.all([
          fetch(`${API}/api/market/indices`, { cache: "no-store", signal: controller.signal }).catch(() => null),
          fetch(`${API}/api/watchlist/intelligence?include_news=false`, {
            cache: "no-store",
            signal: controller.signal,
          }).catch(() => null),
          fetch(`${API}/api/portfolio`, { cache: "no-store", signal: controller.signal }).catch(() => null),
          fetch(`${API}/api/alerts/summary`, { cache: "no-store", signal: controller.signal }).catch(() => null),
        ]);

        if (controller.signal.aborted) return;

        if (idxRes?.ok) {
          const j = await idxRes.json();
          setIndices(j.indices || {});
          setSessionStatus(j.session_status || "NSE/BSE");
        } else {
          setSessionStatus("Session unavailable");
        }

        if (wlRes?.ok) {
          const w = await wlRes.json();
          setWatchlistItems(Array.isArray(w.items) ? w.items : []);
          setMonitorEvents(Array.isArray(w.monitoring_events) ? w.monitoring_events : []);
        }

        if (portRes?.ok) {
          const p = await portRes.json();
          setPortfolioData(p);
        }

        if (alertRes?.ok) {
          const a = await alertRes.json();
          setActiveAlertsCount(a?.summary?.active_alerts ?? 0);
        }
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
      } finally {
        if (!controller.signal.aborted) {
          setOverviewLoading(false);
        }
      }
    }
    void loadOverview();
    return () => controller.abort();
  }, []);

  async function analyzeTip(overrideText?: string) {
    const tipToAnalyze = (overrideText ?? text).trim();
    if (!tipToAnalyze) {
      setError("Enter or paste tip text before screening.");
      return;
    }

    setLoading(true);
    setError("");
    setResult(null);

    try {
      const response = await fetch(`${API}/api/tip/check`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tip: tipToAnalyze }),
      });
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data?.detail || "Tip verification failed.");
      }
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Tip verification failed.");
    } finally {
      setLoading(false);
    }
  }

  function handlePresetClick(sampleText: string) {
    setText(sampleText);
    analyzeTip(sampleText);
  }

  function handleQuickResearch(e: FormEvent) {
    e.preventDefault();
    const q = researchQuery.trim();
    if (!q) {
      router.push("/intelligence?tab=copilot");
      return;
    }
    router.push(`/intelligence?tab=copilot&q=${encodeURIComponent(q)}`);
  }

  const stock = result?.stock_verdicts?.[0];
  const parsed = result?.parsed;
  const pnl = portfolioData?.total_unrealized_pnl;
  const pnlPct = portfolioData?.total_unrealized_return_pct;
  const holdings = portfolioData?.holdings ?? [];

  return (
    <main className="min-h-screen bg-[#05070a] text-slate-100 flex flex-col">
      <Navbar />

      <div className="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6 flex-1 space-y-5">
        {/* Compact Workstation Header + Research Bar */}
        <header className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b border-white/[0.08] pb-4">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-xl font-semibold tracking-tight text-white">Market Overview</h1>
            <span className="rounded border border-white/10 bg-[#0a0e17] px-2 py-0.5 text-[11px] font-mono text-slate-300">
              {sessionStatus}
            </span>
          </div>

          <form onSubmit={handleQuickResearch} className="flex items-center gap-2 w-full lg:w-auto lg:min-w-[400px]">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute inset-y-0 left-3 my-auto h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={researchQuery}
                onChange={(e) => setResearchQuery(e.target.value)}
                placeholder="Query equities, risk changes, or watchlist..."
                className="w-full rounded-lg border border-white/[0.1] bg-[#0a0e17] pl-9 pr-3 py-1.5 text-xs text-white placeholder:text-slate-500 outline-none focus:border-cyan-500/60"
              />
            </div>
            <button
              type="submit"
              className="rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-medium text-cyan-200 hover:bg-cyan-500/25 transition shrink-0"
            >
              Ask Copilot
            </button>
          </form>
        </header>

        {/* Major Indices Strip */}
        <section aria-label="Major Indices" className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          {(["NIFTY 50", "SENSEX", "BANK NIFTY", "INDIA VIX"] as const).map((idxName) => {
            const q = indices[idxName];
            const chg = q?.change_pct;
            const hasPx = q?.last_price != null;
            return (
              <div
                key={idxName}
                className="rounded-lg border border-white/[0.08] bg-[#0a0e17] px-4 py-3 flex items-center justify-between gap-2 tabular-nums"
              >
                <div>
                  <div className="text-[11px] font-mono text-slate-400">{idxName}</div>
                  <div className="text-base font-semibold font-mono text-white mt-0.5">
                    {hasPx
                      ? idxName === "INDIA VIX"
                        ? q.last_price!.toFixed(2)
                        : q.last_price!.toLocaleString("en-IN", { maximumFractionDigits: 2 })
                      : overviewLoading
                      ? "Loading..."
                      : "Unavailable"}
                  </div>
                </div>
                {hasPx && chg != null && (
                  <span
                    className={`rounded px-1.5 py-0.5 text-[11px] font-mono font-medium ${
                      idxName === "INDIA VIX"
                        ? "bg-white/[0.06] text-slate-300"
                        : chg >= 0
                        ? "bg-emerald-500/15 text-emerald-400"
                        : "bg-rose-500/15 text-rose-400"
                    }`}
                  >
                    {chg > 0 ? "+" : ""}
                    {chg.toFixed(2)}%
                  </span>
                )}
              </div>
            );
          })}
        </section>

        {/* Workstation KPI Row */}
        <section aria-label="Account Summary" className="grid grid-cols-2 lg:grid-cols-4 gap-3 tabular-nums">
          <Link
            href="/portfolio"
            className="rounded-lg border border-white/[0.08] bg-[#0a0e17] px-4 py-3 hover:border-white/20 transition"
          >
            <div className="text-[11px] font-mono text-slate-400">Portfolio Value</div>
            <div className="text-lg font-semibold font-mono text-white mt-0.5">
              {portfolioData ? formatInr(portfolioData.total_market_value ?? 0) : "—"}
            </div>
            <div className="text-[11px] text-slate-500 mt-0.5">
              {portfolioData?.total_positions ?? 0} holding(s)
            </div>
          </Link>

          <Link
            href="/portfolio"
            className="rounded-lg border border-white/[0.08] bg-[#0a0e17] px-4 py-3 hover:border-white/20 transition"
          >
            <div className="text-[11px] font-mono text-slate-400">Unrealized P&amp;L</div>
            <div
              className={`text-lg font-semibold font-mono mt-0.5 ${
                pnl == null ? "text-slate-300" : pnl >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {pnl != null ? `${pnl >= 0 ? "+" : ""}${formatInr(pnl)}` : "—"}
            </div>
            <div className="text-[11px] font-mono text-slate-500 mt-0.5">
              {pnlPct != null ? `${pnlPct >= 0 ? "+" : ""}${pnlPct.toFixed(2)}%` : "Actual cost basis"}
            </div>
          </Link>

          <Link
            href="/stocks"
            className="rounded-lg border border-white/[0.08] bg-[#0a0e17] px-4 py-3 hover:border-white/20 transition"
          >
            <div className="text-[11px] font-mono text-slate-400">Watchlist</div>
            <div className="text-lg font-semibold font-mono text-white mt-0.5">
              {watchlistItems.length} Tracked
            </div>
            <div className="text-[11px] text-slate-500 mt-0.5">
              {monitorEvents.length} monitoring event(s)
            </div>
          </Link>

          <Link
            href="/watcher"
            className="rounded-lg border border-white/[0.08] bg-[#0a0e17] px-4 py-3 hover:border-white/20 transition"
          >
            <div className="text-[11px] font-mono text-slate-400">Active Alerts</div>
            <div
              className={`text-lg font-semibold font-mono mt-0.5 ${
                activeAlertsCount > 0 ? "text-amber-400" : "text-white"
              }`}
            >
              {activeAlertsCount}
            </div>
            <div className="text-[11px] text-slate-500 mt-0.5">Price &amp; surveillance rules</div>
          </Link>
        </section>

        {/* Main Workstation Grid */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
          {/* Left 2 Columns: Watchlist Movements + Tip Screening */}
          <div className="lg:col-span-2 space-y-5">
            {/* Watchlist Table */}
            <section className="rounded-xl border border-white/[0.08] bg-[#0a0e17] overflow-hidden">
              <div className="flex items-center justify-between px-4 py-3 border-b border-white/[0.08]">
                <div className="flex items-center gap-2">
                  <Star className="w-4 h-4 text-amber-400" />
                  <h2 className="text-sm font-semibold text-white">Watchlist</h2>
                </div>
                <Link href="/stocks" className="text-xs font-mono text-cyan-400 hover:text-cyan-300 flex items-center gap-1">
                  <span>Open Screener</span>
                  <ArrowRight className="w-3 h-3" />
                </Link>
              </div>

              {watchlistItems.length === 0 ? (
                <div className="p-6 text-center text-xs text-slate-400">
                  No equities watchlisted.{" "}
                  <Link href="/stocks" className="text-cyan-400 hover:underline">
                    Browse Equities Screener
                  </Link>{" "}
                  to track targets and alerts.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs font-mono tabular-nums">
                    <thead className="border-b border-white/[0.06] bg-black/30 text-[11px] text-slate-400">
                      <tr>
                        <th className="px-4 py-2 font-medium">Ticker</th>
                        <th className="px-4 py-2 font-medium text-right">Price</th>
                        <th className="px-4 py-2 font-medium text-right">Change</th>
                        <th className="px-4 py-2 font-medium text-right">Risk</th>
                        <th className="px-4 py-2 font-medium text-right">Target Dist</th>
                        <th className="px-4 py-2 font-medium text-right">Feed</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/[0.05]">
                      {watchlistItems.slice(0, 8).map((item) => {
                        const dist = item.target_proximity?.target_distance_pct;
                        return (
                          <tr key={item.ticker} className="hover:bg-white/[0.02] transition">
                            <td className="px-4 py-2.5">
                              <Link
                                href={`/stocks/${item.ticker}`}
                                className="font-semibold text-white hover:text-cyan-300"
                              >
                                {item.ticker}
                              </Link>
                              {item.name && (
                                <span className="ml-2 text-[11px] font-sans text-slate-500 hidden sm:inline">
                                  {item.name}
                                </span>
                              )}
                            </td>
                            <td className="px-4 py-2.5 text-right text-white">{formatInr(item.latest_price)}</td>
                            <td className="px-4 py-2.5 text-right">
                              {item.change_pct != null ? (
                                <span
                                  className={`inline-flex items-center gap-0.5 ${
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
                              ) : (
                                "—"
                              )}
                            </td>
                            <td className="px-4 py-2.5 text-right text-slate-300">
                              {item.score != null ? `${item.score}/100` : "—"}
                            </td>
                            <td className="px-4 py-2.5 text-right text-slate-400">
                              {dist != null ? `${dist > 0 ? "+" : ""}${dist}%` : "—"}
                            </td>
                            <td className="px-4 py-2.5 text-right text-[10px] uppercase text-slate-400">
                              {item.data_freshness || "cached"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* Tip Verification Input */}
            <section className="rounded-xl border border-white/[0.08] bg-[#0a0e17] p-5">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-3">
                <div className="flex items-center gap-2">
                  <ShieldAlert className="w-4 h-4 text-cyan-400" />
                  <h2 className="text-sm font-semibold text-white">Tip &amp; Message Risk Check</h2>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  {SAMPLE_TIPS.map((sample) => (
                    <button
                      key={sample.ticker}
                      type="button"
                      onClick={() => handlePresetClick(sample.text)}
                      className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2.5 py-1 text-[11px] font-mono text-slate-300 hover:border-cyan-500/40 hover:text-white transition"
                    >
                      {sample.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="relative">
                <textarea
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  placeholder="Paste WhatsApp, Telegram, or SMS stock recommendation..."
                  className="min-h-24 w-full resize-y rounded-lg border border-white/[0.08] bg-black/50 p-3 text-xs text-slate-100 placeholder:text-slate-600 outline-none transition focus:border-cyan-500/50 font-mono"
                />
                {text && (
                  <div className="mt-1 text-right text-[10px] font-mono text-slate-500 tabular-nums">
                    {text.length} chars
                  </div>
                )}
              </div>

              <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
                <span className="text-[11px] text-slate-500">
                  Cross-references ticker risk, trading bands, and SEBI registration claims.
                </span>

                <div className="flex items-center gap-2">
                  {text && (
                    <button
                      type="button"
                      onClick={() => {
                        setText("");
                        setResult(null);
                        setError("");
                      }}
                      className="rounded-md px-3 py-1.5 text-xs text-slate-400 hover:text-white transition"
                    >
                      Clear
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => analyzeTip()}
                    disabled={loading || !text.trim()}
                    className="inline-flex items-center gap-1.5 rounded-md bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-black hover:bg-cyan-400 disabled:opacity-50 disabled:cursor-not-allowed transition"
                  >
                    {loading ? (
                      <>
                        <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-black border-t-transparent" />
                        <span>Screening...</span>
                      </>
                    ) : (
                      <>
                        <Send className="h-3.5 w-3.5" />
                        <span>Screen Tip</span>
                      </>
                    )}
                  </button>
                </div>
              </div>

              {error && (
                <div className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300 flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
                  <span>{error}</span>
                </div>
              )}
            </section>
          </div>

          {/* Right Column: Portfolio Summary & Alerts/Events */}
          <div className="space-y-5">
            {/* Portfolio Holdings Preview */}
            <section className="rounded-xl border border-white/[0.08] bg-[#0a0e17] overflow-hidden">
              <div className="flex items-center justify-between px-4 py-3 border-b border-white/[0.08]">
                <div className="flex items-center gap-2">
                  <Briefcase className="w-4 h-4 text-slate-400" />
                  <h2 className="text-sm font-semibold text-white">Holdings</h2>
                </div>
                <Link href="/portfolio" className="text-xs font-mono text-cyan-400 hover:text-cyan-300">
                  Manage
                </Link>
              </div>

              {holdings.length === 0 ? (
                <div className="p-5 text-xs text-slate-400">
                  No holdings recorded.{" "}
                  <Link href="/portfolio" className="text-cyan-400 hover:underline">
                    Add position
                  </Link>
                </div>
              ) : (
                <div className="divide-y divide-white/[0.05] text-xs font-mono tabular-nums">
                  {holdings.slice(0, 6).map((h) => (
                    <div key={h.ticker} className="px-4 py-2.5 flex items-center justify-between gap-2">
                      <div>
                        <Link href={`/stocks/${h.ticker}`} className="font-semibold text-white hover:text-cyan-300">
                          {h.ticker}
                        </Link>
                        <div className="text-[10px] text-slate-500">Qty {h.quantity}</div>
                      </div>
                      <div className="text-right">
                        <div className="text-white">{formatInr(h.current_value)}</div>
                        {h.unrealized_return_pct != null && (
                          <div
                            className={`text-[10px] ${
                              h.unrealized_return_pct >= 0 ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {h.unrealized_return_pct >= 0 ? "+" : ""}
                            {h.unrealized_return_pct.toFixed(2)}%
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            {/* Recent Events & Alerts */}
            <section className="rounded-xl border border-white/[0.08] bg-[#0a0e17] overflow-hidden">
              <div className="flex items-center justify-between px-4 py-3 border-b border-white/[0.08]">
                <div className="flex items-center gap-2">
                  <Bell className="w-4 h-4 text-amber-400" />
                  <h2 className="text-sm font-semibold text-white">Alerts &amp; Events</h2>
                </div>
                <Link href="/watcher" className="text-xs font-mono text-cyan-400 hover:text-cyan-300">
                  All Alerts
                </Link>
              </div>

              {monitorEvents.length === 0 ? (
                <div className="p-5 text-xs text-slate-400">
                  No recent watchlist or alert events recorded.
                </div>
              ) : (
                <div className="divide-y divide-white/[0.05]">
                  {monitorEvents.slice(0, 6).map((ev, idx) => (
                    <div key={ev.event_id || `${ev.ticker}-${idx}`} className="px-4 py-2.5 text-xs space-y-0.5">
                      <div className="flex items-center justify-between font-mono">
                        <Link href={`/stocks/${ev.ticker}`} className="font-semibold text-cyan-300 hover:underline">
                          {ev.ticker}
                        </Link>
                        <span className="text-[10px] uppercase text-slate-500">
                          {ev.severity || "info"}
                        </span>
                      </div>
                      <div className="text-slate-200 leading-snug">{ev.title}</div>
                      {ev.detected_at && (
                        <div className="text-[10px] font-mono text-slate-500">
                          {ev.detected_at.slice(0, 16).replace("T", " ")} UTC
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
        </div>

        {/* Results Workspace */}
        {stock && (
          <section className="mt-6 rounded-xl border border-white/[0.1] bg-[#0a0e17] p-5 sm:p-6 space-y-6">
            {/* Top Verdict Ribbon */}
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-white/[0.08] pb-5">
              <div>
                <div className="flex items-center gap-2.5 mb-1.5">
                  <span className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
                    Tip Verification Result
                  </span>
                  <span className={`text-[11px] px-2 py-0.5 rounded font-mono font-semibold border ${
                    stock.band === "High"
                      ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      : stock.band === "Elevated"
                      ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                      : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  }`}>
                    {stock.band.toUpperCase()} RISK
                  </span>
                </div>

                <div className="flex items-center gap-3">
                  <h2 className="text-2xl font-semibold font-mono text-white">
                    {stock.ticker}
                  </h2>
                  <Link
                    href={`/stocks/${stock.ticker}`}
                    className="flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.04] px-2.5 py-1 text-xs text-cyan-300 hover:bg-cyan-500/10 transition"
                  >
                    <span>Full Stock Terminal</span>
                    <ExternalLink className="w-3 h-3" />
                  </Link>
                </div>

                {stock.as_of && (
                  <p className="text-xs text-slate-500 mt-1">
                    Evaluated against market snapshot as of {stock.as_of}
                  </p>
                )}
              </div>

              {/* Assessment Narrative */}
              <div className="max-w-md rounded-xl border border-white/[0.08] bg-white/[0.02] p-4 text-xs text-slate-300 leading-relaxed">
                <span className="font-semibold text-white block mb-1 text-sm">Forensic Summary:</span>
                {stock.verdict}
              </div>
            </div>

            {/* Interactive RiskRing & 5-Group Contribution Breakdown */}
            <div>
              <div className="text-xs font-mono uppercase tracking-wider text-slate-400 mb-3">
                Score Decomposition (Click Ring to Expand Pillar Bar Breakdown)
              </div>
              <RiskRing
                score={stock.score}
                contributions={stock.contributions}
                contribution_labels={stock.contribution_labels}
                reasons={result.combined_reasons || stock.reasons}
                ticker={stock.ticker}
                defaultExpanded={true}
              />
            </div>

            {/* Extracted Tip Signals 4-Card Grid */}
            {parsed && (
              <div>
                <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300 mb-3">
                  Extracted Tip Attributes
                </h3>
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">Target Ticker</div>
                    <div className="text-lg font-bold text-white mt-1">
                      {parsed.tickers && parsed.tickers.length > 0 ? parsed.tickers.join(", ") : "None Detected"}
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">Claimed Price Target</div>
                    <div className="text-lg font-bold text-cyan-300 mt-1">
                      {parsed.price_target != null ? `₹${parsed.price_target.toLocaleString("en-IN")}` : "Not Specified"}
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">Scam Markers Detected</div>
                    <div className={`text-lg font-bold mt-1 ${
                      (parsed.n_scam_markers ?? 0) > 0 ? "text-rose-400" : "text-emerald-400"
                    }`}>
                      {parsed.n_scam_markers ?? 0} markers found
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">SEBI Registration Status</div>
                    <div className="text-sm font-semibold text-slate-200 mt-1">
                      {parsed.sebi_reg_claimed
                        ? parsed.sebi_reg_number
                          ? `Claimed: ${parsed.sebi_reg_number}`
                          : "Claimed (Unverified)"
                        : "No Registration Claimed"}
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* Forensic Evidence Observations */}
            {result.combined_reasons && result.combined_reasons.length > 0 && (
              <div>
                <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300 mb-3">
                  Verified Forensic Evidence
                </h3>
                <div className="space-y-2">
                  {result.combined_reasons.map((reason, idx) => (
                    <div
                      key={idx}
                      className="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3 text-xs text-slate-300"
                    >
                      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-cyan-500/10 text-[10px] font-mono text-cyan-400">
                        {idx + 1}
                      </span>
                      <span>{reason}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Market Observation Badges */}
            <MarketBadges
              observations={
                result.combined_reasons?.map((r: string) => ({
                  text: r,
                  severity:
                    r.toLowerCase().includes("volume") || r.toLowerCase().includes("rsi")
                      ? "high"
                      : "medium",
                  signal: "market_obs",
                })) || []
              }
            />

            {/* Interactive Stock Price Chart */}
            <div className="border-t border-white/[0.08] pt-6">
              <StockChart ticker={stock?.ticker} data={stock?.market?.chart || []} />
            </div>

            {/* Actionable Next Steps Checklist */}
            {result.next_steps && result.next_steps.length > 0 && (
              <div className="rounded-xl border border-cyan-500/20 bg-cyan-500/[0.03] p-5">
                <h3 className="text-sm font-semibold text-cyan-300 flex items-center gap-2 mb-3">
                  <CheckCircle2 className="w-4 h-4 text-cyan-400" />
                  <span>Recommended Risk Mitigation Steps</span>
                </h3>
                <div className="space-y-2 text-xs text-slate-300">
                  {result.next_steps.map((step, idx) => (
                    <div key={idx} className="flex items-start gap-2">
                      <span className="font-mono text-cyan-400">{idx + 1}.</span>
                      <span>{step}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Institutional Disclaimer */}
            {result.disclaimer && (
              <p className="text-[11px] leading-relaxed text-slate-500 border-t border-white/[0.05] pt-4">
                {result.disclaimer}
              </p>
            )}
          </section>
        )}

        {/* Results Workspace: Non-Stock / Index / Unmatched Query State */}
        {result && !stock && (
          <section className="mt-8 rounded-2xl border border-white/[0.1] bg-[#0a0e17] shadow-2xl p-6 sm:p-8 space-y-6 animate-in fade-in duration-200">
            {/* Header Ribbon */}
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-6 border-b border-white/[0.08] pb-6">
              <div>
                <div className="flex items-center gap-3 mb-2">
                  <span className="text-xs font-mono uppercase tracking-widest text-slate-400">
                    FORENSIC TIP INGESTION RESULT
                  </span>
                  <span className={`text-[11px] px-2.5 py-0.5 rounded-full font-mono font-bold border ${
                    parsed?.is_index
                      ? "border-cyan-500/40 bg-cyan-500/15 text-cyan-300"
                      : (parsed?.n_scam_markers ?? 0) > 0
                      ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                      : "border-slate-500/40 bg-slate-500/15 text-slate-300"
                  }`}>
                    {parsed?.is_index
                      ? "BENCHMARK INDEX ADVISORY"
                      : (parsed?.n_scam_markers ?? 0) > 0
                      ? "SUSPICIOUS PATTERNS DETECTED"
                      : "TELEMETRY SCAN COMPLETE"}
                  </span>
                </div>

                <div className="flex items-center gap-3">
                  <h2 className="text-2xl sm:text-3xl font-black text-white">
                    {result.headline || "Tip Analysis Completed"}
                  </h2>
                </div>

                <p className="text-xs text-slate-400 mt-2 max-w-xl">
                  {parsed?.is_index
                    ? `Input references '${parsed.index_name || "a benchmark index"}' (an aggregate index basket). Dakota's 5-pillar forensic engine monitors individual listed corporate equities.`
                    : "Tip text was parsed and cross-referenced against Dakota's universe and forensic pattern signatures."}
                </p>
              </div>

              {/* Scanned Fingerprint pill */}
              {parsed?.fingerprint && (
                <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3 text-xs font-mono text-slate-400 flex flex-col gap-1 shrink-0">
                  <span className="text-[10px] text-slate-500 uppercase">Audit Fingerprint</span>
                  <span className="text-cyan-400 font-bold">{parsed.fingerprint}</span>
                </div>
              )}
            </div>

            {/* Extracted Tip Signals 4-Card Grid */}
            {parsed && (
              <div>
                <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300 mb-3">
                  Extracted Tip Attributes
                </h3>
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">Target Asset / Index</div>
                    <div className="text-base font-bold text-white mt-1">
                      {parsed.index_name || (parsed.tickers && parsed.tickers.length > 0 ? parsed.tickers.join(", ") : "No Equity Matched")}
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">Claimed Price Target</div>
                    <div className="text-base font-bold text-cyan-300 mt-1">
                      {parsed.price_target != null ? `₹${parsed.price_target.toLocaleString("en-IN")}` : "None Specified"}
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">Scam Markers</div>
                    <div className={`text-base font-bold mt-1 ${
                      (parsed.n_scam_markers ?? 0) > 0 ? "text-rose-400" : "text-emerald-400"
                    }`}>
                      {parsed.n_scam_markers ?? 0} markers detected
                    </div>
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                    <div className="text-[10px] font-mono uppercase text-slate-500">SEBI Registration Status</div>
                    <div className="text-sm font-semibold text-slate-200 mt-1">
                      {parsed.sebi_reg_claimed
                        ? parsed.sebi_reg_number
                          ? `Claimed: ${parsed.sebi_reg_number}`
                          : "Claimed (Unverified)"
                        : "No Registration Claimed"}
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* Actionable Guidance & Next Steps */}
            {result.next_steps && result.next_steps.length > 0 && (
              <div className="rounded-xl border border-cyan-500/20 bg-cyan-500/[0.03] p-5">
                <h3 className="text-sm font-semibold text-cyan-300 flex items-center gap-2 mb-3">
                  <CheckCircle2 className="w-4 h-4 text-cyan-400" />
                  <span>Guidance & Recommended Next Steps</span>
                </h3>
                <div className="space-y-2 text-xs text-slate-300">
                  {result.next_steps.map((step, idx) => (
                    <div key={idx} className="flex items-start gap-2">
                      <span className="font-mono text-cyan-400 font-bold">{idx + 1}.</span>
                      <span>{step}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Quick Test Suggested Stocks */}
            <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-5">
              <div className="text-xs font-mono uppercase tracking-wider text-slate-400 mb-3">
                Quick Test Verified Equities & Constituents
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {[
                  { label: "HDFCBANK (Top Nifty Weight)", text: "BUY HDFCBANK TARGET 1800" },
                  { label: "RELIANCE (Nifty Heavyweight)", text: "BUY RELIANCE TARGET 3200" },
                  { label: "VARANIUM (Pump Scam Sample)", text: "URGENT BUY VARANIUM TARGET ₹500. Guaranteed 300% returns in 3 days. SEBI REG: INH000008912. Buy before upper circuit locks! VIP call." },
                  { label: "ZOMATO (Cartel Pattern)", text: "SURE SHOT BUY ZOMATO CMP 265 TARGET 350. Heavy insider operator buying confirmed by cartel syndicate. 100% jackpot call today." },
                ].map((item, idx) => (
                  <button
                    key={idx}
                    type="button"
                    onClick={() => handlePresetClick(item.text)}
                    className="rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-slate-200 hover:border-cyan-500/40 hover:bg-cyan-500/10 hover:text-cyan-200 transition"
                  >
                    🔍 {item.label}
                  </button>
                ))}
                <Link
                  href="/stocks"
                  className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-xs text-cyan-300 hover:bg-cyan-500/20 transition flex items-center gap-1"
                >
                  <span>Explore 2,600+ Stocks Screener</span>
                  <ExternalLink className="h-3 w-3" />
                </Link>
              </div>
            </div>

            {/* Institutional Disclaimer */}
            {result.disclaimer && (
              <p className="text-[11px] leading-relaxed text-slate-500 border-t border-white/[0.05] pt-4">
                {result.disclaimer}
              </p>
            )}
          </section>
        )}
      </div>

      <footer className="border-t border-white/[0.08] bg-[#070b12] py-6 text-center text-xs text-slate-500 font-mono">
        DAKOTA FINANCIAL INTELLIGENCE PLATFORM • NOT INVESTMENT ADVICE • EVIDENCE-BASED FORENSIC SURVEILLANCE
      </footer>
    </main>
  );
}