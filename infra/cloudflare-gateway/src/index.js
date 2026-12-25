/**
 * EduNova Cloudflare Worker API Gateway (Stack B).
 *
 * Responsibilities:
 * - Route public Android/Web traffic to the 4 public Render API origins.
 * - Hard-block `/internal/v1/*` and `/metrics` (HTTP 403), including traversal/encoded attempts.
 * - Strip client-forged internal/origin headers and inject `X-Origin-Verify`.
 * - Stream SSE responses (`text/event-stream`) chunk-by-chunk without buffering.
 * - Trigger periodic outbox and stale roadmap-worker sweeps via Cron (every 6 hours).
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

function jsonResponse(body, status, correlationId = crypto.randomUUID()) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "X-Correlation-ID": correlationId,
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

export function createGatewayHandler(deps = {}) {
  const fetchImpl = deps.fetchImpl || globalThis.fetch.bind(globalThis);

  async function fetchHandler(request, env, _ctx) {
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

    const responseHeaders = new Headers(upstreamResponse.headers);
    if (!responseHeaders.has("X-Correlation-ID")) {
      responseHeaders.set("X-Correlation-ID", correlationId);
    }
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
      };
    }

    const outboxLimit = Math.max(1, Number(env?.OUTBOX_SWEEP_LIMIT || 50) || 50);
    const workerLimit = Math.max(1, Number(env?.WORKER_SWEEP_LIMIT || 10) || 10);
    const staleWaitingSeconds = Math.max(
      5,
      Number(env?.WORKER_STALE_WAITING_SECONDS || 45) || 45
    );

    const results = new Array(DOMAIN_OUTBOX_ORIGINS.length + (String(env?.ROADMAP_WORKER_ORIGIN || "").trim() ? 1 : 0));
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

    await Promise.allSettled(sweepTasks);
    return { skipped: false, results };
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
  };
}

const defaultGateway = createGatewayHandler();

export default {
  fetch: defaultGateway.fetch,
  scheduled: defaultGateway.scheduled,
};
