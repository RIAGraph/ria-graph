# optout@riagraph.com (approved by Christian 2026-12-15)

**Why:** brochure emails ship in the free release with an opt-out promise, but there was no public way to ask.
Anyone should be able to email optout@riagraph.com and be removed without a human in the loop.

**Approaches considered:** own SMTP receiver on the Hetzner box (spam handling, replies need a sender);
Google Workspace alias (script would need to read Christian's mailbox); **Cloudflare Email Routing + Email Worker
(picked by Christian):** free, no mail server, the Worker can reply itself. DNS moved to Cloudflare 2026-12-15
(all A records DNS-only/grey).

**Design**
1. Worker `deploy/optout-worker/` gets mail for optout@riagraph.com only. It always removes the *sender's* address
   (they proved they can send from it), replies "removed", and POSTs `{email}` to `https://mcp.riagraph.com/optout`
   with `Authorization: Bearer $OPTOUT_SECRET`. If the message needs a person (other addresses mentioned, a
   domain/firm-wide request, legal words, long text), it also forwards it to `FORWARD_TO` (unset → not forwarded,
   still flagged in Slack). The removal of the sender happens either way.
2. `/optout` on the hosted server (only when `RIAGRAPH_OPTOUT_DIR` and `RIAGRAPH_OPTOUT_SECRET` are set):
   constant-time secret check, validates the address, appends its sha256 to `requests.txt` and a masked line
   (`j***@firm.com`, time, needs_human) to `log.txt`. Hashes only; the address itself is never stored.
3. Host cron `deploy/optout.sh` every 5 min: if `requests.txt` has hashes not yet applied, copy the live DB,
   `riagraph release scrub` it (deletes matching rows from email tables), smoke-test, swap atomically (same pattern
   and rollback as refresh.sh), post masked lines to Slack. `refresh.sh` scrubs every new release before swap-in.
4. Monthly Mac job pulls `requests.txt` from the box and merges it into `riagraph/data/email_optout.txt` (shipped in
   the package; future releases and local installs honor it). Commit is local; pushing stays Christian's call.
5. Site + README: "email optout@riagraph.com from that address".

**Promise to senders:** gone from the hosted service within minutes; from the downloadable data with the next
monthly release (the 3rd).
**Not doing:** auto-removing other people's addresses or whole domains (forwarded to a person instead).

## Plan (test-first)
- [x] `release.scrub(db, hashes)` + `riagraph release scrub DB --optout-file F` (tests)
- [x] `/optout` route in hosted.py + Limits fields (tests)
- [x] Worker classify + reply builder as pure functions (node --test), handler wiring
- [x] deploy: optout.sh, refresh.sh scrub step, cron, compose volume/env_file, Caddy path, deploy.sh mkdir
- [x] monthly merge step in fin-leads `scripts/riagraph_monthly.sh`
- [x] README + site + deploy/README
- [x] gates, deploy, live test with secret (2026-12-15: POST 200, optout.sh scrubbed + swapped in 13 s, healthy)
- [x] Worker live 2026-12-15: DNS on Cloudflare, Email Routing on, rule optout@ → worker `riagraph-optout`, real Gmail test (reply received, Slack posted, applied 15:35); site line deployed
- [ ] FORWARD_TO: Christian to pick a human address (verify in Email Routing → Destination addresses), set in wrangler.toml, redeploy

**Change from design:** the Worker removes the sender only when DMARC/DKIM/SPF prove the mail came from their domain
(Cloudflare also refuses replies without DMARC). Unverified mail is only forwarded to FORWARD_TO.
