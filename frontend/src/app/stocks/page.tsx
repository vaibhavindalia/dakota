"use client";

import Link from "next/link";
import dynamic from "next/dynamic";
import React, { useEffect, useState } from "react";
import Navbar from "@/components/Navbar";

const TopRiskChart = dynamic(
  () => import("@/components/RiskCharts").then((m) => m.TopRiskChart),
  { ssr: false }
);
const StockChart = dynamic(() => import("@/components/StockChart"), { ssr: false });
const WatchlistIntelligencePanel = dynamic(
  () => import("@/components/WatchlistIntelligencePanel"),
  { ssr: false }
);
import {
  Search,
  RefreshCw,
  TrendingUp,
  ExternalLink,
  X,
  Star,
  SlidersHorizontal,
  ArrowUpDown,
  ArrowUp,
  ArrowDown,
  AlertTriangle,
} from "lucide-react";
import { API } from "@/lib/api";

type Stock = {
  ticker: string;
  name: string;
  exchange: string;
  segment: string;
  role: string;
  score: number | null;
  band: string;
  verdict: string;
  latest_price?: number | null;
  change_pct?: number | null;
  high_52w?: number | null;
  low_52w?: number | null;
  volume?: number | null;
  is_surveillance?: number | boolean;
  status?: string;
  updated_at?: string | null;
  in_watchlist?: boolean;
  target_price?: number | null;
  watchlist_notes?: string | null;
};

type SortKey =
  | "score_desc"
  | "score_asc"
  | "price_desc"
  | "price_asc"
  | "change_desc"
  | "change_asc"
  | "volume_desc"
  | "volume_asc"
  | "ticker_asc"
  | "ticker_desc";

function formatVolume(vol?: number | null): string {
  if (vol === null || vol === undefined) return "—";
  if (vol >= 10_000_000) return `${(vol / 10_000_000).toFixed(2)} Cr`;
  if (vol >= 100_000) return `${(vol / 100_000).toFixed(2)} L`;
  if (vol >= 1_000) return `${(vol / 1_000).toFixed(1)} K`;
  return String(vol);
}

function formatPrice(price?: number | null): string {
  if (price === null || price === undefined) return "—";
  return `₹${price.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export default function StocksPage() {
  const [stocks, setStocks] = useState<Stock[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [selectedStock, setSelectedStock] = useState<Stock | null>(null);

  // Search & Multi-Factor Filter States
  const [searchTerm, setSearchTerm] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [selectedSegment, setSelectedSegment] = useState("");
  const [selectedBand, setSelectedBand] = useState("");
  const [selectedExchange, setSelectedExchange] = useState("");
  const [watchlistOnly, setWatchlistOnly] = useState(false);
  const [onlyPriced, setOnlyPriced] = useState(false);
  const [minScore, setMinScore] = useState("");
  const [maxScore, setMaxScore] = useState("");
  const [minPrice, setMinPrice] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [sortBy, setSortBy] = useState<SortKey>("score_desc");

  const [page, setPage] = useState(1);
  const [totalStocks, setTotalStocks] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [globalTotal, setGlobalTotal] = useState(2615);
  const [globalAssessed, setGlobalAssessed] = useState(497);
  const [watchlistCount, setWatchlistCount] = useState(0);
  const [syncing, setSyncing] = useState(false);
  const [togglingTicker, setTogglingTicker] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [watchlistRefreshKey, setWatchlistRefreshKey] = useState(0);

  // Debounce search input
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchTerm);
      setPage(1);
    }, 250);
    return () => clearTimeout(timer);
  }, [searchTerm]);

  useEffect(() => {
    const controller = new AbortController();

    async function loadStocks() {
      setLoading(true);
      setError("");
      try {
        const params = new URLSearchParams();
        if (debouncedSearch) params.set("search", debouncedSearch);
        if (selectedSegment) params.set("segment", selectedSegment);
        if (selectedBand) params.set("band", selectedBand);
        if (selectedExchange) params.set("exchange", selectedExchange);
        if (watchlistOnly) params.set("watchlist_only", "true");
        if (onlyPriced) params.set("only_priced", "true");
        if (minScore.trim() !== "") params.set("min_score", minScore.trim());
        if (maxScore.trim() !== "") params.set("max_score", maxScore.trim());
        if (minPrice.trim() !== "") params.set("min_price", minPrice.trim());
        if (maxPrice.trim() !== "") params.set("max_price", maxPrice.trim());
        params.set("sort", sortBy);
        params.set("page", page.toString());
        params.set("limit", "50");

        const response = await fetch(`${API}/api/stocks?${params.toString()}`, {
          cache: "no-store",
          signal: controller.signal,
        });

        const data = await response.json();

        if (!response.ok) {
          throw new Error(data.detail ? data.detail : "Could not load stocks.");
        }

        const stocksArray = Array.isArray(data) ? data : data.stocks ?? [];
        setStocks(stocksArray);
        setTotalStocks(data.total ?? stocksArray.length);
        setTotalPages(
          data.total_pages ?? Math.max(1, Math.ceil((data.total ?? stocksArray.length) / 50))
        );
        if (typeof data.global_total === "number") setGlobalTotal(data.global_total);
        if (typeof data.global_assessed === "number") setGlobalAssessed(data.global_assessed);
        if (typeof data.watchlist_count === "number") setWatchlistCount(data.watchlist_count);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Could not load stocks.");
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      }
    }

    loadStocks();
    return () => {
      controller.abort();
    };
  }, [
    debouncedSearch,
    selectedSegment,
    selectedBand,
    selectedExchange,
    watchlistOnly,
    onlyPriced,
    minScore,
    maxScore,
    minPrice,
    maxPrice,
    sortBy,
    page,
    reloadTick,
  ]);

  async function triggerSyncBatch() {
    if (syncing) return;
    setSyncing(true);
    setActionError("");
    try {
      const res = await fetch(`${API}/api/stocks/sync-batch?limit=15`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data?.detail || "Batch sync failed.");
      }
      if (typeof data.global_assessed === "number") {
        setGlobalAssessed(data.global_assessed);
      }
      setReloadTick((t) => t + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Batch sync failed.");
    } finally {
      setSyncing(false);
    }
  }

  async function toggleWatchlist(stock: Stock, e?: React.MouseEvent) {
    if (e) e.stopPropagation();
    if (togglingTicker === stock.ticker) return;
    setTogglingTicker(stock.ticker);
    setActionError("");
    const currentlyTracked = Boolean(stock.in_watchlist);

    try {
      const response = currentlyTracked
        ? await fetch(`${API}/api/watchlist/${encodeURIComponent(stock.ticker)}`, {
          method: "DELETE",
        })
        : await fetch(`${API}/api/watchlist`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ticker: stock.ticker }),
        });

      const data = await response.json();
      if (!response.ok) {
        throw new Error(data?.detail || "Watchlist update failed.");
      }

      const nextTracked = !currentlyTracked;
      setStocks((prev) => {
        const updated = prev.map((item) =>
          item.ticker === stock.ticker ? { ...item, in_watchlist: nextTracked } : item
        );
        return watchlistOnly && !nextTracked
          ? updated.filter((item) => item.ticker !== stock.ticker)
          : updated;
      });
      setWatchlistCount((c) => Math.max(0, currentlyTracked ? c - 1 : c + 1));
      setWatchlistRefreshKey((k) => k + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Watchlist update failed.");
    } finally {
      setTogglingTicker(null);
    }
  }

  function cycleSort(ascKey: SortKey, descKey: SortKey) {
    setPage(1);
    setSortBy((current) => (current === descKey ? ascKey : descKey));
  }

  function renderSortIcon(ascKey: SortKey, descKey: SortKey) {
    if (sortBy === descKey) return <ArrowDown className="inline w-3 h-3 ml-1 text-cyan-400" />;
    if (sortBy === ascKey) return <ArrowUp className="inline w-3 h-3 ml-1 text-cyan-400" />;
    return <ArrowUpDown className="inline w-3 h-3 ml-1 text-slate-600" />;
  }

  function resetAllFilters() {
    setSearchTerm("");
    setDebouncedSearch("");
    setSelectedSegment("");
    setSelectedBand("");
    setSelectedExchange("");
    setWatchlistOnly(false);
    setOnlyPriced(false);
    setMinScore("");
    setMaxScore("");
    setMinPrice("");
    setMaxPrice("");
    setSortBy("score_desc");
    setPage(1);
  }

  const hasActiveAdvancedFilters = Boolean(
    selectedExchange || onlyPriced || minScore || maxScore || minPrice || maxPrice
  );

  function bandClass(band: string) {
    if (band === "High") {
      return "border-rose-500/40 bg-rose-500/15 text-rose-300";
    }
    if (band === "Elevated") {
      return "border-amber-500/40 bg-amber-500/15 text-amber-300";
    }
    if (band === "Low") {
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
    }
    return "border-zinc-800 bg-zinc-900/60 text-zinc-400";
  }

  function toggleStock(stock: Stock) {
    if (selectedStock?.ticker === stock.ticker) {
      setSelectedStock(null);
    } else {
      setSelectedStock(stock);
    }
  }

  return (
    <main className="min-h-screen bg-[#05070a] text-slate-100 flex flex-col bg-terminal-grid">
      <Navbar />

      <div className="mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 sm:py-10 flex-1">
        <header className="mb-6">
          <div className="flex flex-col md:flex-row md:items-end justify-between gap-6 border-b border-white/[0.08] pb-5">
            <div>
              <div className="inline-flex items-center gap-2 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs font-mono font-semibold text-cyan-300 mb-3">
                <TrendingUp className="h-3.5 w-3.5" />
                <span>NSE &amp; BSE EQUITIES SCREENER</span>
              </div>
              <h1 className="text-3xl sm:text-4xl font-black text-white tracking-tight">
                Indian Equities Screener &amp; Watchlist
              </h1>
              <p className="mt-2 max-w-2xl text-sm text-slate-400">
                Screen{" "}
                <span className="font-semibold text-white">
                  {globalTotal.toLocaleString("en-IN")} Indian securities
                </span>{" "}
                by risk tier, exchange, price range, volume, and tracked watchlist.
              </p>
            </div>

            {/* Live Database & Sync Status Badge */}
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-white/[0.08] bg-[#0a0e17] p-3 shadow-lg">
              <div className="flex items-center gap-2.5 pr-2">
                <span className="relative flex h-2.5 w-2.5">
                  <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-emerald-500" />
                </span>
                <div>
                  <div className="text-xs font-mono font-bold text-white tabular-nums">
                    {globalAssessed.toLocaleString("en-IN")} / {globalTotal.toLocaleString("en-IN")} Assessed
                  </div>
                  <div className="text-[10px] text-slate-500 font-mono">
                    SQLite Cache • {watchlistCount} Watchlisted
                  </div>
                </div>
              </div>

              <button
                type="button"
                onClick={triggerSyncBatch}
                disabled={syncing}
                title="Trigger forensic assessment for next unassessed batch"
                className="flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-xs font-mono font-semibold text-cyan-300 hover:bg-cyan-500/20 disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
                <span>{syncing ? "Syncing..." : "Sync batch"}</span>
              </button>
            </div>
          </div>
        </header>

        {/* Action Feedback Error */}
        {actionError && (
          <div className="mb-4 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-300 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
              <span>{actionError}</span>
            </div>
            <button
              type="button"
              onClick={() => setActionError("")}
              aria-label="Dismiss error"
              className="text-slate-400 hover:text-white"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Live Top Risk Visualizer */}
        {!loading && !error && stocks.length > 0 && (
          <div className="mb-6">
            <TopRiskChart stocks={stocks} />
          </div>
        )}

        {/* Search and Primary Filters Toolbar */}
        <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-1 items-center gap-2 max-w-xl">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute inset-y-0 left-3 my-auto w-4 h-4 text-slate-500" />
              <input
                type="text"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                aria-label="Search equities by ticker or company name"
                placeholder="Search symbol or company (e.g. RELIANCE, TCS, ZOMATO)..."
                className="w-full rounded-xl border border-white/[0.08] bg-[#0a0e17] pl-10 pr-9 py-2 text-xs text-white placeholder-slate-500 outline-none transition focus:border-cyan-500/60 focus:ring-1 focus:ring-cyan-500/30 font-medium"
              />
              {searchTerm && (
                <button
                  type="button"
                  onClick={() => setSearchTerm("")}
                  aria-label="Clear search"
                  className="absolute inset-y-0 right-3 my-auto text-slate-500 hover:text-white"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              aria-expanded={showAdvanced}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-mono font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${showAdvanced || hasActiveAdvancedFilters
                  ? "border-cyan-400/50 bg-cyan-500/15 text-cyan-300"
                  : "border-white/[0.08] bg-[#0a0e17] text-slate-300 hover:border-white/20 hover:text-white"
                }`}
            >
              <SlidersHorizontal className="w-3.5 h-3.5" />
              <span>Filters</span>
              {hasActiveAdvancedFilters && (
                <span className="h-1.5 w-1.5 rounded-full bg-cyan-400" />
              )}
            </button>
          </div>

          {/* Segment, Risk & Watchlist Category Pills */}
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                setWatchlistOnly((w) => !w);
                setPage(1);
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-mono font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${watchlistOnly
                  ? "bg-amber-500/20 text-amber-300 border border-amber-400/50"
                  : "bg-white/[0.03] text-slate-300 border border-white/[0.08] hover:text-white hover:bg-white/[0.06]"
                }`}
            >
              <Star className={`w-3.5 h-3.5 ${watchlistOnly ? "fill-amber-400 text-amber-400" : ""}`} />
              <span>Watchlist ({watchlistCount})</span>
            </button>

            {[
              { label: "All", seg: "", band: "" },
              { label: "High Risk", seg: "", band: "High" },
              { label: "Elevated", seg: "", band: "Elevated" },
              { label: "Low Risk", seg: "", band: "Low" },
              { label: "Main Board", seg: "main", band: "" },
              { label: "Surveillance", seg: "surveillance", band: "" },
              { label: "SME", seg: "sme", band: "" },
            ].map((f) => {
              const isActive = !watchlistOnly && selectedSegment === f.seg && selectedBand === f.band;
              return (
                <button
                  key={f.label}
                  type="button"
                  onClick={() => {
                    setWatchlistOnly(false);
                    setSelectedSegment(f.seg);
                    setSelectedBand(f.band);
                    setPage(1);
                  }}
                  className={`rounded-lg px-2.5 py-1.5 text-xs font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${isActive
                      ? "bg-cyan-500/20 text-cyan-300 border border-cyan-400/40"
                      : "bg-white/[0.03] text-slate-400 border border-white/5 hover:text-white hover:bg-white/[0.06]"
                    }`}
                >
                  {f.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* Multi-Factor Quantitative Filter Panel */}
        {showAdvanced && (
          <div className="mb-6 rounded-xl border border-white/[0.08] bg-[#0a0e17] p-4 font-mono text-xs">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 items-end">
              <div>
                <label className="block text-[10px] uppercase tracking-wider text-slate-400 mb-1">
                  Exchange
                </label>
                <select
                  value={selectedExchange}
                  onChange={(e) => {
                    setSelectedExchange(e.target.value);
                    setPage(1);
                  }}
                  className="w-full rounded-lg border border-white/[0.1] bg-black/50 px-2.5 py-1.5 text-xs text-white outline-none focus:border-cyan-500/60"
                >
                  <option value="">All (NSE + BSE)</option>
                  <option value="NSE">NSE Only</option>
                  <option value="BSE">BSE Only</option>
                </select>
              </div>

              <div>
                <label className="block text-[10px] uppercase tracking-wider text-slate-400 mb-1">
                  Risk Score Range
                </label>
                <div className="flex items-center gap-1.5">
                  <input
                    type="number"
                    min="0"
                    max="100"
                    placeholder="Min"
                    value={minScore}
                    onChange={(e) => {
                      setMinScore(e.target.value);
                      setPage(1);
                    }}
                    className="w-full rounded-lg border border-white/[0.1] bg-black/50 px-2 py-1.5 text-xs text-white outline-none focus:border-cyan-500/60"
                  />
                  <span className="text-slate-600">–</span>
                  <input
                    type="number"
                    min="0"
                    max="100"
                    placeholder="Max"
                    value={maxScore}
                    onChange={(e) => {
                      setMaxScore(e.target.value);
                      setPage(1);
                    }}
                    className="w-full rounded-lg border border-white/[0.1] bg-black/50 px-2 py-1.5 text-xs text-white outline-none focus:border-cyan-500/60"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[10px] uppercase tracking-wider text-slate-400 mb-1">
                  Price Range (₹)
                </label>
                <div className="flex items-center gap-1.5">
                  <input
                    type="number"
                    min="0"
                    placeholder="Min ₹"
                    value={minPrice}
                    onChange={(e) => {
                      setMinPrice(e.target.value);
                      setPage(1);
                    }}
                    className="w-full rounded-lg border border-white/[0.1] bg-black/50 px-2 py-1.5 text-xs text-white outline-none focus:border-cyan-500/60"
                  />
                  <span className="text-slate-600">–</span>
                  <input
                    type="number"
                    min="0"
                    placeholder="Max ₹"
                    value={maxPrice}
                    onChange={(e) => {
                      setMaxPrice(e.target.value);
                      setPage(1);
                    }}
                    className="w-full rounded-lg border border-white/[0.1] bg-black/50 px-2 py-1.5 text-xs text-white outline-none focus:border-cyan-500/60"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[10px] uppercase tracking-wider text-slate-400 mb-1">
                  Sort Order
                </label>
                <select
                  value={sortBy}
                  onChange={(e) => {
                    setSortBy(e.target.value as SortKey);
                    setPage(1);
                  }}
                  className="w-full rounded-lg border border-white/[0.1] bg-black/50 px-2.5 py-1.5 text-xs text-white outline-none focus:border-cyan-500/60"
                >
                  <option value="score_desc">Risk Score (High → Low)</option>
                  <option value="score_asc">Risk Score (Low → High)</option>
                  <option value="price_desc">Price (High → Low)</option>
                  <option value="price_asc">Price (Low → High)</option>
                  <option value="change_desc">24h Change % (Gainers)</option>
                  <option value="change_asc">24h Change % (Losers)</option>
                  <option value="volume_desc">Volume (Highest)</option>
                  <option value="ticker_asc">Ticker (A → Z)</option>
                </select>
              </div>

              <div className="flex items-center pb-1.5">
                <label className="inline-flex items-center gap-2 cursor-pointer text-slate-300">
                  <input
                    type="checkbox"
                    checked={onlyPriced}
                    onChange={(e) => {
                      setOnlyPriced(e.target.checked);
                      setPage(1);
                    }}
                    className="rounded border-white/20 bg-black/50 accent-cyan-400"
                  />
                  <span>Priced quotes only</span>
                </label>
              </div>

              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={resetAllFilters}
                  className="rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs text-slate-300 hover:bg-white/[0.08] hover:text-white transition"
                >
                  Reset filters
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Watchlist Intelligence & Alert Panel */}
        {watchlistOnly && (
          <WatchlistIntelligencePanel
            refreshKey={watchlistRefreshKey}
            onWatchlistUpdated={() => setReloadTick((t) => t + 1)}
          />
        )}

        {/* Loading state */}
        {loading && (
          <div className="mt-6 rounded-2xl border border-white/[0.08] bg-[#0a0e17] p-12 text-center">
            <div className="inline-flex items-center gap-3 text-sm text-cyan-400 font-mono">
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-cyan-400 border-t-transparent" />
              <span>Scanning equities universe...</span>
            </div>
          </div>
        )}

        {/* Error state */}
        {error && (
          <div className="mt-6 rounded-2xl border border-rose-500/30 bg-rose-500/10 p-6 text-sm text-rose-300 flex items-center justify-between gap-4">
            <span>{error}</span>
            <button
              type="button"
              onClick={resetAllFilters}
              className="rounded-lg border border-rose-400/40 px-3 py-1 text-xs font-mono text-rose-200 hover:bg-rose-500/20"
            >
              Reset filters
            </button>
          </div>
        )}

        {/* Stock Workstation Table */}
        {!loading && !error && (
          <section className="mt-4 overflow-hidden rounded-2xl border border-white/[0.08] bg-[#0a0e17] shadow-2xl">
            <div className="border-b border-white/[0.08] px-6 py-4">
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div>
                  <h2 className="text-base font-bold text-white">
                    {watchlistOnly ? "Tracked Watchlist Equities" : "Indian Securities Screener"}
                  </h2>
                  <p className="mt-0.5 text-xs text-slate-500 font-mono tabular-nums">
                    Showing {stocks.length} of {totalStocks.toLocaleString("en-IN")} matching securities • Click any row for chart
                  </p>
                </div>

                {selectedStock && (
                  <button
                    type="button"
                    onClick={() => setSelectedStock(null)}
                    className="rounded-lg border border-white/10 bg-white/5 px-3 py-1 text-xs text-slate-300 hover:text-white"
                  >
                    Close chart ({selectedStock.ticker}) ✕
                  </button>
                )}
              </div>
            </div>

            {/* Desktop Workstation Table */}
            <div className="hidden overflow-x-auto md:block">
              <table className="w-full text-left">
                <thead>
                  <tr className="border-b border-white/[0.08] bg-white/[0.01] text-[11px] font-mono uppercase tracking-wider text-slate-400">
                    <th scope="col" className="w-10 pl-4 pr-2 py-3.5 text-center">
                      <span className="sr-only">Watchlist</span>★
                    </th>
                    <th scope="col" className="px-4 py-3.5">
                      <button
                        type="button"
                        onClick={() => cycleSort("ticker_asc", "ticker_desc")}
                        className="inline-flex items-center hover:text-white transition"
                      >
                        Security {renderSortIcon("ticker_asc", "ticker_desc")}
                      </button>
                    </th>
                    <th scope="col" className="px-3 py-3.5">Exch / Seg</th>
                    <th scope="col" className="px-4 py-3.5 text-right">
                      <button
                        type="button"
                        onClick={() => cycleSort("price_asc", "price_desc")}
                        className="inline-flex items-center justify-end hover:text-white transition"
                      >
                        Price {renderSortIcon("price_asc", "price_desc")}
                      </button>
                    </th>
                    <th scope="col" className="px-4 py-3.5 text-right">
                      <button
                        type="button"
                        onClick={() => cycleSort("change_asc", "change_desc")}
                        className="inline-flex items-center justify-end hover:text-white transition"
                      >
                        24h % {renderSortIcon("change_asc", "change_desc")}
                      </button>
                    </th>
                    <th scope="col" className="px-4 py-3.5 text-right">
                      <button
                        type="button"
                        onClick={() => cycleSort("volume_asc", "volume_desc")}
                        className="inline-flex items-center justify-end hover:text-white transition"
                      >
                        Volume {renderSortIcon("volume_asc", "volume_desc")}
                      </button>
                    </th>
                    <th scope="col" className="px-4 py-3.5 text-right">
                      <button
                        type="button"
                        onClick={() => cycleSort("score_asc", "score_desc")}
                        className="inline-flex items-center justify-end hover:text-white transition"
                      >
                        Risk {renderSortIcon("score_asc", "score_desc")}
                      </button>
                    </th>
                    <th scope="col" className="px-4 py-3.5">Tier</th>
                    <th scope="col" className="px-4 py-3.5 text-right">Actions</th>
                  </tr>
                </thead>

                <tbody className="divide-y divide-white/[0.04]">
                  {stocks.length === 0 ? (
                    <tr>
                      <td colSpan={9} className="py-14 text-center text-sm text-zinc-500">
                        {watchlistOnly
                          ? "Your watchlist is empty. Click the ★ icon next to any equity to track it here."
                          : `No stocks found matching current filters${debouncedSearch ? ` for "${debouncedSearch}"` : ""}.`}
                      </td>
                    </tr>
                  ) : (
                    stocks.map((stock) => {
                      const isSelected = selectedStock?.ticker === stock.ticker;
                      const chg = stock.change_pct;
                      const chgClass =
                        chg === null || chg === undefined
                          ? "text-slate-500"
                          : chg > 0
                            ? "text-emerald-400"
                            : chg < 0
                              ? "text-rose-400"
                              : "text-slate-300";

                      return (
                        <React.Fragment key={stock.ticker}>
                          <tr
                            onClick={() => toggleStock(stock)}
                            className={`cursor-pointer transition ${isSelected
                                ? "bg-sky-500/[0.08]"
                                : "hover:bg-white/[0.02]"
                              }`}
                          >
                            <td className="pl-4 pr-2 py-3.5 text-center">
                              <button
                                type="button"
                                onClick={(e) => toggleWatchlist(stock, e)}
                                disabled={togglingTicker === stock.ticker}
                                aria-label={
                                  stock.in_watchlist
                                    ? `Remove ${stock.ticker} from watchlist`
                                    : `Add ${stock.ticker} to watchlist`
                                }
                                title={
                                  stock.in_watchlist ? "Remove from watchlist" : "Add to watchlist"
                                }
                                className="rounded p-1 hover:bg-white/[0.06] disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
                              >
                                <Star
                                  className={`w-4 h-4 transition ${stock.in_watchlist
                                      ? "fill-amber-400 text-amber-400"
                                      : "text-slate-600 hover:text-amber-300"
                                    }`}
                                />
                              </button>
                            </td>

                            <td className="px-4 py-3.5">
                              <div className="font-mono font-bold text-white text-sm">
                                {stock.ticker}
                              </div>
                              <div className="mt-0.5 text-xs text-slate-400 max-w-[220px] truncate">
                                {stock.name}
                              </div>
                            </td>

                            <td className="px-3 py-3.5 font-mono text-xs">
                              <div className="text-slate-300 font-semibold">{stock.exchange}</div>
                              <div
                                className={`text-[10px] ${stock.is_surveillance ? "text-amber-400 font-semibold" : "text-slate-500"
                                  }`}
                              >
                                {stock.is_surveillance ? "Surveillance" : stock.segment}
                              </div>
                            </td>

                            <td className="px-4 py-3.5 text-right font-mono text-xs font-bold text-white tabular-nums">
                              {formatPrice(stock.latest_price)}
                            </td>

                            <td className={`px-4 py-3.5 text-right font-mono text-xs font-semibold tabular-nums ${chgClass}`}>
                              {chg === null || chg === undefined
                                ? "—"
                                : `${chg > 0 ? "+" : ""}${chg.toFixed(2)}%`}
                            </td>

                            <td className="px-4 py-3.5 text-right font-mono text-xs text-slate-400 tabular-nums">
                              {formatVolume(stock.volume)}
                            </td>

                            <td className="px-4 py-3.5 text-right font-mono tabular-nums">
                              <span className="text-sm font-bold text-white">
                                {stock.score != null ? stock.score : "—"}
                              </span>
                              {stock.score != null && (
                                <span className="text-[10px] text-slate-500">/100</span>
                              )}
                            </td>

                            <td className="px-4 py-3.5">
                              <span
                                className={`inline-flex rounded-full border px-2.5 py-0.5 text-[11px] font-mono font-medium ${bandClass(
                                  stock.band
                                )}`}
                              >
                                {stock.band || "Pending"}
                              </span>
                            </td>

                            <td className="px-4 py-3.5 text-right">
                              <div className="inline-flex items-center gap-1.5">
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    toggleStock(stock);
                                  }}
                                  className={`rounded-lg border px-2.5 py-1 text-[11px] font-mono font-semibold transition ${isSelected
                                      ? "border-sky-400 bg-sky-500/20 text-sky-300"
                                      : "border-white/10 bg-white/[0.03] text-slate-300 hover:border-sky-400/40 hover:text-white"
                                    }`}
                                >
                                  {isSelected ? "Hide ▲" : "Chart ▼"}
                                </button>
                                <Link
                                  href={`/stocks/${stock.ticker}`}
                                  onClick={(e) => e.stopPropagation()}
                                  className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-mono font-semibold text-cyan-300 hover:bg-cyan-500/20 transition"
                                >
                                  <span>Inspect</span>
                                  <ExternalLink className="w-3 h-3" />
                                </Link>
                              </div>
                            </td>
                          </tr>

                          {/* Expandable Chart Row */}
                          {isSelected && (
                            <tr className="border-b border-sky-500/30 bg-[#070b14]">
                              <td colSpan={9} className="p-5">
                                <StockChart
                                  ticker={stock.ticker}
                                  stockName={stock.name}
                                  riskInfo={{
                                    score: stock.score,
                                    band: stock.band,
                                    verdict: stock.verdict,
                                  }}
                                  onClose={() => setSelectedStock(null)}
                                  showDetailsLink={true}
                                />
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            {/* Mobile cards */}
            <div className="divide-y divide-zinc-900 md:hidden">
              {stocks.map((stock) => {
                const isSelected = selectedStock?.ticker === stock.ticker;
                return (
                  <div key={stock.ticker} className="p-5">
                    <div onClick={() => toggleStock(stock)} className="cursor-pointer">
                      <div className="flex items-start justify-between gap-4">
                        <div>
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              onClick={(e) => toggleWatchlist(stock, e)}
                              aria-label={
                                stock.in_watchlist
                                  ? `Remove ${stock.ticker} from watchlist`
                                  : `Add ${stock.ticker} to watchlist`
                              }
                            >
                              <Star
                                className={`w-4 h-4 ${stock.in_watchlist
                                    ? "fill-amber-400 text-amber-400"
                                    : "text-slate-600"
                                  }`}
                              />
                            </button>
                            <span className="text-lg font-mono font-bold text-white">
                              {stock.ticker}
                            </span>
                          </div>
                          <div className="mt-0.5 text-xs text-zinc-400 line-clamp-1">
                            {stock.name}
                          </div>
                          <div className="mt-2 text-xs font-mono text-zinc-500">
                            {stock.exchange} • {stock.is_surveillance ? "Surveillance" : stock.segment} •{" "}
                            {formatPrice(stock.latest_price)}
                          </div>
                        </div>

                        <div className="text-right">
                          <div className="text-xl font-mono font-bold tabular-nums">
                            {stock.score != null ? stock.score : "—"}
                          </div>
                          <span
                            className={`mt-2 inline-flex rounded-full border px-3 py-1 text-xs font-medium ${bandClass(
                              stock.band
                            )}`}
                          >
                            {stock.band || "Pending"}
                          </span>
                        </div>
                      </div>

                      <div className="mt-3 flex items-center justify-between border-t border-white/5 pt-3">
                        <span className="text-xs text-sky-400 font-medium">
                          {isSelected ? "Hide price chart ▲" : "Tap to view price chart ▼"}
                        </span>
                        <Link
                          href={`/stocks/${stock.ticker}`}
                          onClick={(e) => e.stopPropagation()}
                          className="text-xs font-mono text-cyan-300 hover:text-white"
                        >
                          Inspect equity →
                        </Link>
                      </div>
                    </div>

                    {/* Mobile Expandable Chart */}
                    {isSelected && (
                      <div className="mt-4 pt-3 border-t border-sky-500/20">
                        <StockChart
                          ticker={stock.ticker}
                          stockName={stock.name}
                          riskInfo={{
                            score: stock.score,
                            band: stock.band,
                            verdict: stock.verdict,
                          }}
                          onClose={() => setSelectedStock(null)}
                          showDetailsLink={true}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Pagination Controls */}
            {totalPages > 1 && (
              <div className="flex flex-wrap items-center justify-between gap-4 border-t border-white/[0.08] px-6 py-4">
                <div className="text-xs text-slate-400 font-mono tabular-nums">
                  Showing <span className="font-semibold text-white">{(page - 1) * 50 + 1}</span>–
                  <span className="font-semibold text-white">{Math.min(page * 50, totalStocks)}</span> of{" "}
                  <span className="font-semibold text-white">{totalStocks.toLocaleString("en-IN")}</span> matching stocks
                </div>

                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                    className="rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-mono font-semibold text-white transition hover:bg-white/10 disabled:opacity-40"
                  >
                    ← Previous
                  </button>

                  <span className="text-xs text-slate-400 font-mono px-2">
                    Page <span className="text-white font-semibold">{page}</span> of{" "}
                    <span className="text-white font-semibold">{totalPages}</span>
                  </span>

                  <button
                    type="button"
                    disabled={page >= totalPages}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    className="rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-mono font-semibold text-white transition hover:bg-white/10 disabled:opacity-40"
                  >
                    Next →
                  </button>
                </div>
              </div>
            )}
          </section>
        )}

        <footer className="mt-16 border-t border-white/[0.08] pt-6 text-xs font-mono text-slate-500 flex flex-wrap items-center justify-between gap-4">
          <span>Dakota • NSE &amp; BSE Equities Screener • Real Cached Market Data Only</span>
          <Link href="/portfolio" className="text-cyan-400 hover:text-cyan-300">
            Open Portfolio Station →
          </Link>
        </footer>
      </div>
    </main>
  );
}
