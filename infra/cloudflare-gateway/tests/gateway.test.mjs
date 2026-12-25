import assert from "node:assert/strict";
import test from "node:test";

import { createGatewayHandler } from "../src/index.js";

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
