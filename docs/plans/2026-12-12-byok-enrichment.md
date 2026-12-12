# Plan: bring-your-own-key enrichment

Design: `docs/superpowers/specs/2026-12-12-byok-enrichment-design.md` (approved 2026-12-12). Gates after every task:
`.venv/bin/python -m pytest -q` and `.venv/bin/ruff check .`. Tests first, fixture tree only, no network.

1. **Opt-out list into the package.** Move `config/email_optout.txt` → `riagraph/data/email_optout.txt` (shipped in
   the wheel); `release.OPTOUT` and `release optout` point there; `emails.is_opted_out(email, hashes)` checks the
   address and its `@domain`. Tests: hashing, domain match, release still filters, wheel includes the file.
2. **Name/format helpers into the package.** `riagraph/names.py`: `name_tokens`, `PATTERNS`, `render`,
   `detect_pattern`, `confidence` from `scripts/infer_emails.py`; the script imports them from the package. Existing
   `test_infer_emails.py` keeps passing; add suffix/initial/accent cases.
3. **Free guess.** `riagraph/enrich.py`: `select_reps(con, crds|sql, cap)`, `pick_firm(spells, evidence, websites)`,
   `learn_format(person_rows)` (MIN_SHARE 0.5), `free_guess(con, crds, guesses=True)` → rows with crd, first, last,
   firm_crd, firm_name, domain, other_firm_crds, email, guessed_email, method (brochure|guessed|none), pattern,
   evidence, confidence, source_url. Opt-outs applied. Missing `brochure_emails` → all `none` + a note. Fixture:
   add a `brochure_emails` table to `conftest.make_data_root` (two ACME reps sharing a format, one opted out).
4. **Provider clients.** `riagraph/providers.py`: `Hunter` and `Apollo` with `find(first, last, domain)` →
   (email, score/status); key read from env only; typed errors `OutOfCredits`, `BadKey`, `RateLimited`; messages and
   reprs never contain the key. Check live docs for endpoints/fields and Apollo free-plan API access first.
   Tests with a fake opener (found, not found, 402/401/429), plus a scan of output, logs and exception text for the
   key. `run_provider(rows, provider, recheck)` fills provider columns for `none` (+`guessed` with recheck), never
   brochure rows, stops cleanly, and counts credits/skipped.
5. **Export.** `riagraph/enrich.py` `write_csv(rows, fmt, all_rows)`: plain/clay all rows; apollo/hunter only empty
   `email` unless `--all`; per-tool column names from their current import docs. Tests per format.
6. **CLI.** `riagraph enrich (FILE | --sql) [--hunter|--apollo] [--recheck] [--all] [--format] [-o]`, summary to
   stderr. End-to-end test on the fixture.
7. **MCP tool.** `enrich(crds=None, sql=None, provider=None, recheck=False, format="plain")`. Local: writes the file,
   returns summary + first rows + path. Hosted: `guesses=False`, rejects `provider`, no file, hosted caps. Tests both.
8. **Docs.** README "Finding contact emails" around `riagraph enrich`; AGENTS.md (enrichment output never ships; keys
   only in env; hosted never guesses); server instructions; CLI docstring.
9. **Real run.** Christian's Hunter free key on ~20 reps (local), check hosted response has no guesses, then deploy
   the hosted server with `deploy/deploy.sh` after Christian says so.
