# Bring-your-own-key enrichment: design

Approved by Christian 2026-12-12. Step 3 of `docs/plans/2026-12-12-riagraph-next.md`.

## Intent

RIAGraph knows *who* to contact (every registered rep, current firm, firm domain, AUM, moves), which Apollo, Hunter
and Clay know poorly for small RIAs. Those tools know *emails*. Enrichment joins the two: a RIAGraph user picks reps,
gets a free best-effort email for each from release data, and finishes the rest with tools they already pay for.
It makes the free open-source release more useful and is the groundwork for a later paid hosted tier.

## Hard rules (Christian)

- **The hosted server never returns guessed emails** (only brochure emails, plus name and domain for the rest).

- **Costs us nothing.** No paid API is called on RIAGraph's account. No crawling from our server.
- **Never takes anyone's keys.** Keys live only in environment variables on the user's own machine and go from there
  straight to the provider. The hosted server has no key setting and no provider calls at all.
- Enrichment output never enters the release (`TABLES` in `riagraph/release.py` is the privacy boundary; AGENTS.md).

## Goals

1. Free guess for every requested rep from the installed release alone.
2. Local install only: look up the reps the free guess missed with the user's own Hunter or Apollo key.
3. Export a CSV ready to import into Apollo, Hunter or Clay, for the user to upload themselves.
4. Same feature from the CLI (`riagraph enrich`) and the MCP server (tool `enrich`).

## Non-goals (this build)

- MillionVerifier or any other verifier; website crawling; Clay API/webhooks; anything hosted that uses keys;
  storing files on the hosted server.

## Anti-goals (failure even if it works)

- A guessed email presented as if it were found. Every row says where its email came from.
- Any path where a key is sent to, logged by, or stored on RIAGraph infrastructure, or written into an output file.
- Spending the user's credits on reps that already have a brochure email (never re-checked, even with `--recheck`).
- Rebuilding an address that opted out (see Opt-outs).

## Approaches considered

1. **RIAGraph calls the user's providers itself, keys on their machine** (picked, local only): one step, handles
   hundreds of reps; impossible on the hosted URL without taking keys, so it isn't offered there.
2. **Claude chains two connectors** (RIAGraph + the provider's own connector): no build work and works hosted, but
   one lookup per tool call is slow and unreliable past a few dozen people. Not built; works anyway for users who
   have such a connector.
3. **Import-ready CSV the user uploads** (picked, everywhere): works with every tool including Clay; one manual step.

Christian picked 1 + 3, with the free guess first, and nothing that costs us money or takes in keys.

## How it works

**Input: which reps.** Rep CRDs (a CSV with a `crd` column, or a list in the MCP call), or a read-only SQL query
returning a `crd` column (the user's saved filter, e.g. reps at TX firms over $100M). Cap per call: 2,000 reps on the
CLI, 500 on the MCP tool (hosted: lower, per its limits).

**Which firm (builder call).** One row per rep. A rep can have several open `employment` spells (dual registration);
use the firm with brochure evidence for them, else one with a website, else the most recent start. Other current
firm CRDs go in `other_firm_crds` so nothing is hidden, and only the chosen domain goes to a provider.

**Per rep, from the release** (current firm from `employment` where end is empty; firm `website` from `firms`):

1. `brochure`: `brochure_emails` has a `kind = person` row with this `rep_crd` → that email.
2. `guessed`: learn the firm's format from its `brochure_emails` person rows (local part vs. rep name, using
   `scripts/infer_emails.py` `name_tokens` / `detect_pattern` / `render`, moved into the package), on the firm's
   email domain; require the majority format to explain ≥ 50% of examples (`MIN_SHARE`). Row carries `pattern`,
   `evidence` (n examples) and a `confidence` (high/medium/low, same rule as `infer_emails.confidence`).
3. `none`: no evidence. The row still carries first, last, firm name, domain (from `website`) so a provider can try.

`brochure_emails` is gated and may be missing from a release: then every rep is `guessed`-or-`none` only from what
exists (in practice `none`), and the tool says so.

**Provider step (local only, optional).** If `HUNTER_API_KEY` or `APOLLO_API_KEY` is set and the user asks for it
(`--hunter` / `--apollo`, or `provider` in the MCP call), look up reps whose method is `none` (add `--recheck` to
include `guessed`). Hunter: Email Finder (first, last, domain → email + score). Apollo: People Match (name + domain →
email). Result columns: `provider`, `provider_email`, `provider_score`/status. Stop cleanly on out-of-credits /
rate-limit / bad key, keep what came back, say how many weren't looked up. The key is never printed, logged, or
written to output; errors are reported without the request URL if the key is in it.

**Opt-outs (builder call).** Every surface drops any output email, brochure, guessed or provider-found, whose
lowercased address or `@domain` hashes into the opt-out list. The list (hashes only) moves into the package
(`riagraph/data/email_optout.txt`, read by `emails.read_optout`) so an installed copy has it; `release optout`
writes there. A rep whose address is filtered gets method `none`, with no hint why.

**Which email wins (builder call).** One `email` column holds only brochure or provider-found addresses
(precedence: brochure > provider). Guesses go in a separate `guessed_email` column, so importing into a tool with a
single Email field never passes a guess off as found. `method` says which one filled `email`.

**Export.** `--format clay|apollo|hunter|plain` (default plain). `apollo` and `hunter` export only reps with an empty
`email` by default (those tools spend credits per row; `--all` to include everyone); `plain`/`clay` export all rows. Column names and order are shaped for that
tool's CSV import (Apollo: First Name, Last Name, Company, Website/Domain, Email…; Hunter bulk finder: first name,
last name, domain; Clay: any headers, so plain). Always includes `crd`, `firm_crd`, `method`, `source_url` (brochure)
so the user can trace each email.

**Surfaces.**
- CLI: `riagraph enrich (FILE.csv | --sql "SELECT crd ...") [--hunter|--apollo] [--recheck]
  [--format ...] [-o out.csv]` → writes the CSV, prints a summary (counts by method, credits used).
- MCP `enrich(crds | sql, provider=None, recheck=False, format="plain")`: local server writes the file (like
  `export_csv`) and returns the summary + the first rows + the path; hosted server returns the rows and summary only, **with no guesses** (Christian, 2026-12-12: guessing is
  local-only until a lawyer clears hosted guesses; hosted rows carry brochure emails plus first, last and domain),
  rejects `provider` with a clear message ("install RIAGraph locally to use your own Hunter/Apollo key"), and has no
  file output.
- Docs: README "Finding contact emails" rewritten around `riagraph enrich`; AGENTS.md (output never ships; keys only
  in env); server instructions mention the tool. `scripts/enrich.py` stays as the research/accuracy harness.

## Testing

Tests first, fixture tree only (`tests/conftest.py`), no network: free-guess logic (brochure wins, format learned,
share threshold, missing table, names with suffixes/initials); provider clients against canned HTTP responses
(found, not found, out of credits, bad key, rate limit) with a check that the key never appears in output, logs or
exceptions; export column shapes per format; CLI end to end; MCP tool local vs hosted (hosted rejects provider, writes
no file). One manual run with Christian's own Hunter free-plan key on ~20 reps before calling it done.

## Left to the builder

- Exact Hunter/Apollo endpoints, auth headers, rate limits and response fields: check live docs at build time.
  Whether Apollo's free plan allows API access: check; if not, ship Hunter and keep Apollo behind the same interface.
- Exact import column names per tool: check each tool's current import docs/template.
- Hosted per-call cap and whether `enrich` uses the free-form SQL slots there.
