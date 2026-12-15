// Pure helpers for the optout@riagraph.com Email Worker (index.js). No dependencies; tested with `node --test test/`.

const EMAIL_G = /[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/gi;
const FIRM = /\b(everyone|everybody|all (?:of )?(?:our|the|my) (?:employees|staff|advisors|reps|people|team|colleagues)|(?:entire|whole) (?:firm|company|team|domain|organi[sz]ation|office)|(?:firm|company|domain)[- ]wide|our domain)\b|(?:^|\s)@[a-z0-9-]+\.[a-z]/i;
const LEGAL = /\b(attorneys?|lawyers?|legal|lawsuit|litigation|counsel|subpoena|cease and desist|gdpr|ccpa|cpra|violat\w*)\b/i;
const MAX_WORDS = 300;

export function splitRaw(raw) {
  const m = /\r?\n\r?\n/.exec(raw);
  return m ? { head: raw.slice(0, m.index), body: raw.slice(m.index + m[0].length) } : { head: raw, body: "" };
}

function fields(head) {
  return head.replace(/\r?\n[ \t]+/g, " ").split(/\r?\n/).map((l) => {
    const i = l.indexOf(":");
    return i < 0 ? null : [l.slice(0, i).trim().toLowerCase(), l.slice(i + 1).trim()];
  }).filter(Boolean);
}

function header(head, name) {
  const f = fields(head).find(([k]) => k === name);
  return f ? f[1] : "";
}

// The first Authentication-Results field, only if Cloudflare's MX wrote it (later ones can be forged by the sender).
export function authResults(head) {
  const v = header(head, "authentication-results");
  return v.split(";")[0].trim().toLowerCase() === "mx.cloudflare.net" ? v : "";
}

const domainOf = (s) => (s || "").toLowerCase().split("@").pop().replace(/[>\s].*$/, "");
const aligned = (a, b) => !!a && !!b && (a === b || a.endsWith("." + b) || b.endsWith("." + a));

// True when the mail provably came from the sender's own domain: DMARC, or DKIM/SPF aligned with that domain.
export function authenticated(ar, sender) {
  const d = domainOf(sender);
  for (const clause of (ar || "").toLowerCase().split(";").slice(1)) {
    const kv = Object.fromEntries(clause.trim().split(/\s+/).map((t) => t.split("=")).filter((p) => p.length === 2));
    if (kv.dmarc === "pass" && aligned(kv["header.from"], d)) return true;
    if (kv.dkim === "pass" && aligned(kv["header.d"], d)) return true;
    if (kv.spf === "pass" && aligned(domainOf(kv["smtp.mailfrom"]), d)) return true;
  }
  return false;
}

function decode(body, cte, charset) {
  const enc = (cte || "").toLowerCase();
  let bytes;
  if (enc === "base64") {
    try { bytes = Uint8Array.from(atob(body.replace(/\s+/g, "")), (c) => c.charCodeAt(0)); } catch { return ""; }
  } else if (enc === "quoted-printable") {
    const s = body.replace(/=\r?\n/g, "");
    const out = [];
    for (let i = 0; i < s.length; i++) {
      if (s[i] === "=" && /^[0-9a-f]{2}$/i.test(s.slice(i + 1, i + 3))) { out.push(parseInt(s.slice(i + 1, i + 3), 16)); i += 2; }
      else out.push(s.charCodeAt(i) & 0xff);
    }
    bytes = Uint8Array.from(out);
  } else return body;
  try { return new TextDecoder(charset || "utf-8").decode(bytes); } catch { return new TextDecoder().decode(bytes); }
}

function partText(head, body, depth) {
  const ct = header(head, "content-type").toLowerCase() || "text/plain";
  if (ct.startsWith("multipart/") && depth < 5) {
    const b = /boundary="?([^";]+)"?/i.exec(header(head, "content-type"));
    if (!b) return "";
    return body.split("--" + b[1]).slice(1).filter((p) => !p.startsWith("--"))
      .map((p) => { const s = splitRaw(p.replace(/^\r?\n/, "")); return partText(s.head, s.body, depth + 1); }).join("\n");
  }
  if (!ct.startsWith("text/")) return "";
  const cs = /charset="?([^";\s]+)"?/.exec(ct);
  let t = decode(body, header(head, "content-transfer-encoding"), cs && cs[1]);
  if (ct.startsWith("text/html")) t = t.replace(/<(style|script)[\s\S]*?<\/\1>/gi, " ").replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ");
  return t;
}

// Readable text of the message (text and HTML parts decoded), without quoted lines ("> ...").
export function extractText(raw) {
  const { head, body } = splitRaw(raw);
  return partText(head, body, 0).split(/\r?\n/).filter((l) => !l.trim().startsWith(">")).join("\n");
}

// Does this message ask for more than removing the sender? Then a person reads it too.
export function classify({ sender, subject, text }) {
  const all = `${subject || ""}\n${text || ""}`;
  const me = (sender || "").toLowerCase();
  const reasons = [];
  const others = (all.match(EMAIL_G) || []).map((e) => e.toLowerCase())
    .filter((e) => e !== me && !e.endsWith("@riagraph.com"));
  if (others.length) reasons.push("other addresses");
  if (FIRM.test(all)) reasons.push("firm or domain");
  if (LEGAL.test(all)) reasons.push("legal");
  if (all.split(/\s+/).filter(Boolean).length > MAX_WORDS) reasons.push("long message");
  return { needsHuman: reasons.length > 0, reasons };
}

// Bounces, auto-replies and list mail: never answer them (mail loops) and never act on them.
export function isAutomated(headers, sender) {
  const s = (sender || "").toLowerCase();
  if (!s || /^(mailer-daemon|postmaster|no-?reply|do-?not-?reply|bounces?)([+@])/.test(s)) return true;
  const auto = (headers.get("auto-submitted") || "no").toLowerCase();
  const prec = (headers.get("precedence") || "").toLowerCase();
  return auto !== "no" || ["bulk", "list", "junk", "auto_reply"].includes(prec) || !!headers.get("list-id");
}

export function senderAddress(fromHeader) {
  const m = (fromHeader || "").match(EMAIL_G);
  return m ? m[m.length - 1].toLowerCase() : "";
}

export function replyText(sender, needsHuman) {
  return [
    `Done: ${sender} is on RIAGraph's opt-out list.`,
    "",
    "If it was in the data, it is gone from the hosted service (mcp.riagraph.com) within minutes, and left out of the " +
      "downloadable data from the next monthly release (published on the 3rd). It stays out of every later release.",
    ...(needsHuman ? ["", "Your message asked for more than removing this address, so a person will read it and reply."] : []),
    "",
    "RIAGraph is built from public SEC filings; its emails are ones firms print in their Form ADV brochures. https://riagraph.com",
  ].join("\n");
}
