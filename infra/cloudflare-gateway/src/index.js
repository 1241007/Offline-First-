/**
 * EduNova Cloudflare Worker API Gateway (Stack B).
 *
 * Responsibilities:
 * - Route public Android/Web traffic to the 4 public Render API origins.
 * - Hard-block `/internal/v1/*` and `/metrics` (HTTP 403), including traversal/encoded attempts.
 * - Strip client-forged internal/origin headers and inject `X-Origin-Verify`.
 * - Edge-cache allowlisted public GET endpoints in optional L1 `caches.default` + L2 `PUBLIC_CACHE_KV`
 *   using Stale-While-Revalidate (`s-maxage` first, falling back to `max-age`) with `Authorization`-ignored
 *   canonical keys and strict bypass on private/no-store/unallowlisted routes & query strings.
 * - Stream SSE responses (`text/event-stream`) chunk-by-chunk without buffering.
 * - Trigger periodic outbox, stale roadmap-worker sweeps, and KV catalog pre-warming via 6-hr Cron.
 */

const BLOCKED_PREFIXES = ["/internal", "/metrics"];

const FORGED_INBOUND_HEADERS = [
  "x-internal-service-token",
  "x-origin-verify",
  "x-serverless-authorization",
  "x-forwarded-host",
  "host",
];

const ROUTE_RULES = [
  { exact: "/.well-known/jwks.json", originEnvKey: "AUTH_ORIGIN" },
  { prefix: "/api/v1/auth", originEnvKey: "AUTH_ORIGIN" },
  { prefix: "/api/v1/profile", originEnvKey: "LEARNING_ORIGIN" },
  { prefix: "/api/v1/courses", originEnvKey: "LEARNING_ORIGIN" },
  { prefix: "/api/v1/learning", originEnvKey: "LEARNING_ORIGIN" },
  { prefix: "/api/v1/roadmaps", originEnvKey: "ROADMAP_ORIGIN" },
  { prefix: "/api/v1/chat", originEnvKey: "AI_ORIGIN" },
  { prefix: "/api/v1/retrieve", originEnvKey: "AI_ORIGIN" },
  { prefix: "/api/v1/memory", originEnvKey: "AI_ORIGIN" },
  { prefix: "/api/v1/syllabus", originEnvKey: "AI_ORIGIN" },
];

const DOMAIN_OUTBOX_ORIGINS = [
  { domain: "auth", originEnvKey: "AUTH_ORIGIN" },
  { domain: "learning", originEnvKey: "LEARNING_ORIGIN" },
  { domain: "ai", originEnvKey: "AI_ORIGIN" },
  { domain: "roadmap", originEnvKey: "ROADMAP_ORIGIN" },
];

const PREWARM_TARGETS = [
  { originEnvKey: "AUTH_ORIGIN", pathAndQuery: "/.well-known/jwks.json" },
  { originEnvKey: "LEARNING_ORIGIN", pathAndQuery: "/api/v1/courses" },
  { originEnvKey: "LEARNING_ORIGIN", pathAndQuery: "/api/v1/courses?limit=10" },
  { originEnvKey: "LEARNING_ORIGIN", pathAndQuery: "/api/v1/courses?featured=true" },
  { originEnvKey: "LEARNING_ORIGIN", pathAndQuery: "/api/v1/courses?limit=100" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps?limit=10" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps?limit=100" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/categories" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/static-catalog" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/static/python" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/static/java" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/static/machine-learning" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/static/sql" },
  { originEnvKey: "ROADMAP_ORIGIN", pathAndQuery: "/api/v1/roadmaps/static/web-development" },
];

const KV_TTL_SECONDS = 86400;
const MAX_CACHE_KEY_BYTES = 350;
const MAX_QUERY_VALUE_LENGTH = 128;
const EDGE_CACHE_ORIGIN = "https://edge-cache.internal";

const COURSES_ALLOWED_QUERY = new Set(["featured", "category", "limit", "offset"]);
const ROADMAPS_ALLOWED_QUERY = new Set(["category", "limit", "offset"]);
const EMPTY_ALLOWED_QUERY = new Set();

const HEADERS_STRIPPED_ON_CACHE_BUILD = [
  "set-cookie",
  "authorization",
  "x-internal-service-token",
  "x-origin-verify",
  "x-serverless-authorization",
  "content-encoding",
  "content-length",
  "transfer-encoding",
  "x-correlation-id",
  "x-edge-cache",
];

function jsonResponse(body, status, correlationId = crypto.randomUUID(), extraHeaders = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "X-Correlation-ID": correlationId,
      ...extraHeaders,
    },
  });
}

function matchesPrefix(pathname, prefix) {
  return pathname === prefix || pathname.startsWith(`${prefix}/`);
}

export function normalizePathname(rawPathname) {
  const collapsed = String(rawPathname || "/").replace(/\/{2,}/g, "/");
  let decoded;
  try {
    decoded = decodeURIComponent(collapsed);
  } catch {
    return null;
  }
  const normalizedDecoded = decoded.replace(/\/{2,}/g, "/");
  const segments = normalizedDecoded.split("/");
  if (segments.some((seg) => seg === ".." || seg === ".")) {
    return null;
  }
  return normalizedDecoded || "/";
}

function stripTrailingSlashes(pathname) {
  if (!pathname || pathname === "/") {
    return "/";
  }
  return pathname.replace(/\/+$/, "") || "/";
}

export function isBlockedPath(pathname) {
  if (!pathname) {
    return true;
  }
  const lower = pathname.toLowerCase();
  if (BLOCKED_PREFIXES.some((prefix) => matchesPrefix(lower, prefix))) {
    return true;
  }
  if (lower.includes("/internal/v1/") || lower.endsWith("/internal/v1")) {
    return true;
  }
  return false;
}

export function resolveUpstreamOriginKey(pathname) {
  for (const rule of ROUTE_RULES) {
    if (rule.exact && pathname === rule.exact) {
      return rule.originEnvKey;
    }
    if (rule.prefix && matchesPrefix(pathname, rule.prefix)) {
      return rule.originEnvKey;
    }
  }
  return null;
}

export function buildUpstreamHeaders(inboundHeaders, originVerifySecret, correlationId) {
  const headers = new Headers(inboundHeaders);
  for (const forbidden of FORGED_INBOUND_HEADERS) {
    headers.delete(forbidden);
  }
  headers.set("X-Origin-Verify", originVerifySecret);
  headers.set("X-Correlation-ID", correlationId);
  return headers;
}

/**
 * Resolve whether an inbound request is eligible for edge caching and build its
 * Authorization-agnostic canonical cache key. Returns null to bypass caching cleanly.
 */
export function resolveCacheTarget(method, rawPathname, searchParams) {
  if (String(method || "").toUpperCase() !== "GET") {
    return null;
  }

  const canonicalPath = stripTrailingSlashes(rawPathname);
  let allowedQueryParams = null;

  if (canonicalPath === "/.well-known/jwks.json") {
    allowedQueryParams = EMPTY_ALLOWED_QUERY;
  } else if (canonicalPath === "/api/v1/courses") {
    allowedQueryParams = COURSES_ALLOWED_QUERY;
  } else if (canonicalPath === "/api/v1/roadmaps") {
    allowedQueryParams = ROADMAPS_ALLOWED_QUERY;
  } else if (canonicalPath === "/api/v1/roadmaps/categories") {
    allowedQueryParams = EMPTY_ALLOWED_QUERY;
  } else if (canonicalPath === "/api/v1/roadmaps/static-catalog") {
    allowedQueryParams = EMPTY_ALLOWED_QUERY;
  } else if (canonicalPath.startsWith("/api/v1/roadmaps/static/")) {
    const slug = canonicalPath.slice("/api/v1/roadmaps/static/".length);
    if (!slug || slug.includes("/")) {
      return null;
    }
    allowedQueryParams = EMPTY_ALLOWED_QUERY;
  } else if (canonicalPath.startsWith("/api/v1/courses/")) {
    const rest = canonicalPath.slice("/api/v1/courses/".length);
    if (!rest || rest.includes("/") || rest.toLowerCase() === "saved") {
      return null;
    }
    allowedQueryParams = EMPTY_ALLOWED_QUERY;
  } else if (canonicalPath.startsWith("/api/v1/roadmaps/")) {
    const rest = canonicalPath.slice("/api/v1/roadmaps/".length);
    const lowerRest = rest.toLowerCase();
    if (
      !rest ||
      rest.includes("/") ||
      lowerRest === "saved" ||
      lowerRest === "personalized" ||
      lowerRest === "static"
    ) {
      return null;
    }
    allowedQueryParams = EMPTY_ALLOWED_QUERY;
  } else {
    return null;
  }

  const seenKeys = new Set();
  const canonicalPairs = [];
  if (searchParams) {
    for (const [key, val] of searchParams.entries()) {
      if (!allowedQueryParams.has(key)) {
        return null;
      }
      if (seenKeys.has(key)) {
        return null;
      }
      seenKeys.add(key);
      if (val === "" || val.length > MAX_QUERY_VALUE_LENGTH) {
        return null;
      }
      if (key === "offset" && val === "0") {
        continue;
      }
      canonicalPairs.push([key, val]);
    }
  }

  canonicalPairs.sort((a, b) => a[0].localeCompare(b[0]));
  const canonicalSearch =
    canonicalPairs.length > 0 ? `?${new URLSearchParams(canonicalPairs).toString()}` : "";
  const canonicalPathAndQuery = `${canonicalPath}${canonicalSearch}`;
  const cacheKey = `edge-cache:v1:${canonicalPathAndQuery}`;

  if (new TextEncoder().encode(cacheKey).length > MAX_CACHE_KEY_BYTES) {
    return null;
  }

  return {
    cacheKey,
    canonicalPathAndQuery,
    edgeCacheUrl: `${EDGE_CACHE_ORIGIN}${canonicalPathAndQuery}`,
  };
}

/**
 * Parse upstream Cache-Control directives.
 * Reads `s-maxage` first (falling back to `max-age`) when computing `maxAgeMs`.
 */
export function parseCacheControl(headerValue) {
  const raw = String(headerValue || "").trim();
  const lower = raw.toLowerCase();
  const isPublic = /\bpublic\b/.test(lower);
  const isPrivateOrNoStore = /\b(private|no-store|no-cache)\b/.test(lower);

  const sMaxAgeMatch = lower.match(/\bs-maxage\s*=\s*(\d+)\b/);
  const maxAgeMatch = lower.match(/\bmax-age\s*=\s*(\d+)\b/);
  const swrMatch = lower.match(/\bstale-while-revalidate\s*=\s*(\d+)\b/);

  const sMaxAgeSec = sMaxAgeMatch ? Number(sMaxAgeMatch[1]) : null;
  const maxAgeSec = maxAgeMatch ? Number(maxAgeMatch[1]) : null;
  const swrSec = swrMatch ? Number(swrMatch[1]) : null;

  const effectiveFreshSec = sMaxAgeSec !== null ? sMaxAgeSec : maxAgeSec;
  const maxAgeMs =
    effectiveFreshSec !== null && Number.isFinite(effectiveFreshSec) && effectiveFreshSec > 0
      ? effectiveFreshSec * 1000
      : 0;
  const swrMs =
    maxAgeMs > 0 && swrSec !== null && Number.isFinite(swrSec) && swrSec > 0
      ? maxAgeMs + swrSec * 1000
      : maxAgeMs;

  return {
    raw,
    isPublic,
    isPrivateOrNoStore,
    maxAgeMs,
    swrMs,
    cacheable: isPublic && !isPrivateOrNoStore && maxAgeMs > 0,
  };
}

function isValidEnvelope(envObj) {
  return (
    envObj &&
    typeof envObj === "object" &&
    typeof envObj.body === "string" &&
    typeof envObj.status === "number" &&
    typeof envObj.cachedAtMs === "number" &&
    typeof envObj.maxAgeMs === "number" &&
    typeof envObj.swrMs === "number"
  );
}

function buildCachedHttpResponse(envelope, edgeStatus, correlationId) {
  const headers = new Headers();
  headers.set("Content-Type", envelope.contentType || "application/json");
  if (envelope.cacheControl) {
    headers.set("Cache-Control", envelope.cacheControl);
  }
  headers.set("X-Edge-Cache", edgeStatus);
  headers.set("X-Correlation-ID", correlationId);
  return new Response(envelope.body, {
    status: envelope.status || 200,
    headers,
  });
}

function sanitizeResponseHeaders(upstreamHeaders, correlationId, edgeStatus) {
  const headers = new Headers(upstreamHeaders);
  headers.delete("set-cookie");
  headers.delete("authorization");
  headers.delete("x-internal-service-token");
  headers.delete("x-origin-verify");
  headers.delete("x-serverless-authorization");
  if (!headers.has("X-Correlation-ID")) {
    headers.set("X-Correlation-ID", correlationId);
  }
  headers.set("X-Edge-Cache", edgeStatus);
  return headers;
}

async function readEnvelopeFromCaches(cacheTarget, env, edgeCache) {
  if (edgeCache && typeof edgeCache.match === "function") {
    try {
      const l1Req = new Request(cacheTarget.edgeCacheUrl, { method: "GET" });
      const l1Resp = await edgeCache.match(l1Req);
      if (l1Resp) {
        const parsed = await l1Resp.json();
        if (isValidEnvelope(parsed)) {
          return { source: "edge-cache", envelope: parsed };
        }
      }
    } catch {
      // Fail open on L1 cache read errors (no-op on *.workers.dev)
    }
  }

  const kv = env?.PUBLIC_CACHE_KV;
  if (kv && typeof kv.get === "function") {
    try {
      const parsed = await kv.get(cacheTarget.cacheKey, "json");
      if (isValidEnvelope(parsed)) {
        return { source: "kv", envelope: parsed };
      }
    } catch {
      // Fail open on KV read errors
    }
  }

  return null;
}

async function writeEnvelopeToCaches(cacheTarget, envelope, env, edgeCache) {
  const serialized = JSON.stringify(envelope);

  const kv = env?.PUBLIC_CACHE_KV;
  if (kv && typeof kv.put === "function") {
    try {
      await kv.put(cacheTarget.cacheKey, serialized, { expirationTtl: KV_TTL_SECONDS });
    } catch {
      // Fail open if KV hits daily write cap or 429 1-write/sec limit
    }
  }

  if (edgeCache && typeof edgeCache.put === "function") {
    try {
      const l1Req = new Request(cacheTarget.edgeCacheUrl, { method: "GET" });
      const l1Resp = new Response(serialized, {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": `public, max-age=${KV_TTL_SECONDS}`,
        },
      });
      await edgeCache.put(l1Req, l1Resp);
    } catch {
      // Fail open on optional L1 cache write errors
    }
  }
}

async function deleteFromCaches(cacheTarget, env, edgeCache) {
  const kv = env?.PUBLIC_CACHE_KV;
  if (kv && typeof kv.delete === "function") {
    try {
      await kv.delete(cacheTarget.cacheKey);
    } catch {
      // Fail open
    }
  }

  if (edgeCache && typeof edgeCache.delete === "function") {
    try {
      await edgeCache.delete(new Request(cacheTarget.edgeCacheUrl, { method: "GET" }));
    } catch {
      // Fail open
    }
  }
}

export async function purgeEdgeCache(cacheKeys, env, edgeCache = null) {
  const resolvedEdgeCache =
    edgeCache !== undefined ? edgeCache : globalThis.caches?.default || null;
  const targets = Array.isArray(cacheKeys) ? cacheKeys : [];
  const results = [];

  for (const keyOrPath of targets) {
    let cacheTarget = null;
    if (String(keyOrPath).startsWith("edge-cache:v1:")) {
      const pathPart = String(keyOrPath).slice("edge-cache:v1:".length);
      cacheTarget = {
        cacheKey: keyOrPath,
        edgeCacheUrl: `${EDGE_CACHE_ORIGIN}${pathPart}`,
      };
    } else {
      const url = new URL(String(keyOrPath), EDGE_CACHE_ORIGIN);
      cacheTarget = resolveCacheTarget("GET", url.pathname, url.searchParams);
    }
    if (cacheTarget) {
      await deleteFromCaches(cacheTarget, env, resolvedEdgeCache);
      results.push(cacheTarget.cacheKey);
    }
  }
  return results;
}

export function createGatewayHandler(deps = {}) {
  const fetchImpl = deps.fetchImpl || globalThis.fetch.bind(globalThis);
  const nowFn = deps.now || (() => Date.now());
  const inFlightRefreshes = new Map();

  function getEdgeCache() {
    if (deps.edgeCache !== undefined) {
      return deps.edgeCache;
    }
    try {
      return globalThis.caches?.default || null;
    } catch {
      return null;
    }
  }

  async function evaluateAndStoreResponse(
    upstreamResponse,
    cacheTarget,
    env,
    edgeCache,
    correlationId,
    options = { deleteOnUncacheable: false }
  ) {
    const contentType = upstreamResponse.headers.get("content-type") || "application/json";
    const isSse = contentType.toLowerCase().includes("text/event-stream");
    const hasSetCookie = upstreamResponse.headers.has("set-cookie");
    const cc = parseCacheControl(upstreamResponse.headers.get("cache-control"));

    if (
      upstreamResponse.status === 200 &&
      cc.cacheable &&
      !hasSetCookie &&
      !isSse
    ) {
      const bodyText = await upstreamResponse.text();
      const envelope = {
        body: bodyText,
        status: 200,
        contentType,
        cacheControl: cc.raw,
        cachedAtMs: nowFn(),
        maxAgeMs: cc.maxAgeMs,
        swrMs: cc.swrMs,
      };
      await writeEnvelopeToCaches(cacheTarget, envelope, env, edgeCache);

      const responseHeaders = sanitizeResponseHeaders(
        upstreamResponse.headers,
        correlationId,
        "MISS"
      );
      for (const stripped of HEADERS_STRIPPED_ON_CACHE_BUILD) {
        if (stripped !== "x-correlation-id" && stripped !== "x-edge-cache") {
          responseHeaders.delete(stripped);
        }
      }

      return {
        cached: true,
        response: new Response(bodyText, {
          status: 200,
          statusText: upstreamResponse.statusText,
          headers: responseHeaders,
        }),
      };
    }

    if (
      options.deleteOnUncacheable &&
      (cc.isPrivateOrNoStore ||
        upstreamResponse.status === 404 ||
        upstreamResponse.status === 401 ||
        upstreamResponse.status === 403)
    ) {
      await deleteFromCaches(cacheTarget, env, edgeCache);
    }

    const edgeStatus =
      cc.isPrivateOrNoStore || hasSetCookie || (upstreamResponse.status === 200 && !cc.isPublic)
        ? "BYPASS"
        : "MISS";
    const responseHeaders = sanitizeResponseHeaders(
      upstreamResponse.headers,
      correlationId,
      edgeStatus
    );

    return {
      cached: false,
      response: new Response(upstreamResponse.body, {
        status: upstreamResponse.status,
        statusText: upstreamResponse.statusText,
        headers: responseHeaders,
      }),
    };
  }

  function scheduleBackgroundRefresh(cacheTarget, targetUrl, originVerifySecret, env, edgeCache, ctx) {
    if (inFlightRefreshes.has(cacheTarget.cacheKey)) {
      return inFlightRefreshes.get(cacheTarget.cacheKey);
    }

    const refreshPromise = (async () => {
      try {
        const refreshHeaders = new Headers({
          Accept: "application/json",
          "X-Origin-Verify": originVerifySecret,
          "X-Correlation-ID": crypto.randomUUID(),
        });
        const resp = await fetchImpl(targetUrl, {
          method: "GET",
          headers: refreshHeaders,
          redirect: "manual",
        });
        await evaluateAndStoreResponse(
          resp,
          cacheTarget,
          env,
          edgeCache,
          refreshHeaders.get("X-Correlation-ID"),
          { deleteOnUncacheable: true }
        );
      } catch {
        // Fail open on background SWR refresh errors
      } finally {
        inFlightRefreshes.delete(cacheTarget.cacheKey);
      }
    })();

    inFlightRefreshes.set(cacheTarget.cacheKey, refreshPromise);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(refreshPromise);
    }
    return refreshPromise;
  }

  async function fetchHandler(request, env, ctx) {
    const incomingUrl = new URL(request.url);
    const correlationId =
      request.headers.get("x-correlation-id")?.trim() || crypto.randomUUID();
    const rawPathname = incomingUrl.pathname;

    // Inspect raw pathname before URL-resolution bypasses as well as normalized path.
    if (
      rawPathname.includes("..") ||
      /%2e%2e/i.test(rawPathname) ||
      isBlockedPath(rawPathname)
    ) {
      return jsonResponse(
        {
          code: "FORBIDDEN_INTERNAL_ROUTE",
          message: "Access to internal or metrics routes is forbidden via public gateway",
        },
        403,
        correlationId
      );
    }

    const pathname = normalizePathname(rawPathname);
    if (pathname === null || isBlockedPath(pathname)) {
      return jsonResponse(
        {
          code: "FORBIDDEN_INTERNAL_ROUTE",
          message: "Access to internal or metrics routes is forbidden via public gateway",
        },
        403,
        correlationId
      );
    }

    if (pathname === "/api/v1/health/gateway") {
      return jsonResponse(
        { status: "ok", gateway: "cloudflare-worker", stack: "B" },
        200,
        correlationId
      );
    }

    const originEnvKey = resolveUpstreamOriginKey(pathname);
    if (!originEnvKey) {
      return jsonResponse(
        {
          code: "ROUTE_NOT_FOUND",
          message: "No public microservice route matched",
        },
        404,
        correlationId
      );
    }

    const originVerifySecret = String(env?.ORIGIN_VERIFY_SECRET || "").trim();
    const upstreamOrigin = String(env?.[originEnvKey] || "").trim().replace(/\/+$/, "");
    if (!originVerifySecret || !upstreamOrigin) {
      return jsonResponse(
        {
          code: "GATEWAY_MISCONFIGURED",
          message: `Gateway configuration missing for ${originEnvKey}`,
        },
        503,
        correlationId
      );
    }

    const edgeCache = getEdgeCache();
    const cacheTarget = resolveCacheTarget(request.method, pathname, incomingUrl.searchParams);

    if (cacheTarget) {
      const cachedHit = await readEnvelopeFromCaches(cacheTarget, env, edgeCache);
      if (cachedHit) {
        const { source, envelope } = cachedHit;
        const ageMs = Math.max(0, nowFn() - envelope.cachedAtMs);

        if (ageMs < envelope.maxAgeMs) {
          if (source === "kv" && edgeCache && typeof edgeCache.put === "function") {
            const backfillPromise = writeEnvelopeToCaches(
              cacheTarget,
              envelope,
              { PUBLIC_CACHE_KV: null },
              edgeCache
            );
            if (ctx && typeof ctx.waitUntil === "function") {
              ctx.waitUntil(backfillPromise);
            }
          }
          return buildCachedHttpResponse(envelope, "HIT-FRESH", correlationId);
        }

        if (ageMs < envelope.swrMs) {
          const refreshUrl = `${upstreamOrigin}${cacheTarget.canonicalPathAndQuery}`;
          scheduleBackgroundRefresh(
            cacheTarget,
            refreshUrl,
            originVerifySecret,
            env,
            edgeCache,
            ctx
          );
          return buildCachedHttpResponse(envelope, "HIT-STALE", correlationId);
        }
      }
    }

    const targetUrl = `${upstreamOrigin}${rawPathname}${incomingUrl.search}`;
    const upstreamHeaders = buildUpstreamHeaders(
      request.headers,
      originVerifySecret,
      correlationId
    );
    const hasBody =
      request.method !== "GET" &&
      request.method !== "HEAD" &&
      request.body !== null;

    const init = {
      method: request.method,
      headers: upstreamHeaders,
      redirect: "manual",
    };
    if (hasBody) {
      init.body = request.body;
      init.duplex = "half";
    }

    let upstreamResponse;
    try {
      upstreamResponse = await fetchImpl(targetUrl, init);
    } catch {
      return jsonResponse(
        {
          code: "UPSTREAM_UNAVAILABLE",
          message: "Upstream service is unreachable",
        },
        502,
        correlationId
      );
    }

    if (cacheTarget) {
      const evaluated = await evaluateAndStoreResponse(
        upstreamResponse,
        cacheTarget,
        env,
        edgeCache,
        correlationId
      );
      return evaluated.response;
    }

    const responseHeaders = new Headers(upstreamResponse.headers);
    if (!responseHeaders.has("X-Correlation-ID")) {
      responseHeaders.set("X-Correlation-ID", correlationId);
    }
    responseHeaders.set("X-Edge-Cache", "BYPASS");
    const contentType = responseHeaders.get("content-type") || "";
    if (contentType.toLowerCase().includes("text/event-stream")) {
      responseHeaders.set("Cache-Control", "no-cache, no-transform");
      responseHeaders.set("X-Accel-Buffering", "no");
    }

    return new Response(upstreamResponse.body, {
      status: upstreamResponse.status,
      statusText: upstreamResponse.statusText,
      headers: responseHeaders,
    });
  }

  async function runScheduledSweeps(env) {
    const internalToken = String(env?.INTERNAL_SERVICE_TOKEN || "").trim();
    const originVerifySecret = String(env?.ORIGIN_VERIFY_SECRET || "").trim();
    if (!internalToken || !originVerifySecret) {
      return {
        skipped: true,
        reason: "missing_internal_or_origin_secret",
        results: [],
        prewarmResults: [],
      };
    }

    const outboxLimit = Math.max(1, Number(env?.OUTBOX_SWEEP_LIMIT || 50) || 50);
    const workerLimit = Math.max(1, Number(env?.WORKER_SWEEP_LIMIT || 10) || 10);
    const staleWaitingSeconds = Math.max(
      5,
      Number(env?.WORKER_STALE_WAITING_SECONDS || 45) || 45
    );

    const results = new Array(
      DOMAIN_OUTBOX_ORIGINS.length + (String(env?.ROADMAP_WORKER_ORIGIN || "").trim() ? 1 : 0)
    );
    const sweepTasks = [];

    DOMAIN_OUTBOX_ORIGINS.forEach((target, idx) => {
      const baseOrigin = String(env?.[target.originEnvKey] || "")
        .trim()
        .replace(/\/+$/, "");
      if (!baseOrigin) {
        results[idx] = {
          target: target.domain,
          ok: false,
          skipped: true,
          reason: `missing_${target.originEnvKey}`,
        };
        return;
      }

      const url = `${baseOrigin}/internal/v1/outbox/sweep`;
      sweepTasks.push(
        (async () => {
          try {
            const resp = await fetchImpl(url, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-Internal-Service-Token": internalToken,
                "X-Origin-Verify": originVerifySecret,
                "X-Correlation-ID": crypto.randomUUID(),
              },
              body: JSON.stringify({ domain: target.domain, limit: outboxLimit }),
            });
            results[idx] = {
              target: target.domain,
              url,
              ok: resp.ok,
              status: resp.status,
            };
          } catch (err) {
            results[idx] = {
              target: target.domain,
              url,
              ok: false,
              error: err instanceof Error ? err.message : String(err),
            };
          }
        })()
      );
    });

    const workerOrigin = String(env?.ROADMAP_WORKER_ORIGIN || "")
      .trim()
      .replace(/\/+$/, "");
    if (workerOrigin) {
      const workerIdx = DOMAIN_OUTBOX_ORIGINS.length;
      const sweepUrl = `${workerOrigin}/internal/v1/worker/roadmap-jobs/sweep`;
      sweepTasks.push(
        (async () => {
          try {
            const resp = await fetchImpl(sweepUrl, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-Internal-Service-Token": internalToken,
                "X-Origin-Verify": originVerifySecret,
                "X-Correlation-ID": crypto.randomUUID(),
              },
              body: JSON.stringify({
                limit: workerLimit,
                stale_waiting_seconds: staleWaitingSeconds,
              }),
            });
            results[workerIdx] = {
              target: "roadmap-worker",
              url: sweepUrl,
              ok: resp.ok,
              status: resp.status,
            };
          } catch (err) {
            results[workerIdx] = {
              target: "roadmap-worker",
              url: sweepUrl,
              ok: false,
              error: err instanceof Error ? err.message : String(err),
            };
          }
        })()
      );
    }

    const prewarmResults = [];
    const edgeCache = getEdgeCache();
    if (env?.PUBLIC_CACHE_KV) {
      PREWARM_TARGETS.forEach((target, idx) => {
        const baseOrigin = String(env?.[target.originEnvKey] || "")
          .trim()
          .replace(/\/+$/, "");
        if (!baseOrigin) {
          prewarmResults[idx] = {
            path: target.pathAndQuery,
            ok: false,
            skipped: true,
            reason: `missing_${target.originEnvKey}`,
          };
          return;
        }
        const parsedUrl = new URL(target.pathAndQuery, EDGE_CACHE_ORIGIN);
        const cacheTarget = resolveCacheTarget("GET", parsedUrl.pathname, parsedUrl.searchParams);
        const fullUrl = `${baseOrigin}${target.pathAndQuery}`;

        sweepTasks.push(
          (async () => {
            try {
              const cid = crypto.randomUUID();
              const resp = await fetchImpl(fullUrl, {
                method: "GET",
                headers: {
                  Accept: "application/json",
                  "X-Origin-Verify": originVerifySecret,
                  "X-Correlation-ID": cid,
                },
                redirect: "manual",
              });
              if (cacheTarget) {
                const evaluated = await evaluateAndStoreResponse(
                  resp,
                  cacheTarget,
                  env,
                  edgeCache,
                  cid
                );
                if (!evaluated.cached) {
                  await evaluated.response.body?.cancel?.().catch?.(() => {});
                }
                prewarmResults[idx] = {
                  path: target.pathAndQuery,
                  url: fullUrl,
                  ok: resp.ok,
                  status: resp.status,
                  cached: evaluated.cached,
                };
              } else {
                await resp.body?.cancel?.().catch?.(() => {});
                prewarmResults[idx] = {
                  path: target.pathAndQuery,
                  url: fullUrl,
                  ok: resp.ok,
                  status: resp.status,
                  cached: false,
                };
              }
            } catch (err) {
              prewarmResults[idx] = {
                path: target.pathAndQuery,
                url: fullUrl,
                ok: false,
                error: err instanceof Error ? err.message : String(err),
              };
            }
          })()
        );
      });
    }

    await Promise.allSettled(sweepTasks);
    return { skipped: false, results, prewarmResults };
  }

  async function scheduledHandler(_controller, env, ctx) {
    const promise = runScheduledSweeps(env);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(promise);
    }
    return promise;
  }

  return {
    fetch: fetchHandler,
    scheduled: scheduledHandler,
    runScheduledSweeps,
    _inFlightRefreshes: inFlightRefreshes,
  };
}

const defaultGateway = createGatewayHandler();

export default {
  fetch: defaultGateway.fetch,
  scheduled: defaultGateway.scheduled,
};
