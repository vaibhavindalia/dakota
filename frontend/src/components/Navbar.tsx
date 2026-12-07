"use client";

import React, { useState, useEffect, Suspense } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  ShieldAlert,
  TrendingUp,
  Briefcase,
  Radio,
  Users,
  Eye,
  Search,
  Menu,
  X,
  Activity,
  ChevronRight,
  MessageSquare,
  Bell,
  FlaskConical,
} from "lucide-react";
import CommandPalette from "./CommandPalette";
import { API } from "@/lib/api";

type IndexQuote = {
  last_price?: number | null;
  change_pct?: number | null;
  status?: string;
};

const NAV_LINKS = [
  { label: "Overview", href: "/", icon: ShieldAlert },
  { label: "Research", href: "/intelligence", icon: MessageSquare },
  { label: "Screener", href: "/stocks", icon: TrendingUp },
  { label: "Portfolio", href: "/portfolio", icon: Briefcase },
  { label: "Wire", href: "/investigate", icon: Radio },
  { label: "Campaigns", href: "/campaigns", icon: Users },
  { label: "Surveillance", href: "/surveillance", icon: Activity },
  { label: "Alerts", href: "/watcher", icon: Eye },
  { label: "Training", href: "/training", icon: FlaskConical },
];

function NavbarInner() {
  const pathname = usePathname();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [timeStr, setTimeStr] = useState("");
  const [localSessionStatus, setLocalSessionStatus] = useState("NSE/BSE CLOSED");
  const [apiMarketStatus, setApiMarketStatus] = useState<string | null>(null);
  const [lastSyncTs, setLastSyncTs] = useState<string | null>(null);

  // Real-time IST Clock (kept separate so it never overwrites API session status)
  useEffect(() => {
    function updateClock() {
      const now = new Date();
      // IST is UTC+5:30
      const utc = now.getTime() + now.getTimezoneOffset() * 60000;
      const istDate = new Date(utc + 3600000 * 5.5);

      const hours = istDate.getHours();
      const minutes = istDate.getMinutes();
      const day = istDate.getDay();

      const isWeekday = day >= 1 && day <= 5;
      const totalMinutes = hours * 60 + minutes;
      const isOpen = isWeekday && totalMinutes >= 9 * 60 + 15 && totalMinutes <= 15 * 60 + 30;

      setLocalSessionStatus(isOpen ? "LIVE TRADING SESSION" : "MARKET CLOSED (OFF-SESSION)");

      setTimeStr(
        istDate.toLocaleTimeString("en-IN", {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        }) + " IST"
      );
    }

    updateClock();
    const interval = setInterval(updateClock, 1000);
    return () => clearInterval(interval);
  }, []);

  const [indices, setIndices] = useState<Record<string, IndexQuote>>({});
  const [unreadAlerts, setUnreadAlerts] = useState<number>(0);

  // Dynamic Market Indices & Alert Summary Auto-Sync
  useEffect(() => {
    async function loadIndicesAndAlerts() {
      try {
        const [mktRes, altRes] = await Promise.all([
          fetch(`${API}/api/market/indices`, { cache: "no-store" }).catch(() => null),
          fetch(`${API}/api/alerts/summary`, { cache: "no-store" }).catch(() => null),
        ]);

        if (mktRes && mktRes.ok) {
          const data = await mktRes.json();
          if (data?.indices) {
            setIndices(data.indices);
          }
          if (data?.session_status) {
            setApiMarketStatus(data.session_status);
          }
          if (data?.last_sync_timestamp) {
            setLastSyncTs(data.last_sync_timestamp);
          }
        }

        if (altRes && altRes.ok) {
          const d = await altRes.json();
          setUnreadAlerts(d?.summary?.active_alerts ?? 0);
        }
      } catch {
        // Keep unavailable indicator when backend/feed is offline
      }
    }
    loadIndicesAndAlerts();
    const interval = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      loadIndicesAndAlerts();
    }, 20000);
    const onVisibility = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        loadIndicesAndAlerts();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  const marketStatus = apiMarketStatus || localSessionStatus;
  const nifty = indices["NIFTY 50"];
  const sensex = indices["SENSEX"];
  const vix = indices["INDIA VIX"];
  const bankNifty = indices["BANK NIFTY"];

  // Global hotkey Ctrl+K / Cmd+K
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  return (
    <>
      <header className="sticky top-0 z-50 w-full border-b border-white/[0.08] bg-[#05070a]/95 backdrop-blur-md">
        {/* Market Ticker Strip */}
        <div className="hidden border-b border-white/[0.06] bg-black/50 px-4 py-1 sm:block text-[11px] font-mono text-slate-400 tabular-nums">
          <div className="mx-auto flex max-w-7xl items-center justify-between">
            <div className="flex items-center gap-5 overflow-x-auto py-0.5">
              <span className="font-semibold text-slate-300 tracking-wider">NSE / BSE</span>

              <div className="flex items-center gap-4">
                <span className="text-slate-400" title={nifty?.status ? `Status: ${nifty.status}` : "Index feed unavailable"}>
                  NIFTY 50:{" "}
                  {nifty?.last_price != null ? (
                    <>
                      <span className={(nifty?.change_pct ?? 0) >= 0 ? "text-emerald-400 font-semibold" : "text-rose-400 font-semibold"}>
                        {nifty.last_price.toLocaleString("en-IN")}
                      </span>{" "}
                      {nifty?.change_pct != null && (
                        <span className={`text-[10px] ${(nifty.change_pct ?? 0) >= 0 ? "text-emerald-500/80" : "text-rose-500/80"}`}>
                          {nifty.change_pct >= 0 ? "+" : ""}{nifty.change_pct}%
                        </span>
                      )}
                    </>
                  ) : (
                    <span className="text-slate-500">Unavailable</span>
                  )}
                </span>
                <span className="text-slate-400" title={sensex?.status ? `Status: ${sensex.status}` : "Index feed unavailable"}>
                  SENSEX:{" "}
                  {sensex?.last_price != null ? (
                    <>
                      <span className={(sensex?.change_pct ?? 0) >= 0 ? "text-emerald-400 font-semibold" : "text-rose-400 font-semibold"}>
                        {sensex.last_price.toLocaleString("en-IN")}
                      </span>{" "}
                      {sensex?.change_pct != null && (
                        <span className={`text-[10px] ${(sensex.change_pct ?? 0) >= 0 ? "text-emerald-500/80" : "text-rose-500/80"}`}>
                          {sensex.change_pct >= 0 ? "+" : ""}{sensex.change_pct}%
                        </span>
                      )}
                    </>
                  ) : (
                    <span className="text-slate-500">Unavailable</span>
                  )}
                </span>
                <span className="text-slate-400" title={vix?.status ? `Status: ${vix.status}` : "Index feed unavailable"}>
                  INDIA VIX:{" "}
                  {vix?.last_price != null ? (
                    <>
                      <span className="text-cyan-400 font-semibold">
                        {vix.last_price.toFixed(2)}
                      </span>{" "}
                      {vix?.change_pct != null && (
                        <span className="text-cyan-500/80 text-[10px]">
                          {vix.change_pct >= 0 ? "+" : ""}{vix.change_pct}%
                        </span>
                      )}
                    </>
                  ) : (
                    <span className="text-slate-500">Unavailable</span>
                  )}
                </span>
                <span className="hidden lg:inline text-slate-400" title={bankNifty?.status ? `Status: ${bankNifty.status}` : "Index feed unavailable"}>
                  BANK NIFTY:{" "}
                  {bankNifty?.last_price != null ? (
                    <>
                      <span className={(bankNifty?.change_pct ?? 0) >= 0 ? "text-emerald-400 font-semibold" : "text-rose-400 font-semibold"}>
                        {bankNifty.last_price.toLocaleString("en-IN")}
                      </span>{" "}
                      {bankNifty?.change_pct != null && (
                        <span className={`text-[10px] ${(bankNifty.change_pct ?? 0) >= 0 ? "text-emerald-500/80" : "text-rose-500/80"}`}>
                          {bankNifty.change_pct >= 0 ? "+" : ""}{bankNifty.change_pct}%
                        </span>
                      )}
                    </>
                  ) : (
                    <span className="text-slate-500">Unavailable</span>
                  )}
                </span>
              </div>
            </div>

            <div className="flex items-center gap-3 shrink-0">
              <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-300" title={lastSyncTs ? `Last sync: ${lastSyncTs}` : undefined}>
                {marketStatus}
              </span>
              <span className="text-slate-400 font-medium">
                {timeStr || "--:--:-- IST"}
              </span>
            </div>
          </div>
        </div>

        {/* Main Navigation Bar */}
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-2 sm:px-6">
          {/* Brand Wordmark */}
          <div className="flex items-center gap-4">
            <Link href="/" className="flex items-center gap-2 group focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-cyan-400 rounded-md px-1">
              <div className="flex h-7 w-7 items-center justify-center rounded-md bg-cyan-500/10 border border-cyan-500/30 text-cyan-400 group-hover:border-cyan-400 transition">
                <Activity className="h-3.5 w-3.5" />
              </div>
              <span className="text-sm font-semibold tracking-[0.14em] text-white group-hover:text-cyan-300 transition">
                DAKOTA
              </span>
            </Link>

            {/* Desktop Navigation Links */}
            <nav className="hidden xl:flex items-center gap-0.5 pl-2">
              {NAV_LINKS.map((item) => {
                const Icon = item.icon;
                const isActive = pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href));
                const alertCount = item.href === "/watcher" && unreadAlerts > 0 ? unreadAlerts : null;

                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`relative flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-cyan-400 ${
                      isActive
                        ? "bg-white/[0.08] text-white border border-white/[0.1]"
                        : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200 border border-transparent"
                    }`}
                  >
                    <Icon className={`h-3.5 w-3.5 ${isActive ? "text-cyan-400" : "text-slate-500"}`} />
                    <span>{item.label}</span>
                    {alertCount !== null && (
                      <span className="text-[10px] px-1.5 py-0.2 rounded font-mono font-semibold bg-rose-500/20 text-rose-300 border border-rose-500/35 tabular-nums">
                        {alertCount}
                      </span>
                    )}
                  </Link>
                );
              })}
            </nav>
          </div>

          {/* Right: Alerts Bell, Search & Mobile Toggle */}
          <div className="flex items-center gap-2">
            <Link
              href="/watcher"
              aria-label="Alerts and Watcher"
              className="relative flex items-center justify-center h-8 w-8 rounded-md border border-white/[0.08] bg-[#0a0e17] text-slate-400 hover:text-white hover:border-white/20 transition focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-cyan-400"
              title="Alerts & Rules"
            >
              <Bell className="h-3.5 w-3.5" />
              {unreadAlerts > 0 && (
                <span className="absolute -top-1 -right-1 flex h-4 min-w-[16px] items-center justify-center rounded-full bg-rose-500 px-1 text-[9px] font-mono font-semibold text-white tabular-nums">
                  {unreadAlerts > 9 ? "9+" : unreadAlerts}
                </span>
              )}
            </Link>

            <button
              type="button"
              onClick={() => setPaletteOpen(true)}
              className="flex items-center gap-2.5 rounded-md border border-white/[0.08] bg-[#0a0e17] px-2.5 py-1.5 text-xs text-slate-400 hover:border-white/20 hover:text-white transition focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-cyan-400"
            >
              <Search className="h-3.5 w-3.5 text-slate-400" />
              <span className="hidden sm:inline">Search</span>
              <kbd className="hidden sm:inline-flex items-center rounded border border-white/10 bg-white/[0.04] px-1.5 py-0.5 text-[10px] font-mono text-slate-400">
                ⌘K
              </kbd>
            </button>

            <button
              type="button"
              aria-label="Toggle navigation menu"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              className="xl:hidden flex h-8 w-8 items-center justify-center rounded-md border border-white/10 bg-[#0a0e17] text-slate-400 hover:text-white"
            >
              {mobileMenuOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
          </div>
        </div>

        {/* Mobile Dropdown Navigation Drawer */}
        {mobileMenuOpen && (
          <div className="border-t border-white/10 bg-[#070b12] p-4 xl:hidden animate-in slide-in-from-top-2">
            <div className="space-y-1">
              {NAV_LINKS.map((item) => {
                const Icon = item.icon;
                const isActive = pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href));

                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={() => setMobileMenuOpen(false)}
                    className={`flex items-center justify-between rounded-xl px-3 py-2.5 text-sm font-semibold transition ${
                      isActive
                        ? "bg-cyan-500/10 text-cyan-300 border border-cyan-500/20"
                        : "text-slate-400 hover:bg-white/5 hover:text-white"
                    }`}
                  >
                    <div className="flex items-center gap-3">
                      <Icon className="h-4 w-4" />
                      <span>{item.label}</span>
                    </div>
                    <div className="flex items-center gap-2">
                      {item.href === "/watcher" && unreadAlerts > 0 && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-rose-500/20 border border-rose-500/35 font-mono text-rose-300 tabular-nums">
                          {unreadAlerts}
                        </span>
                      )}
                      <ChevronRight className="h-4 w-4 opacity-50" />
                    </div>
                  </Link>
                );
              })}
            </div>
          </div>
        )}
      </header>

      {/* Global Interactive Command Palette */}
      <CommandPalette isOpen={paletteOpen} onClose={() => setPaletteOpen(false)} />
    </>
  );
}

export default function Navbar() {
  return (
    <Suspense
      fallback={
        <div className="mb-8 w-full rounded-2xl border border-white/5 bg-[#070b12]/50 p-4 text-center">
          <div className="h-5 w-48 animate-pulse rounded bg-zinc-800 mx-auto" />
        </div>
      }
    >
      <NavbarInner />
    </Suspense>
  );
}

