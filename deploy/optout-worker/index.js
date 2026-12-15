// Email Worker for optout@riagraph.com (Cloudflare Email Routing). See docs/plans/2026-12-15-optout-email.md.
// Removes the sender's own address when the mail provably came from it, replies, and forwards anything that asks for
// more (other addresses, a whole firm, legal) to FORWARD_TO. Bindings: OPTOUT_URL (var), OPTOUT_SECRET (secret),
// FORWARD_TO (var, optional: a verified Email Routing destination).
import { authResults, authenticated, classify, extractText, isAutomated, replyText, senderAddress, splitRaw } from "./lib.js";

const MAX_PARSE = 1 << 20;

export default {
  async email(message, env) {
    const sender = senderAddress(message.headers.get("from"));
    if (isAutomated(message.headers, sender)) return; // never answer bounces or auto-replies
    const raw = message.rawSize <= MAX_PARSE ? await new Response(message.raw).text() : "";
    const { head } = splitRaw(raw);
    const forward = async () => { if (env.FORWARD_TO) await message.forward(env.FORWARD_TO); };
    if (!raw || !authenticated(authResults(head), sender)) {
      console.log(JSON.stringify({ event: "unverified", domain: sender.split("@")[1] || "" }));
      return forward(); // can't prove the sender owns the address: a person decides
    }
    const { needsHuman, reasons } = classify({ sender, subject: message.headers.get("subject"), text: extractText(raw) });
    const r = await fetch(env.OPTOUT_URL, {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${env.OPTOUT_SECRET}` },
      body: JSON.stringify({ email: sender, needs_human: needsHuman }),
    });
    if (!r.ok) throw new Error(`optout endpoint ${r.status}`); // temporary 4xx: the sending server retries
    console.log(JSON.stringify({ event: "removed", domain: sender.split("@")[1], reasons }));
    if (needsHuman) await forward();
    if (!message.headers.get("message-id")) return;
    try {
      await message.reply({ from: message.to, subject: "Re: your RIAGraph opt-out", text: replyText(sender, needsHuman) });
    } catch (e) {
      console.log(JSON.stringify({ event: "reply_failed", error: String(e && e.message) })); // removal already done
    }
  },
};
