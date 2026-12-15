"""Contact emails for chosen reps, from the installed release first, then (local installs only) the user's own
Hunter or Apollo key.

Per rep, from the release alone:
  brochure  the rep's own address, printed in a Form ADV Part 2A brochure of a firm they work at now
  guessed   rendered from their firm's email format, learned from that firm's brochure addresses (local only: the
            hosted server passes guesses=False and never returns one); kept in `guessed_email`, never in `email`
  none      no evidence; the row still carries first, last, firm and domain so a provider or Clay can try

Every output address, whatever its source, is dropped if it or its @domain is on the opt-out list.
Nothing here leaves the user's machine and enrichment output never enters a release.
"""
import csv
from collections import Counter

from riagraph import emails, names
from riagraph.emails import _host
from riagraph.queries import csv_cell

COLUMNS = ["crd", "first", "last", "firm_crd", "firm_name", "domain", "other_firm_crds", "email", "guessed_email",
           "method", "pattern", "evidence", "confidence", "source_url"]
CAP = 2000


def select_reps(con, crds=None, sql=None, cap=CAP):
    """Rep CRDs to enrich, from a list or a read-only SELECT with a `crd` column. Returns (crds, notes)."""
    notes = []
    if sql:
        cur = con.execute(sql)
        cols = [d[0].lower() for d in cur.description or []]
        if "crd" not in cols:
            raise ValueError("the query must return a column named crd (the rep's CRD)")
        i = cols.index("crd")
        crds = [r[i] for r in cur.fetchall()]
    if crds is None:
        raise ValueError("give rep CRDs or a SELECT that returns a crd column")
    seen = []
    for c in crds:
        c = str(c).strip()
        if c and c.lower() != "none" and c not in seen:
            seen.append(c)
    known = {r[0] for r in con.execute("select crd from people where list_contains(?, crd)", [seen]).fetchall()}
    missing = [c for c in seen if c not in known]
    if missing:
        notes.append(f"{len(missing)} CRD(s) not found among registered reps: {', '.join(missing[:10])}"
                     + (" ..." if len(missing) > 10 else ""))
    out = [c for c in seen if c in known]
    if len(out) > cap:
        notes.append(f"{len(out)} reps asked for; enriched the first {cap} (the cap per run)")
        out = out[:cap]
    return out, notes


def pick_firm(spells, evidence, websites):
    """One firm per rep: where their own brochure email is, else one with a website, else the latest start.
    spells: [(firm_crd, start)] open now."""
    if not spells:
        return None
    for test in (lambda f: f in evidence, lambda f: bool(websites.get(f))):
        hit = [s for s in spells if test(s[0])]
        if hit:
            return max(hit, key=lambda s: s[1] or "")[0]
    return max(spells, key=lambda s: s[1] or "")[0]


def learn_format(rows):
    """rows: (email, person name) from one firm. The majority local-part format, if it explains >= MIN_SHARE."""
    counts, domains, seen = Counter(), Counter(), 0
    for email, name in rows:
        toks = names.name_tokens(name)
        if not toks or "@" not in (email or ""):
            continue
        local, _, dom = email.lower().partition("@")
        pattern = names.detect_pattern(local, *toks)
        if pattern:
            seen += 1
            counts[pattern] += 1
            domains[dom] += 1
    if not seen:
        return None
    pattern, n = counts.most_common(1)[0]
    if n / seen < names.MIN_SHARE:
        return None
    return {"pattern": pattern, "email_domain": domains.most_common(1)[0][0], "evidence": n, "seen": seen}


def _has(con, table):
    return con.execute("select count(*) from information_schema.tables where table_name = ?", [table]).fetchone()[0]


def free_guess(con, crds, guesses=True, optout=None):
    """Rows (COLUMNS) for each rep CRD, from the release alone. guesses=False: no guessed emails (hosted)."""
    optout = emails.read_optout(emails.OPTOUT) if optout is None else optout
    ok = lambda e: bool(e) and not emails.is_opted_out(e, optout)  # noqa: E731
    notes = []
    people = dict(con.execute("select crd, name from people where list_contains(?, crd)", [crds]).fetchall())
    spells = {}
    for crd, firm, firm_name, start in con.execute(
            'select crd, firm_crd, firm_name, start from employment where "end" is null and list_contains(?, crd)',
            [crds]).fetchall():
        spells.setdefault(crd, []).append((firm, start, firm_name))
    firm_ids = sorted({s[0] for v in spells.values() for s in v})
    firms = {c: (n, w) for c, n, w in con.execute(
        "select crd, name, website from firms where list_contains(?, crd)", [firm_ids]).fetchall()}
    websites = {c: _host(w) if w else "" for c, (_, w) in firms.items()}

    own, by_firm = {}, {}
    if _has(con, "brochure_emails"):
        for firm, email, rep, date, url in con.execute(
                "select crd, lower(email), rep_crd, brochure_date, source_url from brochure_emails "
                "where kind = 'person' and rep_crd is not null and list_contains(?, rep_crd) "
                "order by brochure_date desc", [crds]).fetchall():
            if ok(email):
                own.setdefault(rep, []).append((firm, email, url))
        examples = con.execute(
            "select b.crd, lower(b.email), coalesce(p.name, b.rep_name) from brochure_emails b "
            "left join people p on p.crd = b.rep_crd where b.kind = 'person' and list_contains(?, b.crd)",
            [firm_ids]).fetchall()
        for firm, email, name in examples:
            if ok(email):
                by_firm.setdefault(firm, []).append((email, name))
    else:
        notes.append("this release has no brochure_emails table (it is optional), so no emails were found or "
                     "guessed from it; every rep is method none")
    formats = {f: learn_format(v) for f, v in by_firm.items()} if guesses else {}

    rows = []
    for crd in crds:
        mine = spells.get(crd, [])
        here = {f for f, _, _ in own.get(crd, [])} & {s[0] for s in mine}
        firm = pick_firm([(f, st) for f, st, _ in mine], here, websites)
        first, last = names.display_name(people.get(crd))
        fname = (firms.get(firm) or (None, None))[0] or next((n for f, _, n in mine if f == firm), "") or ""
        row = dict.fromkeys(COLUMNS, "")
        row.update(crd=crd, first=first, last=last, firm_crd=firm or "", firm_name=fname,
                   domain=websites.get(firm, ""), other_firm_crds=" ".join(sorted(s[0] for s in mine if s[0] != firm)),
                   method="none")
        hit = next(((e, u) for f, e, u in own.get(crd, []) if f == firm), None)
        lp = formats.get(firm)
        toks = names.name_tokens(people.get(crd))
        if hit:
            row.update(email=hit[0], method="brochure", source_url=hit[1] or "")
        elif lp and toks:
            guess = f"{names.render(lp['pattern'], *toks)}@{lp['email_domain']}"
            if ok(guess):
                row.update(guessed_email=guess, method="guessed", pattern=lp["pattern"], evidence=lp["evidence"],
                           confidence=names.confidence(lp))
                row["domain"] = row["domain"] or lp["email_domain"]
        rows.append(row)
    return {"rows": rows, "notes": notes, "summary": summarize(rows)}


def summarize(rows):
    by = Counter(r["method"] for r in rows)
    out = {"reps": len(rows), "by_method": {m: by.get(m, 0) for m in ("brochure", "guessed", "none")}}
    if extra := {m: n for m, n in by.items() if m not in out["by_method"]}:
        out["by_provider"] = extra
    return out


PROVIDER_COLUMNS = ["provider", "provider_email", "provider_score", "provider_status"]
TRACE = [("CRD", "crd"), ("Firm CRD", "firm_crd"), ("Method", "method"), ("Guessed Email", "guessed_email"),
         ("Confidence", "confidence"), ("Source URL", "source_url")]
# Apollo and Hunter both map columns in their upload screen; these are their own field labels.
FORMATS = {
    "apollo": [("First Name", "first"), ("Last Name", "last"), ("Company", "firm_name"), ("Website", "domain"),
               ("Email", "email")] + TRACE,
    "hunter": [("First name", "first"), ("Last name", "last"), ("Domain", "domain"), ("Company", "firm_name"),
               ("Email", "email")] + TRACE,
}
PAID_PER_ROW = {"apollo", "hunter"}  # those tools spend credits per row: by default send only rows still missing one


def write_csv(rows, fmt="plain", path=None, stream=None, all_rows=False):
    """Write rows shaped for an import into Apollo, Hunter or Clay (plain/clay: every column, every row).
    Returns how many rows were written."""
    if fmt not in ("plain", "clay", *FORMATS):
        raise ValueError(f"unknown format {fmt!r}: use plain, clay, apollo or hunter")
    if fmt in FORMATS:
        cols = FORMATS[fmt]
    else:
        extra = [c for c in PROVIDER_COLUMNS if any(c in r for r in rows)]
        cols = [(c, c) for c in COLUMNS + extra]
    keep = [r for r in rows if all_rows or fmt not in PAID_PER_ROW or not r.get("email")]
    fh = open(path, "w", newline="") if path else stream
    try:
        w = csv.writer(fh)
        w.writerow([h for h, _ in cols])
        w.writerows([csv_cell(r.get(k)) for _, k in cols] for r in keep)
    finally:
        if path:
            fh.close()
    return len(keep)


def run(con, crds=None, sql=None, provider=None, recheck=False, guesses=True, cap=CAP, optout=None):
    """Select reps, free guess, then (local only) the user's provider. provider: a client from providers.get."""
    from riagraph import providers
    picked, notes = select_reps(con, crds=crds, sql=sql, cap=cap)
    out = free_guess(con, picked, guesses=guesses, optout=optout)
    out["notes"] = notes + out["notes"]
    if provider is not None:
        out["provider"] = providers.run_provider(out["rows"], provider, recheck=recheck, optout=optout)
        out["summary"] = summarize(out["rows"])
    return out


def read_crds(path):
    """CRDs from a CSV with a crd column (any case), or a plain list of one CRD per line."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        text = fh.read()
    lines = text.splitlines()
    if not lines:
        return []
    header = [h.strip().lower() for h in next(csv.reader([lines[0]]))]
    if "crd" in header:
        i = header.index("crd")
        return [r[i] for r in csv.reader(lines[1:]) if len(r) > i]
    if all(x.strip().isdigit() for x in lines if x.strip()):
        return [x.strip() for x in lines]
    raise ValueError(f"{path}: needs a column named crd (the rep's CRD)")


def summary_lines(out):
    s = out["summary"]
    m = s["by_method"]
    lines = [f"{s['reps']} reps: brochure {m['brochure']}, guessed {m['guessed']}, none {m['none']}"
             + "".join(f", {k} {v}" for k, v in s.get("by_provider", {}).items())]
    if p := out.get("provider"):
        lines.append(f"{p['provider']}: looked up {p['looked_up']}, found {p['found']}, "
                     f"credits used about {p['credits_used']}" + (f" (stopped: {p['stopped']})" if p["stopped"] else ""))
    return lines + out["notes"]


MCP_CAP, HOSTED_CAP, PREVIEW = 500, 200, 20
GUESS_COLUMNS = ("guessed_email", "pattern", "evidence", "confidence")


def mcp_enrich(con, crds=None, sql=None, provider=None, recheck=False, fmt="plain", all_rows=False, hosted=False):
    """The MCP tool. Local: writes the CSV and returns summary + first rows + path. Hosted: no guesses, no
    provider, no file; returns the rows (brochure emails, plus name and domain for the rest)."""
    import datetime as dt

    from riagraph import data, providers, queries
    if hosted:
        if provider:
            return {"error": "the hosted server takes no keys: install RIAGraph locally (uvx riagraph) to use your "
                             "own Hunter or Apollo key"}
        out = run(con, crds=crds, sql=sql, guesses=False, cap=HOSTED_CAP)
        rows = [{k: v for k, v in r.items() if k not in GUESS_COLUMNS} for r in out["rows"]]
        return {"as_of": queries.as_of(con), "summary": out["summary"], "notes": out["notes"], "rows": rows}
    client = providers.get(provider) if provider else None
    out = run(con, crds=crds, sql=sql, provider=client, recheck=recheck, cap=MCP_CAP)
    path = data.home() / "exports" / f"{dt.datetime.now():%Y-%m-%d-%H%M%S}-enrich-{fmt}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    n = write_csv(out["rows"], fmt, path=path, all_rows=all_rows)
    return {"as_of": queries.as_of(con), "summary": out["summary"], "notes": out["notes"],
            **({"provider": out["provider"]} if "provider" in out else {}),
            "path": str(path), "rows_written": n, "rows": out["rows"][:PREVIEW]}
