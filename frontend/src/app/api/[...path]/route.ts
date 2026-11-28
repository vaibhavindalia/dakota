import fs from "node:fs";
import path from "node:path";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

interface CachedEnv {
  mtimeMs: number;
  values: Record<string, string>;
}

let cachedEnv: CachedEnv | null = null;

function readDakotaEnv(): Record<string, string> {
  const candidates = [
    path.resolve(process.cwd(), "..", ".env"),
    path.resolve(process.cwd(), ".env"),
  ];
  for (const candidate of candidates) {
    try {
      const stat = fs.statSync(candidate);
      if (cachedEnv && cachedEnv.mtimeMs === stat.mtimeMs) {
        return cachedEnv.values;
      }
      const parsed: Record<string, string> = {};
      const raw = fs.readFileSync(candidate, "utf-8");
      for (const line of raw.split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith("#")) continue;
        const eq = trimmed.indexOf("=");
        if (eq <= 0) continue;
        const key = trimmed.slice(0, eq).trim();
        let val = trimmed.slice(eq + 1).trim();
        if (
          (val.startsWith('"') && val.endsWith('"')) ||
          (val.startsWith("'") && val.endsWith("'"))
        ) {
          val = val.slice(1, -1);
        }
        parsed[key] = val;
      }
      cachedEnv = { mtimeMs: stat.mtimeMs, values: parsed };
      return parsed;
    } catch {
      // Try next candidate
    }
  }
  return {};
}

function getConfigValue(key: string, fallback = ""): string {
  const fromFile = readDakotaEnv()[key];
  if (fromFile && fromFile.trim()) return fromFile.trim();
  const fromProc = process.env[key];
  if (fromProc && fromProc.trim()) return fromProc.trim();
  return fallback;
}

function isAllowedOrigin(request: NextRequest): boolean {
  const origin = request.headers.get("origin");
  const referer = request.headers.get("referer");
  const trustedRaw = getConfigValue(
    "DAKOTA_TRUSTED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000",
  );
  const trusted = new Set(
    trustedRaw
      .split(",")
      .map((s) => s.trim().replace(/\/$/, "").toLowerCase())
      .filter(Boolean),
  );
  trusted.add("http://localhost:3000");
  trusted.add("http://127.0.0.1:3000");

  if (origin) {
    return trusted.has(origin.trim().replace(/\/$/, "").toLowerCase());
  }
  if (referer) {
    try {
      const url = new URL(referer);
      return trusted.has(url.origin.toLowerCase());
    } catch {
      return false;
    }
  }
  // Server-to-server / direct local navigation without foreign Origin header
  return true;
}

function sanitizeSegments(segments: string[]): string[] | null {
  if (!segments || segments.length === 0) return null;
  const cleaned: string[] = [];
  for (const seg of segments) {
    if (!seg || seg === "." || seg === ".." || seg.includes("/") || seg.includes("\\") || seg.includes("\0")) {
      return null;
    }
    cleaned.push(encodeURIComponent(seg));
  }
  return cleaned;
}

async function handleProxy(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<NextResponse> {
  if (!isAllowedOrigin(request)) {
    return NextResponse.json(
      { detail: "Cross-origin proxy request rejected" },
      { status: 403 },
    );
  }

  const { path: rawSegments } = await context.params;
  const safeSegments = sanitizeSegments(rawSegments);
  if (!safeSegments) {
    return NextResponse.json({ detail: "Invalid API path" }, { status: 400 });
  }

  const bindHost = getConfigValue("DAKOTA_BIND_HOST", "127.0.0.1");
  const upstreamHost = bindHost === "0.0.0.0" ? "127.0.0.1" : bindHost;
  const upstreamPort = getConfigValue("DAKOTA_PORT", "8000");
  const apiToken = getConfigValue("DAKOTA_API_TOKEN", "");
  const adminToken = getConfigValue("DAKOTA_ADMIN_TOKEN", "");

  const targetUrl = `http://${upstreamHost}:${upstreamPort}/api/${safeSegments.join("/")}${request.nextUrl.search}`;

  const forwardHeaders = new Headers();
  const accept = request.headers.get("accept");
  if (accept) forwardHeaders.set("accept", accept);
  const contentType = request.headers.get("content-type");
  if (contentType) forwardHeaders.set("content-type", contentType);
  forwardHeaders.set("accept-encoding", "identity");

  if (apiToken) {
    forwardHeaders.set("authorization", `Bearer ${apiToken}`);
    forwardHeaders.set("x-dakota-token", apiToken);
  }
  if (adminToken) {
    forwardHeaders.set("x-dakota-admin-token", adminToken);
  }

  const method = request.method.toUpperCase();
  let body: ArrayBuffer | undefined;
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    const rawBody = await request.arrayBuffer();
    if (rawBody.byteLength > 0) {
      body = rawBody;
    }
  }

  try {
    const upstreamResp = await fetch(targetUrl, {
      method,
      headers: forwardHeaders,
      body,
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(185_000),
    });

    const respHeaders = new Headers();
    for (const h of [
      "content-type",
      "content-disposition",
      "cache-control",
      "x-accel-buffering",
      "retry-after",
    ]) {
      const val = upstreamResp.headers.get(h);
      if (val) respHeaders.set(h, val);
    }

    return new NextResponse(upstreamResp.body, {
      status: upstreamResp.status,
      headers: respHeaders,
    });
  } catch (err) {
    const msg = err instanceof Error && err.name === "TimeoutError"
      ? "Backend API request timed out"
      : "Dakota backend API is unreachable";
    return NextResponse.json({ detail: msg }, { status: 502 });
  }
}

export const GET = handleProxy;
export const POST = handleProxy;
export const PUT = handleProxy;
export const PATCH = handleProxy;
export const DELETE = handleProxy;
export const OPTIONS = handleProxy;
