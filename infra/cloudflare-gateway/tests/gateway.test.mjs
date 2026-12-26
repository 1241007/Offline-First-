import assert from "node:assert/strict";
import test from "node:test";

import {
  createGatewayHandler,
  parseCacheControl,
  purgeEdgeCache,
  resolveCacheTarget,
} from "../src/index.js";

const ENV = {
  AUTH_ORIGIN: "https://auth.internal.example",
  LEARNING_ORIGIN: "https://learning.internal.example",
  AI_ORIGIN: "https://ai.internal.example",
  ROADMAP_ORIGIN: "https://roadmap.internal.example",
  ROADMAP_WORKER_ORIGIN: "https://worker.internal.example",
  ORIGIN_VERIFY_SECRET: "gw-origin-secret-123",
  INTERNAL_SERVICE_TOKEN: "gw-internal-secret-456",
  OUTBOX_SWEEP_LIMIT: "50",
};

const CATALOG_CACHE_CONTROL =
  "public, max-age=0, s-maxage=600, stale-while-revalidate=86400";
const JWKS_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=3600";

function createMockKV() {
  const store = new Map();
  const puts = [];
  const gets = [];
  const deletes = [];
  return {
    store,
    puts,
    gets,
    deletes,
    async get(key, type) {
      gets.push(key);
      if (!store.has(key)) return null;
      const raw = store.get(key).value;
      return type === "json" ? JSON.parse(raw) : raw;
    },
    async put(key, value, options = {}) {
      puts.push({ key, value, options });
      store.set(key, { value, options });
    },
    async delete(key) {
      deletes.push(key);
      store.delete(key);
    },
  };
}

function createMockEdgeCache() {
  const entries = new Map();
  return {
    entries,
    async match(req) {
      const key = typeof req === "string" ? req : req.url;
      const stored = entries.get(key);
      return stored ? stored.clone() : undefined;
    },
    async put(req, resp) {
      const key = typeof req === "string" ? req : req.url;
      entries.set(key, resp.clone());
    },
    async delete(req) {
      const key = typeof req === "string" ? req : req.url;
      return entries.delete(key);
    },
  };
}

test("routes every public namespace to its exact upstream origin and preserves auth/idempotency headers", async () => {
  const calls = [];
  const gw = createGatewayHandler({
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ ok: true, target: url }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  });

  const routeMatrix = [
    ["/.well-known/jwks.json", "https://auth.internal.example/.well-known/jwks.json"],
    ["/api/v1/auth/login", "https://auth.internal.example/api/v1/auth/login"],
    ["/api/v1/profile", "https://learning.internal.example/api/v1/profile"],
    ["/api/v1/courses/c-1", "https://learning.internal.example/api/v1/courses/c-1"],
    ["/api/v1/learning/sessions", "https://learning.internal.example/api/v1/learning/sessions"],
    ["/api/v1/roadmaps/personalized/start", "https://roadmap.internal.example/api/v1/roadmaps/personalized/start"],
    ["/api/v1/chat/conversations/c1/stream", "https://ai.internal.example/api/v1/chat/conversations/c1/stream"],
    ["/api/v1/retrieve", "https://ai.internal.example/api/v1/retrieve"],
    ["/api/v1/memory", "https://ai.internal.example/api/v1/memory"],
    ["/api/v1/syllabus/packs?board=CBSE", "https://ai.internal.example/api/v1/syllabus/packs?board=CBSE"],
  ];

  for (const [pathAndQuery, expectedUrl] of routeMatrix) {
    const req = new Request(`https://api.edunova.app${pathAndQuery}`, {
      method: "GET",
      headers: {
        Authorization: "Bearer user-jwt-token",
        "Idempotency-Key": "idem-123",
        "X-Internal-Service-Token": "forged-internal",
        "X-Origin-Verify": "forged-origin",
        "X-Serverless-Authorization": "Bearer forged-oidc",
      },
    });
    const resp = await gw.fetch(req, ENV, {});
    assert.equal(resp.status, 200);
    const last = calls.at(-1);
    assert.equal(last.url, expectedUrl);
    const h = last.init.headers;
    assert.equal(h.get("authorization"), "Bearer user-jwt-token");
    assert.equal(h.get("idempotency-key"), "idem-123");
    assert.equal(h.get("x-origin-verify"), "gw-origin-secret-123");
    assert.equal(h.get("x-internal-service-token"), null);
    assert.equal(h.get("x-serverless-authorization"), null);
    assert.ok(h.get("x-correlation-id"));
  }
});

test("hard-blocks /internal/v1/*, /metrics, and traversal bypass attempts with 403", async () => {
  let upstreamCalled = false;
  const gw = createGatewayHandler({
    fetchImpl: async () => {
      upstreamCalled = true;
      return new Response("unexpected", { status: 200 });
    },
  });

  const blockedPaths = [
    "/internal/v1/outbox/sweep",
    "/internal/v1/cache/purge",
    "/internal/v1/events/deliver",
    "/internal/v1/learners/u1/context",
    "/internal/v1/worker/roadmap-jobs/execute",
    "/metrics",
    "/metrics/prometheus",
    "/%69nternal/v1/outbox/sweep",
    "/internal%2fv1/outbox/sweep",
    "/api/v1/auth/%2e%2e/internal/v1/outbox/sweep",
    "//internal/v1/generations",
  ];

  for (const path of blockedPaths) {
    const resp = await gw.fetch(
      new Request(`https://api.edunova.app${path}`, { method: "POST" }),
      ENV,
      {}
    );
    assert.equal(resp.status, 403, `Expected 403 for blocked path: ${path}`);
    const payload = await resp.json();
    assert.equal(payload.code, "FORBIDDEN_INTERNAL_ROUTE");
  }
  assert.equal(upstreamCalled, false);
});

test("returns 404 for unknown routes and 503 when origin verify secret is absent", async () => {
  const gw = createGatewayHandler({
    fetchImpl: async () => new Response("ok", { status: 200 }),
  });

  const notFound = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/health/ready"),
    ENV,
    {}
  );
  assert.equal(notFound.status, 404);

  const gwOk = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/health/gateway"),
    ENV,
    {}
  );
  assert.equal(gwOk.status, 200);

  const misconfigured = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/auth/me"),
    { ...ENV, ORIGIN_VERIFY_SECRET: "" },
    {}
  );
  assert.equal(misconfigured.status, 503);
});

test("streams SSE responses incrementally without buffering entire response body", async () => {
  let streamController;
  const gw = createGatewayHandler({
    fetchImpl: async () => {
      const body = new ReadableStream({
        start(controller) {
          streamController = controller;
          controller.enqueue(new TextEncoder().encode("event: token\ndata: {\"t\":\"Hello\"}\n\n"));
        },
      });
      return new Response(body, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    },
  });

  const resp = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/chat/conversations/c1/stream", {
      method: "POST",
      headers: { Authorization: "Bearer tok" },
      body: JSON.stringify({ content: "hi" }),
    }),
    ENV,
    {}
  );
  assert.equal(resp.status, 200);
  assert.equal(resp.headers.get("cache-control"), "no-cache, no-transform");
  assert.equal(resp.headers.get("x-accel-buffering"), "no");
  assert.equal(resp.headers.get("x-edge-cache"), "BYPASS");

  const reader = resp.body.getReader();
  const firstChunk = await reader.read();
  assert.equal(firstChunk.done, false);
  const text1 = new TextDecoder().decode(firstChunk.value);
  assert.ok(text1.includes("Hello"));

  streamController.enqueue(new TextEncoder().encode("event: done\ndata: {}\n\n"));
  streamController.close();
  const secondChunk = await reader.read();
  assert.ok(new TextDecoder().decode(secondChunk.value).includes("event: done"));
});

test("scheduled cron triggers sweep all 4 domain outboxes and roadmap-worker concurrently even if one origin fails", async () => {
  const swept = [];
  let inFlight = 0;
  let maxConcurrent = 0;
  let resolveAllStarted;
  let releaseBarrier;
  const allStarted = new Promise((r) => {
    resolveAllStarted = r;
  });
  const barrier = new Promise((r) => {
    releaseBarrier = r;
  });

  const gw = createGatewayHandler({
    fetchImpl: async (url, init) => {
      inFlight += 1;
      maxConcurrent = Math.max(maxConcurrent, inFlight);
      swept.push({
        url,
        method: init.method,
        headers: init.headers,
        body: JSON.parse(init.body),
      });
      if (swept.length === 5) {
        resolveAllStarted();
      }
      await barrier;
      inFlight -= 1;
      if (url.startsWith(ENV.AI_ORIGIN)) {
        return new Response("cold start", { status: 503 });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });

  const waited = [];
  const scheduledPromise = gw.scheduled(
    { cron: "0 */6 * * *" },
    ENV,
    { waitUntil: (p) => waited.push(p) }
  );
  await allStarted;
  releaseBarrier();
  const summary = await scheduledPromise;

  assert.equal(waited.length, 1);
  assert.equal(maxConcurrent, 5);
  assert.equal(summary.skipped, false);
  assert.equal(swept.length, 5);
  assert.deepEqual(
    swept.map((c) => c.url),
    [
      "https://auth.internal.example/internal/v1/outbox/sweep",
      "https://learning.internal.example/internal/v1/outbox/sweep",
      "https://ai.internal.example/internal/v1/outbox/sweep",
      "https://roadmap.internal.example/internal/v1/outbox/sweep",
      "https://worker.internal.example/internal/v1/worker/roadmap-jobs/sweep",
    ]
  );
  assert.equal(summary.results[2].ok, false);
  assert.equal(summary.results[2].status, 503);
  assert.equal(summary.results[0].ok, true);
  for (const call of swept) {
    assert.equal(call.method, "POST");
    assert.equal(call.headers["X-Internal-Service-Token"], "gw-internal-secret-456");
    assert.equal(call.headers["X-Origin-Verify"], "gw-origin-secret-123");
  }
  assert.deepEqual(swept[0].body, { domain: "auth", limit: 50 });
  assert.deepEqual(swept[4].body, { limit: 10, stale_waiting_seconds: 45 });
});

test("parseCacheControl prioritizes s-maxage over max-age while keeping Cache-Control header intact", () => {
  const catalog = parseCacheControl(CATALOG_CACHE_CONTROL);
  assert.equal(catalog.cacheable, true);
  assert.equal(catalog.maxAgeMs, 600_000);
  assert.equal(catalog.swrMs, 600_000 + 86_400_000);
  assert.equal(catalog.raw, CATALOG_CACHE_CONTROL);

  const jwks = parseCacheControl(JWKS_CACHE_CONTROL);
  assert.equal(jwks.cacheable, true);
  assert.equal(jwks.maxAgeMs, 300_000);
  assert.equal(jwks.swrMs, 300_000 + 3_600_000);

  const priv = parseCacheControl("private, no-store");
  assert.equal(priv.cacheable, false);
  assert.equal(priv.isPrivateOrNoStore, true);
});

test("MISS -> HIT-FRESH flow caches in KV with s-maxage=600 and preserves max-age=0 for clients", async () => {
  const kv = createMockKV();
  let nowMs = 1_700_000_000_000;
  let upstreamCount = 0;

  const gw = createGatewayHandler({
    now: () => nowMs,
    edgeCache: null, // Simulate *.workers.dev where caches.default is unavailable
    fetchImpl: async () => {
      upstreamCount += 1;
      return new Response(JSON.stringify([{ id: "c-cpp", name: "C++" }]), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": CATALOG_CACHE_CONTROL,
          "Content-Encoding": "gzip",
        },
      });
    },
  });

  const envWithKv = { ...ENV, PUBLIC_CACHE_KV: kv };

  // 1. First request -> MISS, populates KV with expirationTtl: 86400
  const missResp = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/courses", {
      headers: { "X-Correlation-ID": "cid-miss-1" },
    }),
    envWithKv,
    {}
  );
  assert.equal(missResp.status, 200);
  assert.equal(missResp.headers.get("x-edge-cache"), "MISS");
  assert.equal(missResp.headers.get("x-correlation-id"), "cid-miss-1");
  assert.equal(missResp.headers.get("cache-control"), CATALOG_CACHE_CONTROL);
  assert.equal(missResp.headers.get("content-encoding"), null);
  assert.deepEqual(await missResp.json(), [{ id: "c-cpp", name: "C++" }]);
  assert.equal(upstreamCount, 1);
  assert.equal(kv.puts.length, 1);
  assert.equal(kv.puts[0].options.expirationTtl, 86400);

  const storedEnv = JSON.parse(kv.puts[0].value);
  assert.equal(storedEnv.maxAgeMs, 600_000);
  assert.equal(storedEnv.swrMs, 87_000_000);

  // 2. Second request at +5 min (age < 600s) -> HIT-FRESH without touching upstream
  nowMs += 300_000;
  const hitResp = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/courses", {
      headers: { "X-Correlation-ID": "cid-hit-2" },
    }),
    envWithKv,
    {}
  );
  assert.equal(hitResp.status, 200);
  assert.equal(hitResp.headers.get("x-edge-cache"), "HIT-FRESH");
  assert.equal(hitResp.headers.get("x-correlation-id"), "cid-hit-2");
  assert.equal(hitResp.headers.get("cache-control"), CATALOG_CACHE_CONTROL);
  assert.deepEqual(await hitResp.json(), [{ id: "c-cpp", name: "C++" }]);
  assert.equal(upstreamCount, 1);
});

test("HIT-STALE serves immediately, triggers single deduped ctx.waitUntil refresh, and cleans up inFlightRefreshes", async () => {
  const kv = createMockKV();
  const edgeCache = createMockEdgeCache();
  let nowMs = 1_700_000_000_000;
  let version = 1;
  let refreshUpstreamCalls = 0;
  let releaseRefresh;
  const refreshGate = new Promise((r) => {
    releaseRefresh = r;
  });

  const gw = createGatewayHandler({
    now: () => nowMs,
    edgeCache,
    fetchImpl: async (url, init) => {
      if (version > 1) {
        refreshUpstreamCalls += 1;
        // Background refresh must not carry any user Authorization header
        assert.equal(init.headers.get("authorization"), null);
        assert.equal(init.headers.get("x-origin-verify"), "gw-origin-secret-123");
        await refreshGate;
      }
      return new Response(JSON.stringify([{ id: "rm-1", version }]), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": CATALOG_CACHE_CONTROL,
        },
      });
    },
  });

  const envWithKv = { ...ENV, PUBLIC_CACHE_KV: kv };

  // Seed initial entry at t=0
  const r0 = await gw.fetch(new Request("https://api.edunova.app/api/v1/roadmaps"), envWithKv, {});
  assert.equal(r0.headers.get("x-edge-cache"), "MISS");
  assert.deepEqual(await r0.json(), [{ id: "rm-1", version: 1 }]);

  // Advance to +11 min -> Stale (600_000 <= 660_000 < 87_000_000)
  nowMs += 660_000;
  version = 2;
  const waited = [];
  const ctx = { waitUntil: (p) => waited.push(p) };

  // Fire two concurrent stale requests -> both return v1 HIT-STALE, only 1 upstream fetch started
  const [stale1, stale2] = await Promise.all([
    gw.fetch(new Request("https://api.edunova.app/api/v1/roadmaps"), envWithKv, ctx),
    gw.fetch(new Request("https://api.edunova.app/api/v1/roadmaps"), envWithKv, ctx),
  ]);
  assert.equal(stale1.headers.get("x-edge-cache"), "HIT-STALE");
  assert.equal(stale2.headers.get("x-edge-cache"), "HIT-STALE");
  assert.deepEqual(await stale1.json(), [{ id: "rm-1", version: 1 }]);
  assert.deepEqual(await stale2.json(), [{ id: "rm-1", version: 1 }]);
  assert.equal(waited.length, 1);
  assert.equal(gw._inFlightRefreshes.size, 1);

  releaseRefresh();
  await Promise.all(waited);
  assert.equal(refreshUpstreamCalls, 1);
  assert.equal(gw._inFlightRefreshes.size, 0);

  // Subsequent request returns HIT-FRESH with refreshed v2 data
  const freshAfter = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps"),
    envWithKv,
    {}
  );
  assert.equal(freshAfter.headers.get("x-edge-cache"), "HIT-FRESH");
  assert.deepEqual(await freshAfter.json(), [{ id: "rm-1", version: 2 }]);
});

test("Authorization-present Android requests share cache key across different users", async () => {
  const kv = createMockKV();
  let upstreamHits = 0;

  const gw = createGatewayHandler({
    edgeCache: null,
    fetchImpl: async () => {
      upstreamHits += 1;
      return new Response(JSON.stringify([{ id: "c-dsa" }]), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": CATALOG_CACHE_CONTROL,
        },
      });
    },
  });

  const envWithKv = { ...ENV, PUBLIC_CACHE_KV: kv };

  const respA = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/courses?limit=10", {
      headers: { Authorization: "Bearer user-alice-jwt" },
    }),
    envWithKv,
    {}
  );
  assert.equal(respA.headers.get("x-edge-cache"), "MISS");

  const respB = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/courses?limit=10&offset=0", {
      headers: { Authorization: "Bearer user-bob-jwt" },
    }),
    envWithKv,
    {}
  );
  assert.equal(respB.headers.get("x-edge-cache"), "HIT-FRESH");
  assert.equal(upstreamHits, 1);
  assert.equal(respB.headers.get("authorization"), null);
  assert.ok(!kv.puts[0].value.includes("user-alice-jwt"));
});

test("Cache-Control: private, no-store (is_system=False roadmap) bypasses and is never cached", async () => {
  const kv = createMockKV();
  const edgeCache = createMockEdgeCache();
  let upstreamHits = 0;

  const gw = createGatewayHandler({
    edgeCache,
    fetchImpl: async () => {
      upstreamHits += 1;
      return new Response(JSON.stringify({ id: "pers-rm-1", title: "Private Path" }), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": "private, no-store",
        },
      });
    },
  });

  const envWithKv = { ...ENV, PUBLIC_CACHE_KV: kv };

  const r1 = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps/pers-rm-1"),
    envWithKv,
    {}
  );
  const r2 = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps/pers-rm-1"),
    envWithKv,
    {}
  );
  assert.equal(r1.headers.get("x-edge-cache"), "BYPASS");
  assert.equal(r2.headers.get("x-edge-cache"), "BYPASS");
  assert.equal(r1.headers.get("cache-control"), "private, no-store");
  assert.equal(upstreamHits, 2);
  assert.equal(kv.puts.length, 0);
  assert.equal(edgeCache.entries.size, 0);
});

test("unallowlisted queries, featured on /roadmaps, >350 byte keys, and private routes always BYPASS", async () => {
  const kv = createMockKV();
  const gw = createGatewayHandler({
    edgeCache: null,
    fetchImpl: async (_url, _init) =>
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": CATALOG_CACHE_CONTROL,
        },
      }),
  });

  const envWithKv = { ...ENV, PUBLIC_CACHE_KV: kv };

  // Check canonicalization helper directly
  assert.equal(
    resolveCacheTarget("GET", "/api/v1/courses/", new URLSearchParams("limit=10&offset=0")).cacheKey,
    "edge-cache:v1:/api/v1/courses?limit=10"
  );
  assert.equal(
    resolveCacheTarget("GET", "/api/v1/roadmaps", new URLSearchParams("featured=true")),
    null
  );
  const longId = "a".repeat(360);
  assert.equal(resolveCacheTarget("GET", `/api/v1/courses/${longId}`, new URLSearchParams()), null);

  const bypassPaths = [
    "/api/v1/courses?foo=bar",
    "/api/v1/courses?limit=10&debug=1",
    "/api/v1/roadmaps?featured=true",
    `/api/v1/courses/${longId}`,
    "/api/v1/courses/saved",
    "/api/v1/roadmaps/saved",
    "/api/v1/roadmaps/personalized/start",
    "/api/v1/roadmaps/personalized/pers-123",
    "/api/v1/syllabus/packs",
    "/api/v1/profile",
    "/api/v1/learning/courses/in-progress",
    "/api/v1/chat/conversations",
    "/api/v1/retrieve",
    "/api/v1/memory",
    "/api/v1/auth/me",
  ];

  for (const path of bypassPaths) {
    const resp = await gw.fetch(
      new Request(`https://api.edunova.app${path}`, {
        headers: { Authorization: "Bearer tok" },
      }),
      envWithKv,
      {}
    );
    assert.equal(resp.status, 200);
    assert.equal(
      resp.headers.get("x-edge-cache"),
      "BYPASS",
      `Expected BYPASS for ${path}`
    );
  }
  assert.equal(kv.puts.length, 0);

  // Set-Cookie responses must also never be cached even on allowlisted public route
  const gwSetCookie = createGatewayHandler({
    edgeCache: null,
    fetchImpl: async () =>
      new Response(JSON.stringify([]), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": CATALOG_CACHE_CONTROL,
          "Set-Cookie": "session=abc; HttpOnly",
        },
      }),
  });
  const cookieResp = await gwSetCookie.fetch(
    new Request("https://api.edunova.app/api/v1/courses"),
    envWithKv,
    {}
  );
  assert.equal(cookieResp.headers.get("x-edge-cache"), "BYPASS");
  assert.equal(cookieResp.headers.get("set-cookie"), null);
  assert.equal(kv.puts.length, 0);
});

test("KV errors (429 / 1-write-per-sec) fail open cleanly without failing responses", async () => {
  const brokenKv = {
    async get() {
      throw new Error("KV 429 Too Many Requests");
    },
    async put() {
      throw new Error("KV 429 1 write/sec limit");
    },
    async delete() {
      throw new Error("KV delete failed");
    },
  };
  const brokenCache = {
    async match() {
      throw new Error("Cache match failed");
    },
    async put() {
      throw new Error("Cache put failed");
    },
    async delete() {
      throw new Error("Cache delete failed");
    },
  };

  const gw = createGatewayHandler({
    edgeCache: brokenCache,
    fetchImpl: async () =>
      new Response(JSON.stringify([{ id: "c-1" }]), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": CATALOG_CACHE_CONTROL,
        },
      }),
  });

  const resp = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/courses"),
    { ...ENV, PUBLIC_CACHE_KV: brokenKv },
    {}
  );
  assert.equal(resp.status, 200);
  assert.deepEqual(await resp.json(), [{ id: "c-1" }]);
});

test("6-hr cron pre-warms all 15 public URLs into PUBLIC_CACHE_KV alongside domain sweeps while /internal/v1/* stays 403 externally", async () => {
  const kv = createMockKV();
  const calls = [];

  const gw = createGatewayHandler({
    edgeCache: null,
    fetchImpl: async (url, init) => {
      calls.push({ url, method: init.method });
      if (init.method === "POST") {
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      const isJwks = url.endsWith("/.well-known/jwks.json");
      return new Response(JSON.stringify({ warmed: url }), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": isJwks ? JWKS_CACHE_CONTROL : CATALOG_CACHE_CONTROL,
        },
      });
    },
  });

  const summary = await gw.runScheduledSweeps({ ...ENV, PUBLIC_CACHE_KV: kv });
  assert.equal(summary.skipped, false);
  assert.equal(summary.results.length, 5);
  assert.equal(summary.prewarmResults.length, 15);
  assert.ok(summary.prewarmResults.every((r) => r.ok && r.cached));

  const expectedPrewarmKeys = [
    "edge-cache:v1:/.well-known/jwks.json",
    "edge-cache:v1:/api/v1/courses",
    "edge-cache:v1:/api/v1/courses?limit=10",
    "edge-cache:v1:/api/v1/courses?featured=true",
    "edge-cache:v1:/api/v1/courses?limit=100",
    "edge-cache:v1:/api/v1/roadmaps",
    "edge-cache:v1:/api/v1/roadmaps?limit=10",
    "edge-cache:v1:/api/v1/roadmaps?limit=100",
    "edge-cache:v1:/api/v1/roadmaps/categories",
    "edge-cache:v1:/api/v1/roadmaps/static-catalog",
    "edge-cache:v1:/api/v1/roadmaps/static/python",
    "edge-cache:v1:/api/v1/roadmaps/static/java",
    "edge-cache:v1:/api/v1/roadmaps/static/machine-learning",
    "edge-cache:v1:/api/v1/roadmaps/static/sql",
    "edge-cache:v1:/api/v1/roadmaps/static/web-development",
  ];
  for (const key of expectedPrewarmKeys) {
    assert.ok(kv.store.has(key), `Expected pre-warmed KV key: ${key}`);
  }

  // Subsequent gateway request hits pre-warmed KV directly
  const hitResp = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/courses?featured=true"),
    { ...ENV, PUBLIC_CACHE_KV: kv },
    {}
  );
  assert.equal(hitResp.headers.get("x-edge-cache"), "HIT-FRESH");

  // External /internal/v1/* stays blocked with 403
  const blockedPurge = await gw.fetch(
    new Request("https://api.edunova.app/internal/v1/cache/purge", {
      method: "POST",
      headers: { "X-Internal-Service-Token": "gw-internal-secret-456" },
    }),
    { ...ENV, PUBLIC_CACHE_KV: kv },
    {}
  );
  assert.equal(blockedPurge.status, 403);

  // Explicit internal purge helper removes keys cleanly
  const purged = await purgeEdgeCache(
    ["/api/v1/courses?featured=true"],
    { ...ENV, PUBLIC_CACHE_KV: kv },
    null
  );
  assert.deepEqual(purged, ["edge-cache:v1:/api/v1/courses?featured=true"]);
  assert.equal(kv.store.has("edge-cache:v1:/api/v1/courses?featured=true"), false);
});

test("static-catalog and static/{slug} edge-cache with s-maxage=600 while personalized/saved/extra-query always BYPASS", async () => {
  const kv = createMockKV();
  let upstreamCalls = 0;

  const gw = createGatewayHandler({
    edgeCache: null,
    fetchImpl: async (url) => {
      upstreamCalls += 1;
      return new Response(JSON.stringify({ url, calls: upstreamCalls }), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": url.includes("/personalized") || url.includes("/saved")
            ? "private, no-store"
            : CATALOG_CACHE_CONTROL,
        },
      });
    },
  });

  // 1. static-catalog: MISS -> HIT-FRESH ignoring Authorization
  const missCat = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps/static-catalog/", {
      headers: { Authorization: "Bearer user-1" },
    }),
    { ...ENV, PUBLIC_CACHE_KV: kv },
    {}
  );
  assert.equal(missCat.status, 200);
  assert.equal(missCat.headers.get("x-edge-cache"), "MISS");
  assert.equal(missCat.headers.get("cache-control"), CATALOG_CACHE_CONTROL);

  const hitCat = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps/static-catalog", {
      headers: { Authorization: "Bearer user-2" },
    }),
    { ...ENV, PUBLIC_CACHE_KV: kv },
    {}
  );
  assert.equal(hitCat.status, 200);
  assert.equal(hitCat.headers.get("x-edge-cache"), "HIT-FRESH");

  // 2. static/{slug}: MISS -> HIT-FRESH
  const missPy = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps/static/python"),
    { ...ENV, PUBLIC_CACHE_KV: kv },
    {}
  );
  assert.equal(missPy.headers.get("x-edge-cache"), "MISS");

  const hitPy = await gw.fetch(
    new Request("https://api.edunova.app/api/v1/roadmaps/static/python"),
    { ...ENV, PUBLIC_CACHE_KV: kv },
    {}
  );
  assert.equal(hitPy.headers.get("x-edge-cache"), "HIT-FRESH");
  assert.equal(upstreamCalls, 2);

  // 3. Query params, extra path segments, bare /static, /personalized*, /saved* always BYPASS
  const bypassUrls = [
    "https://api.edunova.app/api/v1/roadmaps/static-catalog?foo=bar",
    "https://api.edunova.app/api/v1/roadmaps/static/python?v=2",
    "https://api.edunova.app/api/v1/roadmaps/static/python/extra",
    "https://api.edunova.app/api/v1/roadmaps/static",
    "https://api.edunova.app/api/v1/roadmaps/personalized",
    "https://api.edunova.app/api/v1/roadmaps/personalized/mine",
    "https://api.edunova.app/api/v1/roadmaps/saved",
  ];
  for (const bypassUrl of bypassUrls) {
    const resp = await gw.fetch(new Request(bypassUrl), { ...ENV, PUBLIC_CACHE_KV: kv }, {});
    assert.equal(resp.headers.get("x-edge-cache"), "BYPASS", `Expected BYPASS for ${bypassUrl}`);
  }
  assert.equal(kv.store.size, 2);
});
