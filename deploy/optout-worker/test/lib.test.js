import { test } from "node:test";
import assert from "node:assert/strict";
import { splitRaw, authResults, authenticated, extractText, classify, isAutomated, replyText, senderAddress } from "../lib.js";

const ar = (s) => `Authentication-Results: mx.cloudflare.net;\r\n\t${s}\r\n`;
const raw = (hdrs, body) => `${hdrs}From: Jane <jane@acme.com>\r\nSubject: hi\r\n\r\n${body}`;

test("splitRaw separates headers and body", () => {
  const { head, body } = splitRaw("A: 1\r\nB: 2\r\n\r\nhello\r\n\r\nworld");
  assert.equal(head, "A: 1\r\nB: 2");
  assert.equal(body, "hello\r\n\r\nworld");
});

test("authResults reads only the first field, and only Cloudflare's", () => {
  const h = ar("dmarc=pass header.from=acme.com") + ar("dmarc=fail header.from=acme.com");
  assert.match(authResults(splitRaw(raw(h, "")).head), /dmarc=pass/);
  const forged = "Authentication-Results: evil.example; dmarc=pass header.from=acme.com\r\n";
  assert.equal(authResults(splitRaw(raw(forged, "")).head), "");
});

test("authenticated needs a pass aligned with the sender's domain", () => {
  assert.equal(authenticated("mx.cloudflare.net; dmarc=pass header.from=acme.com", "jane@acme.com"), true);
  assert.equal(authenticated("mx.cloudflare.net; dkim=pass header.d=acme.com; dmarc=none", "jane@acme.com"), true);
  assert.equal(authenticated("mx.cloudflare.net; spf=pass smtp.mailfrom=jane@mail.acme.com", "jane@acme.com"), true);
  assert.equal(authenticated("mx.cloudflare.net; dkim=pass header.d=evil.com; spf=fail", "jane@acme.com"), false);
  assert.equal(authenticated("mx.cloudflare.net; dmarc=fail header.from=acme.com", "jane@acme.com"), false);
  assert.equal(authenticated("mx.cloudflare.net; spf=pass smtp.mailfrom=x@notacme.com", "jane@acme.com"), false);
  assert.equal(authenticated("", "jane@acme.com"), false);
});

test("authenticated reads a real Cloudflare field with comments and quoted values", () => {
  const real = "mx.cloudflare.net; dkim=pass header.d=acme.com header.s=20230601 header.b=Ab+/c9=; " +
    "dmarc=pass (p=NONE sp=QUARANTINE dis=NONE) header.from=acme.com; " +
    "spf=pass (mx.cloudflare.net: domain of jane@acme.com designates 1.2.3.4 as permitted sender) smtp.mailfrom=jane@acme.com; " +
    "arc=none smtp.remote-ip=1.2.3.4";
  assert.equal(authenticated(real, "jane@acme.com"), true);
  assert.equal(authenticated("mx.cloudflare.net; dkim=pass (2048-bit key; unprotected) header.d=acme.com", "jane@acme.com"), true);
});

test("authenticated can't be fooled by sender-controlled text in the field", () => {
  const victim = "victim@victim.com";
  // Quoted local part carrying a fake clause (the reviewed attack).
  assert.equal(authenticated('mx.cloudflare.net; spf=pass smtp.mailfrom="a;dkim=pass header.d=victim.com x"@attacker.com', victim), false);
  // Same text if the quotes were dropped: the stray token makes the field untrusted.
  assert.equal(authenticated("mx.cloudflare.net; spf=pass smtp.mailfrom=a;dkim=pass header.d=victim.com x@attacker.com", victim), false);
  // A fake clause hidden in a comment.
  assert.equal(authenticated("mx.cloudflare.net; spf=pass (x; dkim=pass header.d=victim.com) smtp.mailfrom=a@attacker.com", victim), false);
  // Unbalanced quote or comment: untrusted.
  assert.equal(authenticated('mx.cloudflare.net; spf=pass smtp.mailfrom="a@attacker.com; dkim=pass header.d=victim.com', victim), false);
  assert.equal(authenticated("mx.cloudflare.net; spf=pass (x; dkim=pass header.d=victim.com", victim), false);
  // A quoted local part echoed inside the SPF comment, with ')' and ';' to close it early.
  assert.equal(authenticated('mx.cloudflare.net; spf=none (domain of "x) ; dkim=pass header.d=victim.com ; spf=none (y"@attacker.com designates 1.2.3.4) smtp.mailfrom=a@attacker.com', victim), false);
  // Only the clause's own method counts, not a method=result later in the clause.
  assert.equal(authenticated("mx.cloudflare.net; spf=fail dkim=pass header.d=victim.com", victim), false);
});

test("extractText decodes base64 and quoted-printable parts and drops quoted lines and HTML", () => {
  const b64 = Buffer.from("please remove bob@other.com too").toString("base64");
  const r = raw("Content-Type: multipart/alternative; boundary=XX\r\n",
    `--XX\r\nContent-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n${b64}\r\n` +
    `--XX\r\nContent-Type: text/html\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n<p>caf=C3=A9 =\r\nlegal</p>\r\n--XX--\r\n` +
    "> old quoted text\r\n");
  const t = extractText(r);
  assert.match(t, /bob@other\.com/);
  assert.match(t, /café legal/);
  assert.doesNotMatch(t, /<p>|old quoted/);
});

test("classify: a plain request needs no person", () => {
  assert.deepEqual(classify({ sender: "jane@acme.com", subject: "unsubscribe", text: "Please remove me. Thanks, Jane (jane@acme.com)" }),
    { needsHuman: false, reasons: [] });
});

test("classify flags other addresses, firm-wide asks, legal words and long text", () => {
  const c = (text) => classify({ sender: "jane@acme.com", subject: "", text }).reasons;
  assert.deepEqual(c("also remove bob@acme.com"), ["other addresses"]);
  assert.deepEqual(c("write to optout@riagraph.com"), []);
  assert.deepEqual(c("remove everyone at our firm"), ["firm or domain"]);
  assert.deepEqual(c("please remove @acme.com"), ["firm or domain"]);
  assert.deepEqual(c("our attorney says this violates CCPA"), ["legal"]);
  assert.deepEqual(c("word ".repeat(301)), ["long message"]);
});

test("isAutomated: bounces, auto-replies and list mail get no reply and no removal", () => {
  const h = (o) => ({ get: (k) => o[k.toLowerCase()] ?? null });
  assert.equal(isAutomated(h({}), "jane@acme.com"), false);
  assert.equal(isAutomated(h({ "auto-submitted": "no" }), "jane@acme.com"), false);
  assert.equal(isAutomated(h({ "auto-submitted": "auto-replied" }), "jane@acme.com"), true);
  assert.equal(isAutomated(h({ precedence: "bulk" }), "jane@acme.com"), true);
  assert.equal(isAutomated(h({ "list-id": "<x>" }), "jane@acme.com"), true);
  assert.equal(isAutomated(h({}), "MAILER-DAEMON@acme.com"), true);
  assert.equal(isAutomated(h({}), "no-reply@acme.com"), true);
  assert.equal(isAutomated(h({}), ""), true);
});

test("replyText states the promise and, when flagged, that a person will follow up", () => {
  const plain = replyText("jane@acme.com", false);
  assert.match(plain, /jane@acme\.com/);
  assert.match(plain, /within minutes/);
  assert.match(plain, /next monthly release/);
  assert.doesNotMatch(plain, /person/);
  assert.doesNotMatch(plain, /This address was printed/); // most senders were never in the data
  assert.match(plain, /opt-out list/);
  assert.match(replyText("jane@acme.com", true), /person will read/);
});

test("senderAddress takes the address from a From header", () => {
  assert.equal(senderAddress('"Doe, Jane" <Jane.Doe@Acme.com>'), "jane.doe@acme.com");
  assert.equal(senderAddress("jane@acme.com"), "jane@acme.com");
  assert.equal(senderAddress(""), "");
});
