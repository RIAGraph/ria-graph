import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../index.js";

const ENV = { OPTOUT_URL: "https://x/optout", OPTOUT_SECRET: "s", FORWARD_TO: "human@example.com" };

function msg({ from = "Jane <jane@acme.com>", ar = "dmarc=pass header.from=acme.com", body = "remove me", extra = {} } = {}) {
  const hdrs = { from, subject: "opt out", "message-id": "<1@acme.com>", ...extra };
  const raw = `Authentication-Results: mx.cloudflare.net; ${ar}\r\nFrom: ${from}\r\n\r\n${body}`;
  const calls = { forward: [], reply: [] };
  return {
    calls,
    m: {
      from, to: "optout@riagraph.com", rawSize: raw.length, raw: new Response(raw).body,
      headers: { get: (k) => hdrs[k.toLowerCase()] ?? null },
      forward: async (a) => { calls.forward.push(a); },
      reply: async (r) => { calls.reply.push(r); },
    },
  };
}

function mockFetch(status = 200) {
  const posts = [];
  globalThis.fetch = async (url, init) => { posts.push({ url, init }); return new Response("{}", { status }); };
  return posts;
}

test("verified plain request: removed, replied, not forwarded", async () => {
  const posts = mockFetch();
  const { m, calls } = msg();
  await worker.email(m, ENV);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].init.headers.authorization, "Bearer s");
  assert.deepEqual(JSON.parse(posts[0].init.body), { email: "jane@acme.com", needs_human: false });
  assert.deepEqual(calls.forward, []);
  assert.equal(calls.reply.length, 1);
  assert.equal(calls.reply[0].from, "optout@riagraph.com");
  assert.match(calls.reply[0].text, /jane@acme\.com is on RIAGraph's opt-out list/);
});

test("asks for more: removed, forwarded, reply says a person will read it", async () => {
  const posts = mockFetch();
  const { m, calls } = msg({ body: "remove me and bob@acme.com" });
  await worker.email(m, ENV);
  assert.equal(JSON.parse(posts[0].init.body).needs_human, true);
  assert.deepEqual(calls.forward, ["human@example.com"]);
  assert.match(calls.reply[0].text, /person will read/);
});

test("unverified sender: nothing removed, no reply, forwarded to a person", async () => {
  const posts = mockFetch();
  const { m, calls } = msg({ ar: "dmarc=fail header.from=acme.com" });
  await worker.email(m, ENV);
  assert.equal(posts.length, 0);
  assert.deepEqual(calls.reply, []);
  assert.deepEqual(calls.forward, ["human@example.com"]);
  const { m: m2, calls: c2 } = msg({ ar: "dmarc=fail" });
  await worker.email(m2, { ...ENV, FORWARD_TO: undefined });
  assert.deepEqual(c2.forward, []);
});

test("auto-replies are ignored entirely", async () => {
  const posts = mockFetch();
  const { m, calls } = msg({ extra: { "auto-submitted": "auto-replied" } });
  await worker.email(m, ENV);
  assert.equal(posts.length, 0);
  assert.deepEqual(calls, { forward: [], reply: [] });
});

test("endpoint down: throws (temporary failure, sender retries) and does not claim removal", async () => {
  mockFetch(503);
  const { m, calls } = msg();
  await assert.rejects(worker.email(m, ENV), /503/);
  assert.deepEqual(calls.reply, []);
});

test("a failed reply does not undo or fail the removal", async () => {
  const posts = mockFetch();
  const { m } = msg();
  m.reply = async () => { throw new Error("E_TEMPORARY_AUTHENTICATION_ERROR"); };
  await worker.email(m, ENV);
  assert.equal(posts.length, 1);
});
