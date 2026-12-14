import assert from "node:assert/strict";
import test from "node:test";

import { onRequest } from "../functions/api/[[path]].js";

const env = { CLOUD_RUN_ORIGIN: "https://frontrow-example.a.run.app", FRONTROW_PROXY_SECRET: "fixture-secret" };

test("the Pages proxy keeps authentication and streaming responses same-origin", async t => {
  t.mock.method(globalThis, "fetch", async (target, request) => {
    assert.equal(target.href, env.CLOUD_RUN_ORIGIN + "/events/1/seats/stream?sample=1");
    assert.equal(request.redirect, "manual");
    assert.equal(request.headers.get("authorization"), "Bearer fixture");
    assert.equal(request.headers.get("x-frontrow-client-ip"), "192.0.2.20");
    assert.equal(request.headers.get("x-frontrow-proxy-key"), env.FRONTROW_PROXY_SECRET);
    return new Response("event: ready\ndata: {}\n\n", {headers: {"Content-Type": "text/event-stream"}});
  });
  const request = new Request("https://frontrow.example/api/events/1/seats/stream?sample=1", {
    headers: {"authorization": "Bearer fixture", "cf-connecting-ip": "192.0.2.20",
      "x-frontrow-client-ip": "203.0.113.55", "x-frontrow-proxy-key": "spoof"},
  });
  const response = await onRequest({request, env});
  assert.equal(response.headers.get("content-type"), "text/event-stream");
  assert.match(await response.text(), /event: ready/);
});

test("only the configured Cloud Run host can receive secrets", async () => {
  const request = new Request("https://frontrow.example/api/orders");
  assert.equal((await onRequest({request, env: {...env, CLOUD_RUN_ORIGIN: "https://example.org"}})).status, 503);
  const webhook = new Request("https://frontrow.example/api/webhooks/stripe");
  assert.equal((await onRequest({request: webhook, env})).status, 404);
});
