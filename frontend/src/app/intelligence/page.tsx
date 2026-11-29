"use client";

import React, { useState, useEffect, useRef } from "react";
import Link from "next/link";
import Navbar from "@/components/Navbar";
import {
  Sparkles,
  Bot,
  Send,
  RefreshCw,
  FileText,
  Search,
  ShieldAlert,
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Copy,
  Check,
  Trash2,
  Plus,
  ChevronRight,
  Info,
  X,
  Flag,
  Clock,
  ArrowUpRight,
  Download,
  Printer,
  TrendingUp,
  Layers,
  Radio,
  Cpu,
  ArrowLeft,
  Activity,
  Zap,
  Scale,
  Calendar,
  FileDown,
} from "lucide-react";
import { API } from "@/lib/api";

type EvidenceItem = {
  id: string;
  type: string;
  title: string;
  snippet: string;
  source_name: string;
  source_url: string | null;
  entity_id: string | null;
  published_at: string | null;
  confidence: number;
  verified: boolean;
  observation_type: string;
  metadata?: Record<string, any>;
};

type Citation = {
  index: number;
  evidence_id: string;
  label: string;
  source_name: string;
  source_url: string | null;
  snippet: string;
  observation_type: string;
};

type ClaimFinding = {
  id: string;
  claim: string;
  status: string;
  supporting_evidence_ids: string[];
  severity: string;
  confidence: number;
};

type ComponentResult = {
  component_name: string;
  status: "PENDING" | "RUNNING" | "COMPLETED" | "PARTIAL_RESULT" | "FAILED" | "UNAVAILABLE" | "CACHED";
  execution_device: string | null;
  model_version_or_id: string | null;
  latency_ms: number;
  is_cached: boolean;
  error_message: string | null;
  data: Record<string, any>;
};

type UnifiedResearchResult = {
  research_id: string;
  ticker: string;
  company_name: string;
  query: string;
  as_of_date: string | null;
  created_at_utc: string;
  overall_status: string;
  components: Record<string, ComponentResult>;
  executive_summary: string;
  ai_synthesis: string;
  key_findings: ClaimFinding[];
  distinctions: Record<string, string>;
  limitations: string[];
  evidence_items: EvidenceItem[];
  source_list: Array<{
    id: string;
    name: string;
    type: string;
    url: string | null;
    confidence: number;
    verified: boolean;
    observation_type: string;
  }>;
  pdf_download_url: string | null;
};

type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  evidence?: EvidenceItem[];
  findings?: ClaimFinding[];
  contradictions?: string[];
  followups?: string[];
  confidence_score?: number;
  provider?: any;
  telemetry?: any;
  created_at?: string;
  isStreaming?: boolean;
};

type Conversation = {
  id: string;
  title: string;
  updated_at: string;
};

type SearchResult = {
  id: string;
  type: string;
  title: string;
  subtitle: string;
  snippet: string;
  score: number | null;
  band: string | null;
  url: string | null;
};

const SAMPLE_PROMPTS = [
  "Summarize the most important news and risk changes affecting my watchlist.",
  "Which stocks on my watchlist are approaching my target prices?",
  "Summarize the key news and forensic risks affecting VARANIUM.",
  "Why did this stock's risk score change?",
  "Find connections between promotional tips and recent market moves.",
  "Generate a comprehensive intelligence brief for RELIANCE.",
];

export default function IntelligencePage() {
  const [activeTab, setActiveTab] = useState<"research" | "copilot" | "search" | "report">("research");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [currentConversationId, setCurrentConversationId] = useState<string>("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [inputQuery, setInputQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [activeTickerContext, setActiveTickerContext] = useState("");
  const [systemStatus, setSystemStatus] = useState<any>(null);

  // Unified Multi-Model Research state
  const [researchTicker, setResearchTicker] = useState("INFY");
  const [researchQuery, setResearchQuery] = useState(
    "Synthesize quantitative surveillance indicators, JAV causal linguistic evidence, Dakota 5-pillar risk score, and official regulatory orders."
  );
  const [researchAsOfDate, setResearchAsOfDate] = useState("");
  const [includeQn, setIncludeQn] = useState(true);
  const [includeJav, setIncludeJav] = useState(true);
  const [includeRiskEngine, setIncludeRiskEngine] = useState(true);
  const [includeRegulatoryEvidence, setIncludeRegulatoryEvidence] = useState(true);
  const [javClaimOverride, setJavClaimOverride] = useState("");
  const [researchLoading, setResearchLoading] = useState(false);
  const [researchResult, setResearchResult] = useState<UnifiedResearchResult | null>(null);
  const [researchError, setResearchError] = useState<string | null>(null);
  const [showRawLogits, setShowRawLogits] = useState(false);

  // Evidence Inspector drawer state
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [activeEvidenceList, setActiveEvidenceList] = useState<EvidenceItem[]>([]);
  const [selectedEvidenceItem, setSelectedEvidenceItem] = useState<EvidenceItem | null>(null);

  // Feedback modal
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedbackItemTarget, setFeedbackItemTarget] = useState<EvidenceItem | null>(null);
  const [feedbackNotes, setFeedbackNotes] = useState("");
  const [feedbackSent, setFeedbackSent] = useState(false);

  // Search state
  const [searchQuery, setSearchQuery] = useState("");
  const [searchFilterType, setSearchFilterType] = useState("");
  const [searchBand, setSearchBand] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [searchLoading, setSearchLoading] = useState(false);

  // Report Generator state
  const [reportTicker, setReportTicker] = useState("VARANIUM");
  const [reportType, setReportType] = useState("company_brief");
  const [generatedReport, setGeneratedReport] = useState<any>(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [copiedReport, setCopiedReport] = useState(false);

  // Copy message state
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Diagnostics modal state
  const [diagOpen, setDiagOpen] = useState(false);
  const [diagLoading, setDiagLoading] = useState(false);
  const [diagData, setDiagData] = useState<any>(null);

  const messagesEndRef = useRef<HTMLDivElement>(null);

  async function handleRunResearch() {
    const sym = researchTicker.trim().toUpperCase();
    if (!sym || researchLoading) return;
    setResearchLoading(true);
    setResearchError(null);
    try {
      const res = await fetch(`${API}/api/intelligence/research`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: sym,
          query: researchQuery,
          as_of_date: researchAsOfDate.trim() || null,
          include_qn: includeQn,
          include_jav: includeJav,
          include_risk_engine: includeRiskEngine,
          include_regulatory_evidence: includeRegulatoryEvidence,
          include_ai_synthesis: true,
          claim_or_text_override: includeJav && javClaimOverride.trim() ? javClaimOverride.trim() : null,
          bypass_cache: true,
        }),
      });
      if (!res.ok) {
        const errText = await res.text();
        throw new Error(`HTTP ${res.status}: ${errText}`);
      }
      const data = await res.json();
      setResearchResult(data);
    } catch (err: any) {
      setResearchError(err?.message || "Failed to execute unified research");
    } finally {
      setResearchLoading(false);
    }
  }

  // Load system status & conversations on mount + support ?tab=copilot
  useEffect(() => {
    if (typeof window !== "undefined") {
      const search = new URLSearchParams(window.location.search);
      const tabParam = search.get("tab");
      if (tabParam === "copilot" || tabParam === "research" || tabParam === "search" || tabParam === "report") {
        setActiveTab(tabParam);
      }
      const qParam = search.get("q");
      if (qParam && qParam.trim()) {
        setInputQuery(qParam.trim());
      }
    }
    fetchSystemStatus();
    loadConversations();
  }, []);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  async function fetchSystemStatus() {
    try {
      const res = await fetch(`${API}/api/intelligence/status`);
      if (res.ok) {
        const data = await res.json();
        setSystemStatus(data);
      }
    } catch {
      // ignore
    }
  }

  async function openDiagnostics() {
    setDiagOpen(true);
    setDiagLoading(true);
    try {
      const res = await fetch(`${API}/api/intelligence/test-provider`);
      if (res.ok) {
        const data = await res.json();
        setDiagData(data);
      }
    } catch {
      // ignore
    } finally {
      setDiagLoading(false);
    }
  }

  async function loadConversations() {
    try {
      const res = await fetch(`${API}/api/intelligence/conversations`);
      if (res.ok) {
        const data = await res.json();
        const items = data.conversations || [];
        setConversations(items);
        if (items.length > 0 && !currentConversationId) {
          selectConversation(items[0].id);
        }
      }
    } catch {
      // ignore
    }
  }

  async function selectConversation(cid: string) {
    setCurrentConversationId(cid);
    try {
      const res = await fetch(`${API}/api/intelligence/conversations/${cid}`);
      if (res.ok) {
        const data = await res.json();
        setMessages(data.messages || []);
      }
    } catch {
      // ignore
    }
  }

  async function startNewSession() {
    try {
      const res = await fetch(`${API}/api/intelligence/conversations`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "New Intelligence Session" }),
      });
      if (res.ok) {
        const data = await res.json();
        setConversations((prev) => [data, ...prev]);
        setCurrentConversationId(data.id);
        setMessages([]);
      }
    } catch {
      const tempId = "session_" + Date.now();
      setCurrentConversationId(tempId);
      setMessages([]);
    }
  }

  async function deleteSession(cid: string, e: React.MouseEvent) {
    e.stopPropagation();
    try {
      await fetch(`${API}/api/intelligence/conversations/${cid}`, { method: "DELETE" });
      setConversations((prev) => prev.filter((c) => c.id !== cid));
      if (currentConversationId === cid) {
        setMessages([]);
        setCurrentConversationId("");
      }
    } catch {
      // ignore
    }
  }

  async function handleSendMessage(overrideQuery?: string) {
    const q = (overrideQuery || inputQuery).trim();
    if (!q || loading) return;

    setInputQuery("");
    const userMsg: Message = {
      id: "u_" + Date.now(),
      role: "user",
      content: q,
      created_at: new Date().toISOString(),
    };

    setMessages((prev) => [...prev, userMsg]);
    setLoading(true);

    const assistantMsgId = "a_" + Date.now();
    const assistantMsgPlaceholder: Message = {
      id: assistantMsgId,
      role: "assistant",
      content: "",
      isStreaming: true,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, assistantMsgPlaceholder]);

    try {
      // Try SSE stream
      const streamUrl = `${API}/api/intelligence/query/stream?query=${encodeURIComponent(q)}${
        currentConversationId ? `&conversation_id=${currentConversationId}` : ""
      }${activeTickerContext ? `&ticker=${encodeURIComponent(activeTickerContext)}` : ""}`;

      const response = await fetch(streamUrl);

      if (!response.ok || !response.body) {
        // Fallback to synchronous endpoint
        const fallbackRes = await fetch(`${API}/api/intelligence/query`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            query: q,
            conversation_id: currentConversationId || undefined,
            active_context: activeTickerContext ? { ticker: activeTickerContext } : {},
          }),
        });
        if (!fallbackRes.ok) {
          throw new Error(`HTTP ${fallbackRes.status}: ${await fallbackRes.text()}`);
        }
        const fbData = await fallbackRes.json();
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: fbData.detailed_text,
                  citations: fbData.citations,
                  evidence: fbData.evidence_items,
                  findings: fbData.findings,
                  contradictions: fbData.contradictions,
                  followups: fbData.suggested_followups,
                  confidence_score: fbData.confidence_score,
                  provider: fbData.provider_info,
                  telemetry: fbData.provider_info?.telemetry,
                  isStreaming: false,
                }
              : m
          )
        );
        if (fbData.evidence_items?.length) {
          setActiveEvidenceList(fbData.evidence_items);
        }
        setLoading(false);
        fetchSystemStatus();
        loadConversations();
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let accumulated = "";
      let sseBuffer = "";
      let retrievedEvidence: EvidenceItem[] = [];

      const handleSseLine = (rawLine: string) => {
        const line = rawLine.trimEnd();
        if (!line.startsWith("data: ")) return;
        const payloadStr = line.slice(6).trim();
        if (!payloadStr) return;
        const data = JSON.parse(payloadStr);
        if (data.type === "retrieval_complete") {
          retrievedEvidence = data.evidence_items || [];
          setActiveEvidenceList(retrievedEvidence);
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? { ...m, evidence: retrievedEvidence, provider: data.provider }
                : m
            )
          );
        } else if (data.type === "content_chunk") {
          accumulated += data.chunk;
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId ? { ...m, content: accumulated } : m
            )
          );
        } else if (data.type === "error") {
          throw new Error(data.error || "Streaming AI error");
        } else if (data.type === "done") {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    content: accumulated,
                    citations: data.citations,
                    findings: data.findings,
                    contradictions: data.contradictions,
                    followups: data.followups,
                    provider: data.provider || m.provider,
                    telemetry: data.telemetry || data.provider?.telemetry || m.telemetry,
                    isStreaming: false,
                  }
                : m
            )
          );
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        sseBuffer += decoder.decode(value, { stream: true });
        const lines = sseBuffer.split("\n");
        sseBuffer = lines.pop() ?? "";

        for (const line of lines) {
          try {
            handleSseLine(line);
          } catch (lineErr: any) {
            if (lineErr?.message && !String(lineErr.message).includes("JSON")) {
              throw lineErr;
            }
          }
        }
      }

      if (sseBuffer.trim()) {
        try {
          handleSseLine(sseBuffer);
        } catch {
          // ignore trailing partial frame
        }
      }

      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId && m.isStreaming ? { ...m, content: accumulated, isStreaming: false } : m
        )
      );
      fetchSystemStatus();
      loadConversations();
    } catch (err: any) {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId
            ? {
                ...m,
                content: `⚠️ Connection notice: ${err?.message || "Could not complete request."}`,
                isStreaming: false,
              }
            : m
        )
      );
    } finally {
      setLoading(false);
    }
  }

  function openInspectorWithEvidence(evidenceList: EvidenceItem[], specificItem?: EvidenceItem) {
    setActiveEvidenceList(evidenceList);
    setSelectedEvidenceItem(specificItem || evidenceList[0] || null);
    setInspectorOpen(true);
  }

  function handleCitationClick(label: string, evidenceList?: EvidenceItem[]) {
    const tag = label.replace(/[\[\]]/g, "");
    const list = evidenceList || activeEvidenceList;
    const target = list.find((e) => e.id === tag);
    if (target) {
      openInspectorWithEvidence(list, target);
    } else if (list.length > 0) {
      openInspectorWithEvidence(list, list[0]);
    }
  }

  function copyToClipboard(text: string, id: string) {
    navigator.clipboard.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 2000);
  }

  // Cross-module search execution
  async function handleSearch(e?: React.FormEvent) {
    if (e) e.preventDefault();
    if (!searchQuery.trim()) return;

    setSearchLoading(true);
    try {
      const params = new URLSearchParams({
        search: searchQuery.trim(),
        types: searchFilterType,
        band: searchBand,
        limit: "15",
      });
      const res = await fetch(`${API}/api/intelligence/search?${params.toString()}`);
      if (res.ok) {
        const data = await res.json();
        setSearchResults(data.results || []);
      }
    } catch {
      // ignore
    } finally {
      setSearchLoading(false);
    }
  }

  // Report Generator execution
  async function handleGenerateReport() {
    setReportLoading(true);
    try {
      const res = await fetch(`${API}/api/intelligence/report`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: reportTicker.trim().toUpperCase(),
          report_type: reportType,
        }),
      });
      if (res.ok) {
        const data = await res.json();
        setGeneratedReport(data);
      }
    } catch {
      // ignore
    } finally {
      setReportLoading(false);
    }
  }

  async function submitFeedback() {
    if (!feedbackItemTarget) return;
    try {
      await fetch(`${API}/api/intelligence/feedback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answer_id: feedbackItemTarget.id,
          query: feedbackItemTarget.title,
          feedback_type: "citation_issue",
          notes: feedbackNotes,
        }),
      });
      setFeedbackSent(true);
      setTimeout(() => {
        setFeedbackOpen(false);
        setFeedbackSent(false);
        setFeedbackNotes("");
      }, 1500);
    } catch {
      // ignore
    }
  }

  return (
    <div className="flex min-h-screen flex-col bg-[#05070a] text-slate-100 font-sans">
      <Navbar />
      <div className="flex h-[calc(100vh-64px)] w-full flex-col overflow-hidden">
        {/* Top Intelligence Banner */}
        <div className="flex items-center justify-between border-b border-white/[0.08] bg-[#070b12]/90 px-4 py-2 backdrop-blur-md shrink-0">
          <div className="flex items-center gap-3">
            {/* Back to Dashboard Button */}
            <Link
              href="/"
              className="flex items-center gap-1.5 rounded-lg border border-white/[0.1] bg-white/[0.04] px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:bg-white/[0.08] hover:text-white transition-all shadow-sm group"
              title="Return to Main Dakota Terminal & Overview"
            >
              <ArrowLeft className="h-3.5 w-3.5 text-cyan-400 group-hover:-translate-x-0.5 transition-transform" />
              <span>Back to Dashboard</span>
            </Link>

            <div className="h-4 w-px bg-white/[0.1] hidden sm:block" />

            <div className="flex items-center gap-2.5">
              <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-tr from-cyan-600 to-indigo-600 shadow-lg shadow-cyan-500/20">
                <Cpu className="h-3.5 w-3.5 text-white" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold tracking-wider text-white">INTELLIGENCE CORE</span>
                  {systemStatus?.provider?.is_live ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[9px] font-mono font-bold text-emerald-400 border border-emerald-500/30">
                      <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
                      REAL AI ACTIVE
                    </span>
                  ) : (
                    <span className="rounded-full bg-cyan-500/10 px-2 py-0.5 text-[9px] font-mono font-semibold text-cyan-400 border border-cyan-500/20">
                      GROUNDED
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2 text-[10px] text-slate-400 font-mono">
                  <span>
                    Provider:{" "}
                    <span className="text-cyan-300 font-medium">
                      {systemStatus?.provider?.provider === "local_qwen_gpu"
                        ? `Local Qwen3.5-9B (${systemStatus?.provider?.device_name || "RTX 4060 GPU"})`
                        : systemStatus?.provider?.provider === "mesh_api"
                        ? `Mesh API (${systemStatus?.provider?.model || "google/gemini-2.5-flash"})`
                        : systemStatus?.provider?.provider === "google_gemini"
                        ? `Google Gemini (${systemStatus?.provider?.model || "gemini-3.8-flash"})`
                        : "Grounded Synthesizer"}
                    </span>
                  </span>
                  <button
                    onClick={openDiagnostics}
                    className="inline-flex items-center gap-1 rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 text-[9px] font-sans font-semibold text-cyan-300 hover:bg-cyan-500/20 transition-all cursor-pointer"
                    title="Inspect Mesh API & Gemini connection parameters"
                  >
                    <Activity className="h-2.5 w-2.5" />
                    Diagnostics / Check Mesh
                  </button>
                </div>
              </div>
            </div>
          </div>

        {/* View Switcher Tabs */}
        <div className="flex items-center gap-1 rounded-lg border border-white/[0.08] bg-black/40 p-1">
          <button
            onClick={() => setActiveTab("research")}
            className={`flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-all ${
              activeTab === "research"
                ? "bg-cyan-500/20 text-cyan-300 shadow-sm border border-cyan-500/30 font-bold"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <Layers className="h-3.5 w-3.5 text-cyan-400" />
            <span>Unified Research</span>
            <span className="rounded bg-cyan-500/20 px-1 py-0.2 text-[9px] font-mono font-bold text-cyan-300">
              MULTI-MODEL
            </span>
          </button>
          <button
            onClick={() => setActiveTab("copilot")}
            className={`flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-all ${
              activeTab === "copilot"
                ? "bg-cyan-500/20 text-cyan-300 shadow-sm border border-cyan-500/30"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <Bot className="h-3.5 w-3.5" />
            AI Copilot
          </button>
          <button
            onClick={() => setActiveTab("search")}
            className={`flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-all ${
              activeTab === "search"
                ? "bg-cyan-500/20 text-cyan-300 shadow-sm border border-cyan-500/30"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <Search className="h-3.5 w-3.5" />
            Cross-Module Search
          </button>
          <button
            onClick={() => setActiveTab("report")}
            className={`flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-all ${
              activeTab === "report"
                ? "bg-cyan-500/20 text-cyan-300 shadow-sm border border-cyan-500/30"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <FileText className="h-3.5 w-3.5" />
            Intelligence Reports
          </button>
        </div>

        {/* Quick Context Filter */}
        <div className="hidden sm:flex items-center gap-2 text-xs">
          <span className="text-slate-400">Focus Security:</span>
          <input
            type="text"
            placeholder="e.g. VARANIUM"
            value={activeTickerContext}
            onChange={(e) => {
              const val = e.target.value.toUpperCase();
              setActiveTickerContext(val);
              setResearchTicker(val);
            }}
            className="w-28 rounded border border-white/10 bg-white/[0.03] px-2 py-0.5 font-mono text-xs text-white placeholder-slate-600 focus:border-cyan-500/50 focus:outline-none"
          />
        </div>
      </div>

      {/* Unified AI Copilot Architecture Banner */}
      <div className="flex flex-wrap items-center justify-between border-b border-white/[0.06] bg-[#060a12] px-4 py-1.5 text-xs font-mono text-slate-400 shrink-0">
        <div className="flex items-center gap-2">
          <Sparkles className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
          <span>
            <strong className="text-slate-200">Unified Research Terminal:</strong> Orchestrating Grounded RAG, JAV Causal LLM (RTX 4060 GPU), QN Quantitative Surveillance, 5-Pillar Risk Engine & Institutional PDF Export.
          </span>
        </div>
        <div className="flex items-center gap-3 ml-auto">
          <Link
            href="/surveillance"
            className="inline-flex items-center gap-1 text-[11px] font-bold text-cyan-400 hover:text-cyan-300 transition-colors shrink-0"
          >
            <span>Surveillance Terminal</span>
            <ChevronRight className="h-3 w-3" />
          </Link>
          <Link
            href="/stocks"
            className="inline-flex items-center gap-1 text-[11px] font-bold text-slate-400 hover:text-slate-300 transition-colors shrink-0"
          >
            <span>Stocks Screener</span>
            <ChevronRight className="h-3 w-3" />
          </Link>
        </div>
      </div>

      {/* Main Content Area */}
      <div className="flex flex-1 overflow-hidden">
        {/* ========================================================================= */}
        {/* TAB 0: UNIFIED RESEARCH WORKBENCH */}
        {/* ========================================================================= */}
        {activeTab === "research" && (
          <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-6 max-w-7xl mx-auto w-full">
            {/* Header Card */}
            <div className="rounded-2xl border border-white/10 bg-gradient-to-r from-cyan-950/30 via-[#070e1b] to-indigo-950/30 p-5 shadow-xl">
              <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="rounded-full bg-cyan-500/15 border border-cyan-500/30 px-2.5 py-0.5 text-[10px] font-mono font-bold text-cyan-400">
                      CENTRAL RESEARCH ORCHESTRATION
                    </span>
                    <span className="text-xs text-slate-400 font-mono">Multi-Model Investigation Engine</span>
                  </div>
                  <h2 className="text-lg font-bold text-white mt-1">
                    Unified Multi-Model Stock Research & Evidence Synthesis
                  </h2>
                  <p className="text-xs text-slate-300 max-w-3xl mt-1">
                    Simultaneously execute Model 1 (QN Microstructure Anomaly Random Forest), Model 2 (JAV Causal LLM Answer-Boundary Logits on NVIDIA RTX 4060 GPU), Dakota 5-Pillar Deterministic Risk Engine, and verified regulatory evidence into an institutional forensic dossier.
                  </p>
                </div>
                {researchResult && (
                  <div className="flex items-center gap-2 shrink-0">
                    <a
                      href={`${API}${researchResult.pdf_download_url}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-cyan-500 to-indigo-600 px-4 py-2 text-xs font-bold text-white shadow-lg shadow-cyan-500/25 hover:from-cyan-400 hover:to-indigo-500 transition-all cursor-pointer"
                    >
                      <Download className="h-4 w-4" />
                      <span>Download Research PDF</span>
                    </a>
                  </div>
                )}
              </div>
            </div>

            {/* Input Configuration & Component Toggles */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
              {/* Left Column: Scope, Ticker, As-Of Date, Objective */}
              <div className="lg:col-span-6 rounded-2xl border border-white/10 bg-[#070b14] p-5 space-y-4">
                <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
                  <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-cyan-400 flex items-center gap-2">
                    <TrendingUp className="h-4 w-4" />
                    <span>Target Security & Historical Scope</span>
                  </h3>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[11px] font-semibold text-slate-300 mb-1">
                      Equity Ticker Symbol:
                    </label>
                    <input
                      type="text"
                      value={researchTicker}
                      onChange={(e) => setResearchTicker(e.target.value.toUpperCase())}
                      placeholder="e.g. INFY, VARANIUM, CLOUD"
                      className="w-full rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2 font-mono text-sm text-white placeholder-slate-600 focus:border-cyan-500 focus:outline-none"
                    />
                    <div className="flex flex-wrap gap-1 mt-2">
                      {["INFY", "CLOUD", "VARANIUM", "RELIANCE", "DRONACHRYA"].map((t) => (
                        <button
                          key={t}
                          onClick={() => setResearchTicker(t)}
                          className={`rounded px-2 py-0.5 text-[10px] font-mono transition-colors ${
                            researchTicker === t
                              ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                              : "bg-white/[0.04] text-slate-400 hover:text-white"
                          }`}
                        >
                          {t}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div>
                    <label className="block text-[11px] font-semibold text-slate-300 mb-1">
                      Historical As-Of Date (Optional):
                    </label>
                    <input
                      type="text"
                      value={researchAsOfDate}
                      onChange={(e) => setResearchAsOfDate(e.target.value)}
                      placeholder="YYYY-MM-DD (e.g. 2026-04-15)"
                      className="w-full rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2 font-mono text-sm text-white placeholder-slate-600 focus:border-cyan-500 focus:outline-none"
                    />
                    <div className="flex flex-wrap gap-1 mt-2">
                      <button
                        onClick={() => setResearchAsOfDate("")}
                        className={`rounded px-2 py-0.5 text-[10px] font-mono transition-colors ${
                          !researchAsOfDate
                            ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                            : "bg-white/[0.04] text-slate-400 hover:text-white"
                        }`}
                      >
                        Live Session
                      </button>
                      <button
                        onClick={() => setResearchAsOfDate("2026-04-15")}
                        className={`rounded px-2 py-0.5 text-[10px] font-mono transition-colors ${
                          researchAsOfDate === "2026-04-15"
                            ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                            : "bg-white/[0.04] text-slate-400 hover:text-white"
                        }`}
                      >
                        2026-04-15
                      </button>
                    </div>
                  </div>
                </div>

                <div>
                  <label className="block text-[11px] font-semibold text-slate-300 mb-1">
                    Research Objective / Specific Question:
                  </label>
                  <textarea
                    value={researchQuery}
                    onChange={(e) => setResearchQuery(e.target.value)}
                    rows={3}
                    placeholder="Describe specific questions, allegations, or areas of focus..."
                    className="w-full rounded-lg border border-white/10 bg-white/[0.02] p-2.5 text-xs text-white placeholder-slate-600 focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>

              {/* Right Column: Multi-Model Component Selection */}
              <div className="lg:col-span-6 rounded-2xl border border-white/10 bg-[#070b14] p-5 space-y-3">
                <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
                  <h3 className="text-xs font-mono font-bold uppercase tracking-wider text-cyan-400 flex items-center gap-2">
                    <Cpu className="h-4 w-4" />
                    <span>Analytical Components to Orchestrate</span>
                  </h3>
                  <span className="text-[10px] font-mono text-slate-400">Isolated Execution</span>
                </div>

                <div className="space-y-2">
                  {/* QN Model */}
                  <label className="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 hover:bg-white/[0.04] transition-colors cursor-pointer">
                    <input
                      type="checkbox"
                      checked={includeQn}
                      onChange={(e) => setIncludeQn(e.target.checked)}
                      className="mt-0.5 rounded text-cyan-500 focus:ring-0"
                    />
                    <div className="flex-1 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-white">Model 1: QN Quantitative Surveillance</span>
                        <span className="rounded bg-cyan-500/10 px-1.5 py-0.2 text-[9px] font-mono font-bold text-cyan-400">
                          CALIBRATED RF
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-400 mt-0.5">
                        Evaluates 32 orderbook microstructure features to compute statistical anomalous pattern probability and threshold alert.
                      </p>
                    </div>
                  </label>

                  {/* JAV Causal Model */}
                  <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 hover:bg-white/[0.04] transition-colors">
                    <label className="flex items-start gap-3 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={includeJav}
                        onChange={(e) => setIncludeJav(e.target.checked)}
                        className="mt-0.5 rounded text-indigo-500 focus:ring-0"
                      />
                      <div className="flex-1 text-xs">
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-white">Model 2: JAV Linguistic Causal Intelligence</span>
                          <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[9px] font-mono font-bold text-indigo-400">
                            RTX 4060 GPU
                          </span>
                        </div>
                        <p className="text-[11px] text-slate-400 mt-0.5">
                          Runs causal logit evaluation on Qwen3.5-9B NF4 over answer-boundary tokens (0 autoregressive tokens generated).
                        </p>
                      </div>
                    </label>
                    {includeJav && (
                      <div className="mt-2.5 pl-6 border-t border-white/[0.06] pt-2">
                        <label className="block text-[10px] font-mono text-indigo-300 mb-1">
                          Supporting Narrative / Claim to Evaluate (Leave blank to use latest news/regulatory order):
                        </label>
                        <input
                          type="text"
                          value={javClaimOverride}
                          onChange={(e) => setJavClaimOverride(e.target.value)}
                          placeholder="e.g. Unannounced acquisition talks leaked by promoter insiders"
                          className="w-full rounded border border-indigo-500/30 bg-indigo-950/20 px-2.5 py-1 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-400 font-sans"
                        />
                      </div>
                    )}
                  </div>

                  {/* 5-Pillar Risk Engine */}
                  <label className="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 hover:bg-white/[0.04] transition-colors cursor-pointer">
                    <input
                      type="checkbox"
                      checked={includeRiskEngine}
                      onChange={(e) => setIncludeRiskEngine(e.target.checked)}
                      className="mt-0.5 rounded text-cyan-500 focus:ring-0"
                    />
                    <div className="flex-1 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-white">Dakota 5-Pillar Deterministic Risk Engine</span>
                        <span className="rounded bg-emerald-500/10 px-1.5 py-0.2 text-[9px] font-mono font-bold text-emerald-400">
                          0-100 SCORE
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-400 mt-0.5">
                        Deterministic scoring across Promoter Integrity, Market Footprint, Coordination, Financial Integrity, and Structure.
                      </p>
                    </div>
                  </label>

                  {/* Regulatory Evidence */}
                  <label className="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 hover:bg-white/[0.04] transition-colors cursor-pointer">
                    <input
                      type="checkbox"
                      checked={includeRegulatoryEvidence}
                      onChange={(e) => setIncludeRegulatoryEvidence(e.target.checked)}
                      className="mt-0.5 rounded text-cyan-500 focus:ring-0"
                    />
                    <div className="flex-1 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-white">Official Regulatory Evidence Registry</span>
                        <span className="rounded bg-amber-500/10 px-1.5 py-0.2 text-[9px] font-mono font-bold text-amber-400">
                          SEBI / EXCHANGES
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-400 mt-0.5">
                        Official SEBI final/interim enforcement orders, SAT rulings, and exchange surveillance circulars.
                      </p>
                    </div>
                  </label>
                </div>
              </div>
            </div>

            {/* Execute Button & Component Status Row */}
            <div className="flex flex-col sm:flex-row items-center justify-between gap-4 rounded-xl border border-white/10 bg-[#070b14] p-4">
              <button
                onClick={handleRunResearch}
                disabled={researchLoading || !researchTicker.trim()}
                className="w-full sm:w-auto flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-cyan-600 via-indigo-600 to-cyan-500 px-6 py-2.5 text-xs font-bold text-white shadow-lg shadow-cyan-500/25 hover:from-cyan-500 hover:to-indigo-500 transition-all disabled:opacity-50 cursor-pointer"
              >
                {researchLoading ? (
                  <>
                    <RefreshCw className="h-4 w-4 animate-spin" />
                    <span>Orchestrating Multi-Model Analysis...</span>
                  </>
                ) : (
                  <>
                    <Sparkles className="h-4 w-4" />
                    <span>Run Unified Research Analysis</span>
                  </>
                )}
              </button>

              {/* Status indicators */}
              <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
                <span className="text-slate-400 text-[11px]">Subsystem Status:</span>
                <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                  researchLoading && includeQn ? "bg-cyan-500/20 text-cyan-400 border border-cyan-500/30 animate-pulse" :
                  researchResult?.components?.qn_surveillance?.status === "COMPLETED" ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30" :
                  researchResult?.components?.qn_surveillance?.status === "FAILED" ? "bg-rose-500/15 text-rose-400" :
                  "bg-white/[0.04] text-slate-400"
                }`}>
                  QN: {researchLoading && includeQn ? "RUNNING" : researchResult?.components?.qn_surveillance?.status || (includeQn ? "READY" : "OFF")}
                </span>

                <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                  researchLoading && includeJav ? "bg-indigo-500/20 text-indigo-400 border border-indigo-500/30 animate-pulse" :
                  researchResult?.components?.jav_intelligence?.status === "COMPLETED" ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30" :
                  researchResult?.components?.jav_intelligence?.status === "FAILED" ? "bg-rose-500/15 text-rose-400" :
                  researchResult?.components?.jav_intelligence?.status === "UNAVAILABLE" ? "bg-amber-500/15 text-amber-400" :
                  "bg-white/[0.04] text-slate-400"
                }`}>
                  JAV (RTX 4060): {researchLoading && includeJav ? "CUDA PASS" : researchResult?.components?.jav_intelligence?.status || (includeJav ? "OPTED-IN" : "OFF")}
                </span>

                <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                  researchResult?.components?.risk_engine?.status === "COMPLETED" ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30" :
                  "bg-white/[0.04] text-slate-400"
                }`}>
                  5-PILLAR: {researchResult?.components?.risk_engine?.status || "READY"}
                </span>

                <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                  researchResult?.components?.regulatory_evidence?.status === "COMPLETED" ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30" :
                  "bg-white/[0.04] text-slate-400"
                }`}>
                  REGISTRY: {researchResult?.components?.regulatory_evidence?.status || "READY"}
                </span>
              </div>
            </div>

            {/* Error Message */}
            {researchError && (
              <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-300 flex items-center gap-3">
                <AlertTriangle className="h-5 w-5 text-rose-400 shrink-0" />
                <span>{researchError}</span>
              </div>
            )}

            {/* ========================================================================= */}
            {/* UNIFIED RESEARCH RESULTS VIEW */}
            {/* ========================================================================= */}
            {researchResult && (
              <div className="space-y-6">
                {/* Results Header Bar */}
                <div className="rounded-2xl border border-white/10 bg-[#070b14] p-5 shadow-xl">
                  <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-white/[0.08] pb-4">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-xl font-bold text-white font-mono">{researchResult.ticker}</span>
                        <span className="text-sm text-slate-400">• {researchResult.company_name}</span>
                        <span className={`rounded-full px-2 py-0.5 text-[10px] font-mono font-bold ${
                          researchResult.overall_status === "COMPLETED" ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30" :
                          "bg-amber-500/15 text-amber-400 border border-amber-500/30"
                        }`}>
                          {researchResult.overall_status}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400 font-mono mt-1">
                        <span>Dossier ID: <code className="text-cyan-300">{researchResult.research_id}</code></span>
                        <span>• Window: <span className="text-slate-300">{researchResult.as_of_date || "Live Session"}</span></span>
                        <span>• Generated: <span className="text-slate-300">{researchResult.created_at_utc.slice(0, 16).replace("T", " ")} UTC</span></span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <a
                        href={`${API}${researchResult.pdf_download_url}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-xs font-semibold text-cyan-300 hover:bg-cyan-500/20 transition-all"
                      >
                        <Download className="h-3.5 w-3.5" />
                        <span>Export Institutional PDF</span>
                      </a>
                      <button
                        onClick={() => openInspectorWithEvidence(researchResult.evidence_items)}
                        className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-white/[0.08] transition-all"
                      >
                        <Layers className="h-3.5 w-3.5 text-cyan-400" />
                        <span>Inspect Evidence ({researchResult.evidence_items.length})</span>
                      </button>
                      <button
                        onClick={() => {
                          setActiveTab("copilot");
                          setActiveTickerContext(researchResult.ticker);
                          setInputQuery(`Analyze ${researchResult.ticker} forensic risk indicators and regulatory records.`);
                        }}
                        className="flex items-center gap-1.5 rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-3 py-1.5 text-xs font-semibold text-indigo-300 hover:bg-indigo-500/20 transition-all"
                      >
                        <Bot className="h-3.5 w-3.5" />
                        <span>Ask Copilot Follow-up</span>
                      </button>
                      <Link
                        href={`/stocks/${researchResult.ticker}`}
                        className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-white/[0.08] transition-all"
                      >
                        <TrendingUp className="h-3.5 w-3.5" />
                        <span>Stock Detail</span>
                      </Link>
                    </div>
                  </div>

                  {/* Executive Summary */}
                  <div className="mt-4">
                    <h4 className="text-xs font-mono font-bold text-cyan-400 uppercase tracking-wider mb-1.5">
                      Executive Multi-Model Synthesis:
                    </h4>
                    <p className="text-xs text-slate-200 leading-relaxed bg-white/[0.02] p-3 rounded-xl border border-white/[0.04]">
                      {researchResult.executive_summary}
                    </p>
                  </div>

                  {/* Grounded Distinctions */}
                  <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                    <div className="rounded-lg border border-white/[0.06] bg-black/30 p-2.5">
                      <div className="text-[10px] font-mono font-bold text-cyan-400 uppercase">1. QN Model vs. Proof of Manipulation</div>
                      <p className="text-[11px] text-slate-300 mt-1">{researchResult.distinctions.qn_quantitative_surveillance}</p>
                    </div>
                    <div className="rounded-lg border border-white/[0.06] bg-black/30 p-2.5">
                      <div className="text-[10px] font-mono font-bold text-indigo-400 uppercase">2. JAV Causal Stance vs. Reality</div>
                      <p className="text-[11px] text-slate-300 mt-1">{researchResult.distinctions.jav_linguistic_evaluation}</p>
                    </div>
                    <div className="rounded-lg border border-white/[0.06] bg-black/30 p-2.5">
                      <div className="text-[10px] font-mono font-bold text-emerald-400 uppercase">3. Deterministic 5-Pillar Score</div>
                      <p className="text-[11px] text-slate-300 mt-1">{researchResult.distinctions.deterministic_risk_engine}</p>
                    </div>
                    <div className="rounded-lg border border-white/[0.06] bg-black/30 p-2.5">
                      <div className="text-[10px] font-mono font-bold text-amber-400 uppercase">4. Official Regulatory Orders</div>
                      <p className="text-[11px] text-slate-300 mt-1">{researchResult.distinctions.verified_regulatory_orders}</p>
                    </div>
                  </div>
                </div>

                {/* Multi-Model Component Cards Grid */}
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
                  {/* Model 1: QN Quantitative Surveillance Card */}
                  <div className="rounded-2xl border border-cyan-500/20 bg-gradient-to-b from-[#09101c] to-[#070b14] p-5 space-y-3">
                    <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
                      <div className="flex items-center gap-2">
                        <div className="h-6 w-6 rounded-lg bg-cyan-500/20 flex items-center justify-center text-cyan-400 font-bold text-xs">
                          M1
                        </div>
                        <div>
                          <h4 className="text-xs font-bold text-white uppercase font-mono">QN Quantitative Surveillance</h4>
                          <span className="text-[10px] text-slate-400 font-mono">
                            Model: {researchResult.components?.qn_surveillance?.model_version_or_id || "v2.1-calibrated"}
                          </span>
                        </div>
                      </div>
                      <span className={`rounded-full px-2 py-0.5 text-[9px] font-mono font-bold ${
                        researchResult.components?.qn_surveillance?.data?.alert_triggered
                          ? "bg-rose-500/20 text-rose-400 border border-rose-500/30"
                          : "bg-emerald-500/20 text-emerald-400 border border-emerald-500/30"
                      }`}>
                        {researchResult.components?.qn_surveillance?.data?.alert_triggered ? "ACTIONABLE ALERT" : "BELOW THRESHOLD"}
                      </span>
                    </div>

                    {researchResult.components?.qn_surveillance?.status === "COMPLETED" ? (
                      <div className="space-y-3">
                        <div className="grid grid-cols-2 gap-2">
                          <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 text-center">
                            <span className="text-[10px] font-mono text-slate-400 uppercase">Anomaly Probability</span>
                            <div className="text-xl font-bold font-mono text-cyan-400 mt-0.5">
                              {((researchResult.components?.qn_surveillance?.data?.manipulation_probability || 0) * 100).toFixed(2)}%
                            </div>
                            <span className="text-[9px] text-slate-500 font-mono">Calibrated Random Forest</span>
                          </div>
                          <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 text-center">
                            <span className="text-[10px] font-mono text-slate-400 uppercase">Operating Threshold</span>
                            <div className="text-xl font-bold font-mono text-slate-200 mt-0.5">
                              {((researchResult.components?.qn_surveillance?.data?.effective_threshold || 0) * 100).toFixed(2)}%
                            </div>
                            <span className="text-[9px] text-slate-500 font-mono">
                              Risk Band: {researchResult.components?.qn_surveillance?.data?.risk_band || "Low"}
                            </span>
                          </div>
                        </div>

                        {researchResult.components?.qn_surveillance?.data?.top_factor_reasons && (
                          <div>
                            <span className="text-[10px] font-mono font-bold text-slate-400 uppercase">Top Microstructure Factors:</span>
                            <ul className="mt-1 space-y-1 text-xs text-slate-300">
                              {researchResult.components.qn_surveillance.data.top_factor_reasons.slice(0, 3).map((f: string, idx: number) => (
                                <li key={idx} className="flex items-start gap-1.5 text-[11px]">
                                  <span className="text-cyan-400">•</span>
                                  <span>{f}</span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}
                      </div>
                    ) : (
                      <p className="text-xs text-slate-400">{researchResult.components?.qn_surveillance?.error_message || "Not executed"}</p>
                    )}
                  </div>

                  {/* Model 2: JAV Linguistic Causal Intelligence Card */}
                  <div className="rounded-2xl border border-indigo-500/20 bg-gradient-to-b from-[#0e0e1c] to-[#070b14] p-5 space-y-3">
                    <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
                      <div className="flex items-center gap-2">
                        <div className="h-6 w-6 rounded-lg bg-indigo-500/20 flex items-center justify-center text-indigo-400 font-bold text-xs">
                          M2
                        </div>
                        <div>
                          <h4 className="text-xs font-bold text-white uppercase font-mono">JAV Linguistic Causal Intelligence</h4>
                          <span className="text-[10px] text-indigo-300 font-mono">
                            {researchResult.components?.jav_intelligence?.execution_device || "Awaiting Execution"}
                          </span>
                        </div>
                      </div>
                      <span className="rounded-full bg-indigo-500/20 px-2 py-0.5 text-[9px] font-mono font-bold text-indigo-300 border border-indigo-500/30">
                        {researchResult.components?.jav_intelligence?.status || "OMITTED"}
                      </span>
                    </div>

                    {researchResult.components?.ai_synthesis?.status === "COMPLETED" && (
                      <div className="rounded-xl border border-cyan-500/20 bg-cyan-950/15 p-2.5 text-[11px] font-mono text-cyan-200 flex flex-wrap items-center justify-between gap-2">
                        <span>AI Synthesis: {researchResult.components.ai_synthesis.execution_device}</span>
                        <span>
                          {researchResult.components.ai_synthesis.data?.tokens_generated ?? 0} tok ·{" "}
                          {researchResult.components.ai_synthesis.data?.tokens_per_second
                            ? `${Number(researchResult.components.ai_synthesis.data.tokens_per_second).toFixed(1)} tok/s`
                            : "—"}
                        </span>
                      </div>
                    )}

                    {researchResult.components?.jav_intelligence?.status === "COMPLETED" ? (
                      <div className="space-y-3">
                        <div className="flex items-center justify-between rounded-xl border border-indigo-500/20 bg-indigo-950/20 p-2.5">
                          <div>
                            <span className="text-[10px] font-mono text-indigo-300 uppercase">Winning Classification</span>
                            <div className="text-lg font-bold font-mono text-white mt-0.5">
                              {researchResult.components.jav_intelligence.data.winning_label}
                            </div>
                          </div>
                          <div className="text-right">
                            <span className="text-[10px] font-mono text-indigo-300 uppercase">Confidence Margin</span>
                            <div className="text-lg font-bold font-mono text-indigo-400 mt-0.5">
                              {((researchResult.components.jav_intelligence.data.confidence || 0) * 100).toFixed(1)}%
                            </div>
                          </div>
                        </div>

                        <div className="text-[11px] text-slate-300 bg-white/[0.02] p-2 rounded border border-white/[0.04]">
                          <span className="font-mono text-slate-400 text-[10px] block mb-0.5">Analyzed Supporting Text:</span>
                          <em>"{researchResult.components.jav_intelligence.data.analyzed_text}"</em>
                        </div>

                        {/* Probability bars */}
                        {researchResult.components.jav_intelligence.data.probabilities && (
                          <div className="space-y-1">
                            <div className="flex items-center justify-between text-[10px] font-mono text-slate-400">
                              <span>Token Distribution</span>
                              <button
                                onClick={() => setShowRawLogits(!showRawLogits)}
                                className="text-indigo-400 hover:underline cursor-pointer"
                              >
                                {showRawLogits ? "Hide Raw Logits" : "View Raw Logits"}
                              </button>
                            </div>
                            <div className="grid grid-cols-3 gap-1">
                              {Object.entries(researchResult.components.jav_intelligence.data.probabilities).map(([lbl, p]: any) => (
                                <div key={lbl} className="rounded bg-white/[0.02] p-1 border border-white/[0.04] text-[10px]">
                                  <div className="flex justify-between text-slate-400">
                                    <span className="truncate">{lbl}:</span>
                                    <span className="font-mono text-slate-200">{(p * 100).toFixed(1)}%</span>
                                  </div>
                                </div>
                              ))}
                            </div>
                            {showRawLogits && researchResult.components.jav_intelligence.data.raw_logits && (
                              <pre className="mt-1 p-2 bg-black/50 rounded font-mono text-[9px] text-indigo-300 overflow-x-auto">
                                {JSON.stringify(researchResult.components.jav_intelligence.data.raw_logits, null, 2)}
                              </pre>
                            )}
                          </div>
                        )}
                      </div>
                    ) : (
                      <p className="text-xs text-slate-400">
                        {researchResult.components?.jav_intelligence?.error_message || "JAV linguistic causal analysis was not included in this run."}
                      </p>
                    )}
                  </div>

                  {/* Model 3: Dakota 5-Pillar Deterministic Risk Engine */}
                  <div className="rounded-2xl border border-white/10 bg-[#070b14] p-5 space-y-3">
                    <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
                      <div className="flex items-center gap-2">
                        <div className="h-6 w-6 rounded-lg bg-emerald-500/20 flex items-center justify-center text-emerald-400 font-bold text-xs">
                          5P
                        </div>
                        <div>
                          <h4 className="text-xs font-bold text-white uppercase font-mono">Dakota 5-Pillar Risk Engine</h4>
                          <span className="text-[10px] text-slate-400 font-mono">Deterministic Rules (0-100)</span>
                        </div>
                      </div>
                      <span className="rounded-full bg-emerald-500/20 px-2 py-0.5 text-[9px] font-mono font-bold text-emerald-400 border border-emerald-500/30">
                        {researchResult.components?.risk_engine?.data?.band || "EVALUATED"}
                      </span>
                    </div>

                    {researchResult.components?.risk_engine?.status === "COMPLETED" ? (
                      <div className="space-y-3">
                        <div className="flex items-center justify-between bg-white/[0.02] p-2.5 rounded-xl border border-white/[0.06]">
                          <div>
                            <span className="text-[10px] font-mono text-slate-400 uppercase">Composite Forensic Score</span>
                            <div className="text-2xl font-bold font-mono text-white mt-0.5">
                              {researchResult.components.risk_engine.data.score}<span className="text-sm text-slate-400">/100</span>
                            </div>
                          </div>
                          <span className={`rounded-full px-2.5 py-1 text-xs font-mono font-bold ${
                            researchResult.components.risk_engine.data.score >= 60 ? "bg-rose-500/20 text-rose-400" :
                            researchResult.components.risk_engine.data.score >= 30 ? "bg-amber-500/20 text-amber-400" :
                            "bg-emerald-500/20 text-emerald-400"
                          }`}>
                            {researchResult.components.risk_engine.data.band} Risk
                          </span>
                        </div>

                        {researchResult.components.risk_engine.data.contributions && (
                          <div className="grid grid-cols-5 gap-1 text-[10px] font-mono text-center">
                            <div className="rounded bg-white/[0.02] p-1 border border-white/[0.04]">
                              <span className="text-slate-500 block">Promoter</span>
                              <span className="font-bold text-white">{researchResult.components.risk_engine.data.contributions.promoter || 0}</span>
                            </div>
                            <div className="rounded bg-white/[0.02] p-1 border border-white/[0.04]">
                              <span className="text-slate-500 block">Footprint</span>
                              <span className="font-bold text-white">{researchResult.components.risk_engine.data.contributions.market_footprint || 0}</span>
                            </div>
                            <div className="rounded bg-white/[0.02] p-1 border border-white/[0.04]">
                              <span className="text-slate-500 block">Coord</span>
                              <span className="font-bold text-white">{researchResult.components.risk_engine.data.contributions.coordination || 0}</span>
                            </div>
                            <div className="rounded bg-white/[0.02] p-1 border border-white/[0.04]">
                              <span className="text-slate-500 block">Financial</span>
                              <span className="font-bold text-white">{researchResult.components.risk_engine.data.contributions.financial_integrity || 0}</span>
                            </div>
                            <div className="rounded bg-white/[0.02] p-1 border border-white/[0.04]">
                              <span className="text-slate-500 block">Structure</span>
                              <span className="font-bold text-white">{researchResult.components.risk_engine.data.contributions.structure || 0}</span>
                            </div>
                          </div>
                        )}
                      </div>
                    ) : (
                      <p className="text-xs text-slate-400">{researchResult.components?.risk_engine?.error_message || "Not included"}</p>
                    )}
                  </div>

                  {/* Model 4: Official Regulatory Evidence Registry */}
                  <div className="rounded-2xl border border-white/10 bg-[#070b14] p-5 space-y-3">
                    <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
                      <div className="flex items-center gap-2">
                        <div className="h-6 w-6 rounded-lg bg-amber-500/20 flex items-center justify-center text-amber-400 font-bold text-xs">
                          REG
                        </div>
                        <div>
                          <h4 className="text-xs font-bold text-white uppercase font-mono">Official Regulatory Evidence</h4>
                          <span className="text-[10px] text-slate-400 font-mono">SEBI / BSE / NSE / SAT</span>
                        </div>
                      </div>
                      <span className="rounded-full bg-amber-500/20 px-2 py-0.5 text-[9px] font-mono font-bold text-amber-400 border border-amber-500/30">
                        {researchResult.components?.regulatory_evidence?.data?.total_records || 0} RECORD(S)
                      </span>
                    </div>

                    {researchResult.components?.regulatory_evidence?.status === "COMPLETED" ? (
                      <div className="space-y-2">
                        {researchResult.components.regulatory_evidence.data.records && researchResult.components.regulatory_evidence.data.records.length > 0 ? (
                          researchResult.components.regulatory_evidence.data.records.map((rec: any, idx: number) => (
                            <div key={idx} className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs">
                              <div className="flex items-center justify-between">
                                <span className="font-bold text-white">{rec.regulator_or_authority}</span>
                                <span className="font-mono text-[10px] text-cyan-400">{rec.order_reference || rec.event_id}</span>
                              </div>
                              <p className="text-[11px] text-slate-300 mt-1">{rec.summary}</p>
                              <div className="flex items-center justify-between text-[10px] text-slate-400 font-mono mt-1">
                                <span>Period: {rec.start_date} to {rec.end_date}</span>
                                <span>Caveats: {rec.caveats || "None"}</span>
                              </div>
                            </div>
                          ))
                        ) : (
                          <p className="text-xs text-slate-400 italic p-3 bg-white/[0.02] rounded-xl border border-white/[0.04]">
                            No formal SEBI, NSE, or BSE enforcement orders on record for {researchResult.ticker} in verified database.
                          </p>
                        )}
                      </div>
                    ) : (
                      <p className="text-xs text-slate-400">{researchResult.components?.regulatory_evidence?.error_message || "Not included"}</p>
                    )}
                  </div>
                </div>

                {/* Key Verified Findings */}
                {researchResult.key_findings && researchResult.key_findings.length > 0 && (
                  <div className="rounded-2xl border border-white/10 bg-[#070b14] p-5">
                    <h4 className="text-xs font-mono font-bold text-cyan-400 uppercase tracking-wider mb-3">
                      Key Verified Findings & Evidence Citations
                    </h4>
                    <div className="space-y-2">
                      {researchResult.key_findings.map((f, i) => (
                        <div key={i} className="flex items-start gap-2 bg-white/[0.02] p-2.5 rounded-lg border border-white/[0.04]">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-mono font-bold ${
                              f.severity === "critical" || f.severity === "high"
                                ? "bg-rose-500/15 text-rose-400 border border-rose-500/30"
                                : f.severity === "medium"
                                ? "bg-amber-500/15 text-amber-400"
                                : "bg-emerald-500/15 text-emerald-400"
                            }`}
                          >
                            {f.severity.toUpperCase()}
                          </span>
                          <span className="text-xs text-slate-200 flex-1">{f.claim}</span>
                          {f.supporting_evidence_ids && (
                            <span className="font-mono text-[10px] text-cyan-400">
                              {f.supporting_evidence_ids.map(id => `[${id}]`).join(" ")}
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* ========================================================================= */}
        {/* TAB 1: COPILOT WORKBENCH */}
        {/* ========================================================================= */}
        {activeTab === "copilot" && (
          <div className="flex flex-1 overflow-hidden">
            {/* Sidebar: Conversation History & Prompts */}
            <div className="hidden md:flex w-72 flex-col border-r border-white/[0.08] bg-[#070b12]/50 p-3 shrink-0">
              <button
                onClick={startNewSession}
                className="flex items-center justify-center gap-2 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-xs font-semibold text-cyan-300 transition-all hover:bg-cyan-500/20"
              >
                <Plus className="h-4 w-4" />
                New Investigation Session
              </button>

              <div className="mt-4 text-[11px] font-mono font-semibold text-slate-500 uppercase tracking-wider">
                Prior Sessions
              </div>
              <div className="mt-2 flex-1 overflow-y-auto space-y-1">
                {conversations.length === 0 ? (
                  <div className="text-center py-4 text-xs text-slate-600">No prior sessions</div>
                ) : (
                  conversations.map((c) => (
                    <div
                      key={c.id}
                      onClick={() => selectConversation(c.id)}
                      className={`group flex items-center justify-between rounded-md px-2.5 py-2 text-xs cursor-pointer transition-colors ${
                        currentConversationId === c.id
                          ? "bg-white/[0.08] text-white font-medium"
                          : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200"
                      }`}
                    >
                      <span className="truncate pr-2">{c.title || "Session"}</span>
                      <button
                        onClick={(e) => deleteSession(c.id, e)}
                        className="opacity-0 group-hover:opacity-100 hover:text-rose-400 p-0.5 transition-opacity"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  ))
                )}
              </div>

              {/* Sample Prompts */}
              <div className="mt-4 border-t border-white/[0.08] pt-3">
                <div className="text-[11px] font-mono font-semibold text-slate-500 uppercase tracking-wider mb-2">
                  Quick Inquiries
                </div>
                <div className="space-y-1.5">
                  {SAMPLE_PROMPTS.slice(0, 3).map((prompt, idx) => (
                    <button
                      key={idx}
                      onClick={() => handleSendMessage(prompt)}
                      className="w-full text-left rounded-md bg-white/[0.02] hover:bg-white/[0.05] p-2 text-[11px] text-slate-300 transition-colors line-clamp-2 border border-white/[0.04]"
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Central Chat Thread */}
            <div className="flex flex-1 flex-col overflow-hidden bg-[#05070a]">
              {/* Message List */}
              <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-6">
                {messages.length === 0 ? (
                  <div className="flex flex-col items-center justify-center h-full max-w-2xl mx-auto text-center px-4">
                    <div className="h-12 w-12 rounded-2xl bg-cyan-500/10 border border-cyan-500/20 flex items-center justify-center mb-4 text-cyan-400">
                      <Sparkles className="h-6 w-6" />
                    </div>
                    <h2 className="text-lg font-bold text-white mb-2">Dakota Forensic Copilot</h2>
                    <p className="text-xs text-slate-400 mb-6 max-w-md">
                      Ask natural language questions grounded directly in Dakota's market data, 
                      regulatory risk engine, RSS news, and syndicate intake channels.
                    </p>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 w-full text-left">
                      {SAMPLE_PROMPTS.map((prompt, i) => (
                        <button
                          key={i}
                          onClick={() => handleSendMessage(prompt)}
                          className="rounded-lg border border-white/[0.08] bg-white/[0.02] p-3 text-xs text-slate-300 hover:border-cyan-500/40 hover:bg-cyan-500/[0.04] transition-all group flex items-start justify-between"
                        >
                          <span>{prompt}</span>
                          <ChevronRight className="h-4 w-4 text-slate-600 group-hover:text-cyan-400 shrink-0 ml-2" />
                        </button>
                      ))}
                    </div>
                  </div>
                ) : (
                  messages.map((msg) => (
                    <div
                      key={msg.id}
                      className={`flex gap-3 max-w-4xl ${
                        msg.role === "user" ? "ml-auto justify-end" : "mr-auto justify-start"
                      }`}
                    >
                      {msg.role === "assistant" && (
                        <div className="h-8 w-8 rounded-lg bg-cyan-500/10 border border-cyan-500/20 flex items-center justify-center shrink-0 text-cyan-400 mt-1">
                          <Bot className="h-4 w-4" />
                        </div>
                      )}

                      <div
                        className={`rounded-2xl p-4 sm:p-5 text-sm ${
                          msg.role === "user"
                            ? "bg-gradient-to-r from-cyan-600 to-indigo-600 text-white max-w-lg shadow-lg"
                            : "bg-[#0b1019] border border-white/[0.08] text-slate-200 w-full shadow-md"
                        }`}
                      >
                        {msg.role === "user" ? (
                          <div className="whitespace-pre-wrap">{msg.content}</div>
                        ) : (
                          <div>
                            {/* Assistant Header Actions */}
                            <div className="flex items-center justify-between border-b border-white/[0.06] pb-2 mb-3 text-xs text-slate-400">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-semibold text-cyan-400">Dakota Intelligence</span>
                                {(() => {
                                  const msgProv = msg.provider?.provider || systemStatus?.provider?.provider;
                                  const telem = msg.telemetry || msg.provider?.telemetry;
                                  return (
                                    <>
                                      <span className="rounded bg-indigo-500/15 border border-indigo-500/25 px-1.5 py-0.5 text-[9px] text-indigo-300 font-mono">
                                        {msgProv === "local_qwen_gpu"
                                          ? "via Qwen3.5-9B (RTX 4060 CUDA)"
                                          : msgProv === "mesh_api"
                                          ? "via Mesh API"
                                          : msgProv === "google_gemini"
                                          ? "via Gemini 3.8"
                                          : "via Grounded Core"}
                                      </span>
                                      {telem?.tokens_generated ? (
                                        <span className="rounded bg-emerald-500/10 border border-emerald-500/25 px-1.5 py-0.5 text-[9px] text-emerald-300 font-mono">
                                          {telem.tokens_generated} tok · {telem.tokens_per_second ?? "—"} tok/s
                                          {telem.vram_allocated_mb_after ? ` · ${Math.round(telem.vram_allocated_mb_after)} MiB` : ""}
                                        </span>
                                      ) : null}
                                    </>
                                  );
                                })()}
                                {msg.confidence_score !== undefined && (
                                  <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-400 font-mono">
                                    {Math.round(msg.confidence_score * 100)}% Confidence
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center gap-2">
                                <button
                                  onClick={() => copyToClipboard(msg.content, msg.id)}
                                  className="hover:text-white flex items-center gap-1 text-[11px]"
                                >
                                  {copiedId === msg.id ? (
                                    <>
                                      <Check className="h-3 w-3 text-emerald-400" />
                                      <span className="text-emerald-400">Copied</span>
                                    </>
                                  ) : (
                                    <>
                                      <Copy className="h-3 w-3" />
                                      <span>Copy</span>
                                    </>
                                  )}
                                </button>
                                {msg.evidence && msg.evidence.length > 0 && (
                                  <button
                                    onClick={() => openInspectorWithEvidence(msg.evidence!)}
                                    className="flex items-center gap-1 text-[11px] text-cyan-400 hover:text-cyan-300 bg-cyan-500/10 px-2 py-0.5 rounded border border-cyan-500/20"
                                  >
                                    <Layers className="h-3 w-3" />
                                    <span>Inspect Evidence ({msg.evidence.length})</span>
                                  </button>
                                )}
                              </div>
                            </div>

                            {/* Contradictions Banner */}
                            {msg.contradictions && msg.contradictions.length > 0 && (
                              <div className="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-300 flex items-start gap-2">
                                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400 mt-0.5" />
                                <div>
                                  <div className="font-semibold mb-0.5">Divergence / Contradiction Flagged</div>
                                  {msg.contradictions.map((c, i) => (
                                    <div key={i}>{c}</div>
                                  ))}
                                </div>
                              </div>
                            )}

                            {/* Content Body with Interactive Citations */}
                            {msg.isStreaming && !msg.content ? (
                              <div className="flex items-center gap-2 text-xs font-mono text-cyan-300 py-1">
                                <RefreshCw className="h-3.5 w-3.5 animate-spin text-cyan-400" />
                                <span>Executing Qwen3.5-9B inference on RTX 4060 GPU (first load may take ~30–50s)...</span>
                              </div>
                            ) : (
                              <div className="prose prose-invert prose-sm max-w-none space-y-3 leading-relaxed">
                                {msg.content.split("\n\n").map((para, pIdx) => {
                                  // Split on citation tags like [E1], [E2]
                                  const parts = para.split(/(\[E\d+\])/g);
                                  return (
                                    <p key={pIdx}>
                                      {parts.map((part, partIdx) => {
                                        if (/^\[E\d+\]$/.test(part)) {
                                          return (
                                            <button
                                              key={partIdx}
                                              onClick={() => handleCitationClick(part, msg.evidence)}
                                              className="inline-flex items-center rounded bg-cyan-500/20 px-1.5 py-0.2 mx-0.5 text-[11px] font-mono font-bold text-cyan-300 hover:bg-cyan-500/30 border border-cyan-500/30 cursor-pointer"
                                              title="Click to inspect this evidence item in detail"
                                            >
                                              {part}
                                            </button>
                                          );
                                        }
                                        return part;
                                      })}
                                    </p>
                                  );
                                })}
                              </div>
                            )}

                            {msg.isStreaming && msg.content && (
                              <div className="inline-block h-3 w-1.5 bg-cyan-400 animate-pulse ml-1" />
                            )}

                            {/* Citations Footer Row */}
                            {msg.citations && msg.citations.length > 0 && (
                              <div className="mt-4 pt-3 border-t border-white/[0.06]">
                                <div className="text-[11px] font-mono text-slate-500 mb-2">
                                  VERIFIED CITATIONS & SOURCES:
                                </div>
                                <div className="flex flex-wrap gap-2">
                                  {msg.citations.map((c, cIdx) => (
                                    <div
                                      key={cIdx}
                                      className="inline-flex items-center gap-1 bg-white/[0.03] hover:bg-white/[0.08] px-2.5 py-1 rounded border border-white/[0.08] text-slate-300 transition-colors"
                                    >
                                      <button
                                        onClick={() => handleCitationClick(c.label, msg.evidence)}
                                        className="flex items-center gap-1.5 text-xs text-left cursor-pointer"
                                        title="Inspect in evidence drawer"
                                      >
                                        <span className="font-mono text-cyan-400 font-bold">{c.label}</span>
                                        <span className="truncate max-w-[170px]">{c.source_name}</span>
                                      </button>
                                      {c.source_url && (
                                        <Link
                                          href={c.source_url}
                                          target="_blank"
                                          rel="noopener noreferrer"
                                          className="p-0.5 text-slate-400 hover:text-cyan-300 ml-0.5"
                                          title={`Redirect to source: ${c.source_url}`}
                                        >
                                          <ArrowUpRight className="h-3 w-3" />
                                        </Link>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}

                            {/* Suggested Follow-ups */}
                            {msg.followups && msg.followups.length > 0 && !msg.isStreaming && (
                              <div className="mt-4 pt-2">
                                <div className="text-[11px] font-mono text-slate-500 mb-1.5">
                                  SUGGESTED INVESTIGATIVE STEPS:
                                </div>
                                <div className="flex flex-wrap gap-1.5">
                                  {msg.followups.map((f, fIdx) => (
                                    <button
                                      key={fIdx}
                                      onClick={() => handleSendMessage(f)}
                                      className="rounded-full border border-cyan-500/20 bg-cyan-500/5 px-2.5 py-1 text-xs text-cyan-300 hover:bg-cyan-500/15 transition-all text-left"
                                    >
                                      + {f}
                                    </button>
                                  ))}
                                </div>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  ))
                )}
                <div ref={messagesEndRef} />
              </div>

              {/* Chat Input Bar */}
              <div className="border-t border-white/[0.08] bg-[#070b12] p-3 sm:p-4">
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleSendMessage();
                  }}
                  className="flex items-center gap-2 max-w-4xl mx-auto rounded-xl border border-white/10 bg-white/[0.02] p-1.5 focus-within:border-cyan-500/50 focus-within:ring-1 focus-within:ring-cyan-500/30"
                >
                  <input
                    type="text"
                    value={inputQuery}
                    onChange={(e) => setInputQuery(e.target.value)}
                    placeholder="Ask Dakota Copilot: e.g. 'Investigate VARANIUM with news and risk score'..."
                    disabled={loading}
                    className="flex-1 bg-transparent px-3 py-1.5 text-sm text-white placeholder-slate-500 focus:outline-none"
                  />
                  <button
                    type="submit"
                    disabled={loading || !inputQuery.trim()}
                    className="flex h-9 w-9 items-center justify-center rounded-lg bg-cyan-600 text-white transition-all hover:bg-cyan-500 disabled:opacity-30 disabled:hover:bg-cyan-600"
                  >
                    {loading ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
                  </button>
                </form>
              </div>
            </div>

            {/* Evidence Inspector Side Panel */}
            {inspectorOpen && (
              <div className="w-96 border-l border-white/[0.08] bg-[#080d16] flex flex-col shrink-0 overflow-hidden shadow-2xl z-20">
                <div className="flex items-center justify-between border-b border-white/[0.08] p-3 bg-black/30">
                  <div className="flex items-center gap-2">
                    <Layers className="h-4 w-4 text-cyan-400" />
                    <span className="text-xs font-bold text-white tracking-wide">EVIDENCE INSPECTOR</span>
                  </div>
                  <button
                    onClick={() => setInspectorOpen(false)}
                    className="text-slate-400 hover:text-white p-1"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>

                <div className="flex-1 overflow-y-auto p-3 space-y-3">
                  <div className="text-[11px] font-mono text-slate-400">
                    Showing {activeEvidenceList.length} verified records retrieved for this query.
                  </div>

                  {activeEvidenceList.map((item) => {
                    const isSelected = selectedEvidenceItem?.id === item.id;
                    return (
                      <div
                        key={item.id}
                        onClick={() => setSelectedEvidenceItem(item)}
                        className={`rounded-xl border p-3 text-xs transition-all cursor-pointer ${
                          isSelected
                            ? "border-cyan-500/60 bg-cyan-500/10 ring-1 ring-cyan-500/30"
                            : "border-white/[0.08] bg-white/[0.02] hover:bg-white/[0.05]"
                        }`}
                      >
                        <div className="flex items-center justify-between mb-1.5">
                          <span className="font-mono font-bold text-cyan-400 bg-cyan-500/20 px-1.5 py-0.5 rounded text-[10px]">
                            [{item.id}]
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-mono font-semibold ${
                              item.observation_type === "directly_observed"
                                ? "bg-emerald-500/10 text-emerald-400"
                                : item.observation_type === "model_inferred"
                                ? "bg-amber-500/10 text-amber-400"
                                : "bg-rose-500/10 text-rose-400"
                            }`}
                          >
                            {item.observation_type.replace("_", " ").toUpperCase()}
                          </span>
                        </div>

                        <div className="font-semibold text-white mb-1">{item.title}</div>
                        <div className="text-slate-300 text-[11px] leading-relaxed mb-2 line-clamp-3">
                          {item.snippet}
                        </div>

                        <div className="flex items-center justify-between text-[10px] font-mono text-slate-500 border-t border-white/[0.04] pt-2">
                          <span className="truncate max-w-[150px]">{item.source_name}</span>
                          <div className="flex items-center gap-2">
                            <span>Confidence: {Math.round(item.confidence * 100)}%</span>
                            {item.source_url && (
                              <Link
                                href={item.source_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                onClick={(e) => e.stopPropagation()}
                                className="flex items-center gap-0.5 text-cyan-400 hover:text-cyan-300 font-sans ml-1"
                                title="Open source record in new tab"
                              >
                                <span>Source</span>
                                <ExternalLink className="h-2.5 w-2.5" />
                              </Link>
                            )}
                          </div>
                        </div>

                        {isSelected && (
                          <div className="mt-3 pt-2 border-t border-white/[0.08] flex items-center justify-between">
                            {item.source_url ? (
                              <Link
                                href={item.source_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="flex items-center gap-1 text-[11px] font-semibold text-cyan-400 hover:text-cyan-300 hover:underline"
                              >
                                <span>Inspect Source</span>
                                <ExternalLink className="h-3 w-3" />
                              </Link>
                            ) : (
                              <span className="text-[10px] text-slate-500">Internal Record</span>
                            )}

                            <button
                              onClick={(e) => {
                                e.stopPropagation();
                                setFeedbackItemTarget(item);
                                setFeedbackOpen(true);
                              }}
                              className="flex items-center gap-1 text-[11px] text-slate-400 hover:text-amber-400"
                            >
                              <Flag className="h-3 w-3" />
                              <span>Flag / Feedback</span>
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {/* ========================================================================= */}
        {/* TAB 2: CROSS-MODULE SEARCH */}
        {/* ========================================================================= */}
        {activeTab === "search" && (
          <div className="flex-1 overflow-y-auto p-4 sm:p-8 max-w-5xl mx-auto w-full">
            <div className="mb-6">
              <h2 className="text-lg font-bold text-white mb-1">Cross-Module Intelligence Search</h2>
              <p className="text-xs text-slate-400">
                Unified search indexing across Stocks Screener, Live Forensic Wire, Syndicate Campaigns, and Portfolio Holdings.
              </p>
            </div>

            <form onSubmit={handleSearch} className="space-y-4 mb-8">
              <div className="flex items-center gap-2">
                <div className="flex-1 flex items-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] px-3 py-2">
                  <Search className="h-4 w-4 text-cyan-400 shrink-0" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search by ticker, company, keyword, or campaign channel (e.g. VARANIUM, TATA, @channel)..."
                    className="flex-1 bg-transparent text-sm text-white placeholder-slate-500 focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={searchLoading}
                  className="rounded-xl bg-cyan-600 px-5 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                >
                  {searchLoading ? "Searching..." : "Search"}
                </button>
              </div>

              {/* Filters */}
              <div className="flex flex-wrap items-center gap-3 text-xs">
                <span className="text-slate-500 font-mono text-[11px]">MODULE:</span>
                {["", "stock", "investigation", "campaign", "portfolio"].map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => {
                      setSearchFilterType(t);
                      setTimeout(handleSearch, 50);
                    }}
                    className={`rounded-md px-2.5 py-1 transition-all ${
                      searchFilterType === t
                        ? "bg-cyan-500/20 text-cyan-300 font-semibold border border-cyan-500/30"
                        : "bg-white/[0.03] text-slate-400 hover:text-white"
                    }`}
                  >
                    {t ? t.toUpperCase() : "ALL MODULES"}
                  </button>
                ))}

                <span className="text-slate-500 font-mono text-[11px] ml-4">RISK BAND:</span>
                {["", "High", "Elevated", "Low"].map((b) => (
                  <button
                    key={b}
                    type="button"
                    onClick={() => {
                      setSearchBand(b);
                      setTimeout(handleSearch, 50);
                    }}
                    className={`rounded-md px-2.5 py-1 transition-all ${
                      searchBand === b
                        ? "bg-cyan-500/20 text-cyan-300 font-semibold border border-cyan-500/30"
                        : "bg-white/[0.03] text-slate-400 hover:text-white"
                    }`}
                  >
                    {b ? b : "ANY BAND"}
                  </button>
                ))}
              </div>
            </form>

            {/* Results */}
            <div className="space-y-3">
              {searchResults.length === 0 ? (
                <div className="text-center py-12 text-slate-500 text-xs">
                  {searchLoading ? "Scanning all Dakota records..." : "Enter a search query to search across modules."}
                </div>
              ) : (
                searchResults.map((r) => (
                  <div
                    key={r.id}
                    className="rounded-xl border border-white/[0.08] bg-[#080d16] p-4 text-xs transition-all hover:border-cyan-500/30"
                  >
                    <div className="flex items-center justify-between mb-1.5">
                      <div className="flex items-center gap-2">
                        <span className="rounded bg-cyan-500/10 px-2 py-0.5 font-mono text-[10px] font-bold text-cyan-400 border border-cyan-500/20">
                          {r.type.toUpperCase()}
                        </span>
                        <span className="font-semibold text-white text-sm">{r.title}</span>
                      </div>
                      {r.band && (
                        <span
                          className={`rounded px-2 py-0.5 font-mono text-[10px] font-bold ${
                            r.band === "High"
                              ? "bg-rose-500/10 text-rose-400"
                              : r.band === "Elevated"
                              ? "bg-amber-500/10 text-amber-400"
                              : "bg-emerald-500/10 text-emerald-400"
                          }`}
                        >
                          {r.score !== null ? `${r.score}/100 — ` : ""}
                          {r.band} Risk
                        </span>
                      )}
                    </div>

                    <div className="text-slate-400 mb-1">{r.subtitle}</div>
                    <div className="text-slate-300 text-xs mb-3">{r.snippet}</div>

                    {r.url && (
                      <Link
                        href={r.url}
                        className="inline-flex items-center gap-1 text-cyan-400 hover:underline text-xs"
                      >
                        <span>Open in {r.type} module</span>
                        <ArrowUpRight className="h-3 w-3" />
                      </Link>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
        )}

        {/* ========================================================================= */}
        {/* TAB 3: INTELLIGENCE REPORTS GENERATOR */}
        {/* ========================================================================= */}
        {activeTab === "report" && (
          <div className="flex-1 overflow-y-auto p-4 sm:p-8 max-w-5xl mx-auto w-full">
            <div className="mb-6">
              <h2 className="text-lg font-bold text-white mb-1">Automated Intelligence Reports</h2>
              <p className="text-xs text-slate-400">
                Compile grounded executive briefs, evidence chronologies, and risk assessments with verifiable source lists.
              </p>
            </div>

            {/* Generator Form */}
            <div className="rounded-2xl border border-white/10 bg-[#080d16] p-5 mb-8">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-4">
                <div>
                  <label className="block text-[11px] font-mono text-slate-400 mb-1">TARGET TICKER / ENTITY</label>
                  <input
                    type="text"
                    value={reportTicker}
                    onChange={(e) => setReportTicker(e.target.value.toUpperCase())}
                    className="w-full rounded-lg border border-white/10 bg-white/[0.03] px-3 py-2 text-sm text-white focus:outline-none focus:border-cyan-500"
                  />
                </div>

                <div>
                  <label className="block text-[11px] font-mono text-slate-400 mb-1">REPORT TYPE</label>
                  <select
                    value={reportType}
                    onChange={(e) => setReportType(e.target.value)}
                    className="w-full rounded-lg border border-white/10 bg-[#070b12] px-3 py-2 text-sm text-white focus:outline-none focus:border-cyan-500"
                  >
                    <option value="company_brief">Company Intelligence Brief</option>
                    <option value="market_news">Market & News Analysis</option>
                    <option value="investigation_summary">Investigation Summary</option>
                    <option value="risk_assessment">Risk Assessment Summary</option>
                  </select>
                </div>

                <div className="flex items-end">
                  <button
                    onClick={handleGenerateReport}
                    disabled={reportLoading}
                    className="w-full rounded-lg bg-gradient-to-r from-cyan-600 to-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-50 transition-all shadow-lg shadow-cyan-500/20"
                  >
                    {reportLoading ? "Synthesizing Brief..." : "Compile Report"}
                  </button>
                </div>
              </div>
            </div>

            {/* Report Viewer */}
            {generatedReport && (
              <div className="rounded-2xl border border-white/10 bg-[#080d16] p-6 shadow-xl">
                <div className="flex items-center justify-between border-b border-white/10 pb-4 mb-6">
                  <div>
                    <h3 className="text-base font-bold text-white">{generatedReport.report.title}</h3>
                    <div className="text-xs text-slate-400 font-mono mt-0.5">
                      ID: {generatedReport.report.id} | Generated: {generatedReport.report.generated_at?.slice(0, 16)} UTC
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => {
                        const blob = new Blob([generatedReport.markdown], { type: "text/markdown" });
                        const url = URL.createObjectURL(blob);
                        const a = document.createElement("a");
                        a.href = url;
                        a.download = `${generatedReport.report.id}.md`;
                        a.click();
                      }}
                      className="flex items-center gap-1 rounded border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs text-slate-300 hover:bg-white/[0.08]"
                    >
                      <Download className="h-3.5 w-3.5" />
                      Download .MD
                    </button>
                    <a
                      href={`${API}/api/intelligence/report/${generatedReport.report.id}/export?ticker=${encodeURIComponent(reportTicker)}&format=pdf`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-gradient-to-r from-cyan-600 to-indigo-600 px-3 py-1.5 text-xs font-bold text-white hover:from-cyan-500 hover:to-indigo-500 shadow-sm"
                    >
                      <Download className="h-3.5 w-3.5" />
                      Export Institutional PDF
                    </a>
                    <button
                      onClick={() => {
                        const win = window.open("", "_blank");
                        if (win) {
                          win.document.write(generatedReport.html);
                          win.document.close();
                          win.print();
                        }
                      }}
                      className="flex items-center gap-1 rounded border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs text-slate-300 hover:bg-white/[0.08]"
                    >
                      <Printer className="h-3.5 w-3.5" />
                      Print / HTML
                    </button>
                  </div>
                </div>

                {/* Report Sections */}
                <div className="space-y-6 text-sm text-slate-200">
                  <div>
                    <h4 className="text-xs font-mono font-bold text-cyan-400 uppercase tracking-wider mb-2">
                      1. Executive Summary
                    </h4>
                    <p className="leading-relaxed bg-white/[0.02] p-3 rounded-lg border border-white/[0.04]">
                      {generatedReport.report.executive_summary}
                    </p>
                  </div>

                  <div>
                    <h4 className="text-xs font-mono font-bold text-cyan-400 uppercase tracking-wider mb-2">
                      2. Scope & Methodology
                    </h4>
                    <p className="text-xs text-slate-400">{generatedReport.report.scope_and_methodology}</p>
                  </div>

                  <div>
                    <h4 className="text-xs font-mono font-bold text-cyan-400 uppercase tracking-wider mb-2">
                      3. Key Verified Findings
                    </h4>
                    <div className="space-y-2">
                      {generatedReport.report.key_findings.map((f: any, i: number) => (
                        <div key={i} className="flex items-start gap-2 bg-white/[0.02] p-2.5 rounded-lg border border-white/[0.04]">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-mono font-bold ${
                              f.severity === "high"
                                ? "bg-rose-500/10 text-rose-400"
                                : "bg-emerald-500/10 text-emerald-400"
                            }`}
                          >
                            {f.severity.toUpperCase()}
                          </span>
                          <span className="text-xs">{f.claim}</span>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Sources Provenance */}
                  <div>
                    <h4 className="text-xs font-mono font-bold text-cyan-400 uppercase tracking-wider mb-2">
                      4. Source Provenance Table
                    </h4>
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs border border-white/10 rounded-lg overflow-hidden">
                        <thead className="bg-white/[0.05] text-slate-400 font-mono text-[11px]">
                          <tr>
                            <th className="p-2">ID</th>
                            <th className="p-2">Source Name</th>
                            <th className="p-2">Type</th>
                            <th className="p-2">Confidence</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-white/[0.06]">
                          {generatedReport.report.source_list.map((s: any, idx: number) => (
                            <tr key={idx} className="hover:bg-white/[0.02]">
                              <td className="p-2 font-mono text-cyan-400">[{s.id}]</td>
                              <td className="p-2">{s.name}</td>
                              <td className="p-2 uppercase text-slate-400">{s.type}</td>
                              <td className="p-2 font-mono">{Math.round(s.confidence * 100)}%</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>

                  <div className="rounded-lg border border-rose-500/20 bg-rose-500/5 p-3 text-xs text-rose-300">
                    <strong>Regulatory Disclaimer:</strong> Dakota reports available risk indicators only. Not investment advice, not an accusation of fraud.
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Flag / Feedback Modal */}
      {feedbackOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4">
          <div className="w-full max-w-md rounded-2xl border border-white/15 bg-[#0b1019] p-5 shadow-2xl">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2 text-white font-bold text-sm">
                <Flag className="h-4 w-4 text-amber-400" />
                <span>Flag Citation or Evidence</span>
              </div>
              <button onClick={() => setFeedbackOpen(false)} className="text-slate-400 hover:text-white">
                <X className="h-4 w-4" />
              </button>
            </div>

            {feedbackSent ? (
              <div className="py-6 text-center text-emerald-400 text-xs font-semibold">
                ✓ Feedback recorded. Thank you for helping keep Dakota grounded!
              </div>
            ) : (
              <div>
                <p className="text-xs text-slate-400 mb-3">
                  Flag an inaccurate excerpt, broken citation link, or conflicting reporting for audit:
                </p>
                <div className="p-2 bg-white/[0.03] rounded border border-white/[0.06] text-xs text-slate-300 font-mono mb-3">
                  [{feedbackItemTarget?.id}] {feedbackItemTarget?.source_name}
                </div>
                <textarea
                  value={feedbackNotes}
                  onChange={(e) => setFeedbackNotes(e.target.value)}
                  placeholder="Describe the discrepancy or error..."
                  className="w-full h-24 rounded-lg border border-white/10 bg-white/[0.02] p-2.5 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-cyan-500 mb-4"
                />
                <div className="flex justify-end gap-2">
                  <button
                    onClick={() => setFeedbackOpen(false)}
                    className="rounded px-3 py-1.5 text-xs text-slate-400 hover:text-white"
                  >
                    Cancel
                  </button>
                  <button
                    onClick={submitFeedback}
                    className="rounded bg-amber-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-amber-500"
                  >
                    Submit Flag
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* AI Provider & Mesh Diagnostics Modal */}
      {diagOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-md p-4">
          <div className="w-full max-w-lg rounded-2xl border border-white/15 bg-[#0b1019] p-6 shadow-2xl">
            <div className="flex items-center justify-between mb-4 border-b border-white/[0.08] pb-3">
              <div className="flex items-center gap-2.5 text-white font-bold text-sm">
                <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-cyan-500/10 border border-cyan-500/20 text-cyan-400">
                  <Activity className="h-4 w-4" />
                </div>
                <div>
                  <div className="text-sm font-bold text-white">AI Provider & Mesh API Diagnostics</div>
                  <div className="text-[11px] font-normal text-slate-400 font-mono">
                    Live connection status & verification
                  </div>
                </div>
              </div>
              <button onClick={() => setDiagOpen(false)} className="text-slate-400 hover:text-white p-1">
                <X className="h-5 w-5" />
              </button>
            </div>

            {diagLoading ? (
              <div className="py-12 flex flex-col items-center justify-center gap-3">
                <RefreshCw className="h-6 w-6 animate-spin text-cyan-400" />
                <span className="text-xs text-slate-400">Pinging Mesh API and Google Gemini endpoints...</span>
              </div>
            ) : diagData ? (
              <div className="space-y-4">
                {/* Local Qwen3.5-9B GPU Card */}
                {diagData.local_qwen && (
                  <div className="rounded-xl border border-emerald-500/25 bg-emerald-950/15 p-4">
                    <div className="flex items-center justify-between mb-2">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-xs text-white">Local Qwen3.5-9B (RTX 4060 GPU)</span>
                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-mono font-bold ${
                          diagData.local_qwen.operational
                            ? "bg-emerald-500/15 border-emerald-500/30 text-emerald-400"
                            : "bg-amber-500/15 border-amber-500/30 text-amber-300"
                        }`}>
                          {diagData.local_qwen.execution_mode || (diagData.local_qwen.cuda_available ? "CUDA" : "UNAVAILABLE")}
                        </span>
                      </div>
                      {diagData.local_qwen.vram_total_mb ? (
                        <span className="text-[10px] font-mono text-emerald-300">
                          VRAM: {(diagData.local_qwen.vram_allocated_mb ?? 0).toFixed(0)} / {diagData.local_qwen.vram_total_mb.toFixed(0)} MiB
                        </span>
                      ) : null}
                    </div>
                    <div className="space-y-1 text-[11px] text-slate-300">
                      <div className="flex justify-between">
                        <span className="text-slate-400">Device:</span>
                        <span className="font-mono text-white">{diagData.local_qwen.device_name || "—"}</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-400">Model Weight Status:</span>
                        <span className="font-mono text-cyan-300">
                          {diagData.local_qwen.is_loaded ? "Resident in VRAM" : (diagData.local_qwen.is_local_snapshot ? "Cached Locally" : "Remote HF Hub")}
                        </span>
                      </div>
                      {diagData.local_qwen.status_note && (
                        <div className="mt-2 rounded-lg bg-black/30 p-2 text-[11px] text-emerald-200/90">
                          {diagData.local_qwen.status_note}
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {/* Mesh API Card */}
                <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                  <div className="flex items-center justify-between mb-2">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-xs text-white">Mesh API Router (meshapi.ai)</span>
                      {diagData.mesh_api?.authenticated ? (
                        <span className="rounded-full bg-emerald-500/15 border border-emerald-500/30 px-2 py-0.5 text-[10px] font-mono font-bold text-emerald-400">
                          AUTHENTICATED 200 OK
                        </span>
                      ) : (
                        <span className="rounded-full bg-rose-500/15 border border-rose-500/30 px-2 py-0.5 text-[10px] font-mono font-bold text-rose-400">
                          NOT CONNECTED
                        </span>
                      )}
                    </div>
                    {diagData.mesh_api?.latency_ms && (
                      <span className="text-[10px] font-mono text-cyan-400">
                        {diagData.mesh_api.latency_ms}ms ping
                      </span>
                    )}
                  </div>

                  <div className="space-y-1.5 text-xs text-slate-300">
                    <div className="flex justify-between text-[11px]">
                      <span className="text-slate-400">Configured Key:</span>
                      <span className="font-mono text-cyan-300">{diagData.mesh_api?.key_masked || "Not set in .env"}</span>
                    </div>
                    <div className="flex justify-between text-[11px]">
                      <span className="text-slate-400">Router Endpoint:</span>
                      <span className="font-mono text-slate-300">{diagData.mesh_api?.base_url}</span>
                    </div>
                    <div className="flex justify-between text-[11px]">
                      <span className="text-slate-400">Active Model:</span>
                      <span className="font-mono text-slate-300">{diagData.mesh_api?.model}</span>
                    </div>
                  </div>

                  {/* Operational Status / Note */}
                  <div className={`mt-3 rounded-lg p-2.5 text-xs ${
                    diagData.mesh_api?.chat_operational
                      ? "bg-emerald-500/10 border border-emerald-500/30 text-emerald-300"
                      : "bg-amber-500/10 border border-amber-500/30 text-amber-300"
                  }`}>
                    {diagData.mesh_api?.status_note}
                  </div>
                </div>

                {/* Secondary Provider: Google Gemini */}
                <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                  <div className="flex items-center justify-between mb-2">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-xs text-white">Google Gemini</span>
                      {diagData.google_gemini?.operational ? (
                        <span className="rounded-full bg-emerald-500/15 border border-emerald-500/30 px-2 py-0.5 text-[10px] font-mono font-bold text-emerald-400">
                          LIVE & ACTIVE
                        </span>
                      ) : (
                        <span className="rounded-full bg-slate-500/15 border border-white/10 px-2 py-0.5 text-[10px] font-mono text-slate-400">
                          FALLBACK READY
                        </span>
                      )}
                    </div>
                    {diagData.google_gemini?.latency_ms && (
                      <span className="text-[10px] font-mono text-cyan-400">
                        {diagData.google_gemini.latency_ms}ms
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] text-slate-400">
                    Model: <span className="text-slate-200 font-mono">{diagData.google_gemini?.model}</span>
                  </div>
                  <div className="text-[11px] text-slate-300 mt-1">
                    Status: {diagData.google_gemini?.status_note}
                  </div>
                </div>

                {/* Active Routing Verdict */}
                <div className="rounded-lg bg-indigo-500/10 border border-indigo-500/30 p-3 text-xs text-indigo-200">
                  <div className="font-semibold mb-1 flex items-center gap-1.5">
                    <Zap className="h-3.5 w-3.5 text-indigo-400" />
                    Local-First Priority Chain & Failover:
                  </div>
                  <p className="text-[11px] text-indigo-200/90 leading-relaxed">
                    Dakota routes AI requests to your local Qwen3.5-9B model running on NVIDIA RTX 4060 CUDA first, keeping inference private and offline. Remote providers (Google Gemini, Mesh API, or Grok) and Dakota&apos;s Deterministic Grounded Core act only as automatic fallbacks if local GPU inference is unavailable.
                  </p>
                </div>

                <div className="flex justify-between items-center pt-2">
                  <button
                    onClick={openDiagnostics}
                    className="flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-xs font-semibold text-cyan-300 hover:bg-cyan-500/20"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    Re-Test Ping
                  </button>
                  <button
                    onClick={() => setDiagOpen(false)}
                    className="rounded-lg bg-white/10 px-4 py-1.5 text-xs font-semibold text-white hover:bg-white/15"
                  >
                    Done
                  </button>
                </div>
              </div>
            ) : null}
          </div>
        </div>
      )}
      </div>
    </div>
  );
}
