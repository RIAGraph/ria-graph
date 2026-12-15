"""riagraph command.

  riagraph mcp                      run the MCP server over stdio (what agents connect to)
  riagraph serve [--host 127.0.0.1] [--port 8095]   the hosted MCP server over HTTP (see riagraph/hosted.py)
  riagraph data status|update [--if-newer]   show / download the monthly release (checked daily on its own)
  riagraph query "SELECT ..." [--csv [-o file.csv]]   run read-only SQL, print JSON (or every row as CSV)
  riagraph enrich (FILE.csv | --sql "SELECT crd ...") [--hunter|--apollo] [--recheck] [--all]
                  [--format plain|clay|apollo|hunter] [-o out.csv]   contact emails for reps (see README)
  riagraph chart "SELECT ..."       chart a query: text chart here, full chart in the browser
  riagraph release build [--data data] [--out data/release/<date>] [--ship-emails] [--ship-contacts]   build a release
  riagraph release optout EMAIL|@DOMAIN   keep an address (or a whole domain) out of every future release
  riagraph release check DIR [--against manifest|url]   stop a broken build from shipping (exit 1 + reasons)
  riagraph release scrub DB --optout-file F   delete opted-out rows from a built database in place
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path


def _status():
    from riagraph import data
    try:
        return data.status()
    except Exception:  # noqa: BLE001 - a broken file still shows the banner, with the hint to update
        return {"installed": False}


def _enrich(a, ap, data):
    import datetime as dt

    from riagraph import enrich, providers
    if bool(a.file) == bool(a.sql):
        ap.error("enrich needs a CSV file of CRDs or --sql, not both")
    name = "hunter" if a.hunter else "apollo" if a.apollo else None
    try:
        client = providers.get(name) if name else None
        crds = enrich.read_crds(a.file) if a.file else None
        out = enrich.run(data.connect(), crds=crds, sql=a.sql, provider=client, recheck=a.recheck)
    except (providers.ProviderError, ValueError, OSError) as e:
        ap.error(str(e))
    except Exception as e:  # noqa: BLE001 - a bad --sql comes back as DuckDB's own message
        ap.error(f"{type(e).__name__}: {e}")
    path = Path(a.out) if a.out else data.home() / "exports" / f"{dt.datetime.now():%Y-%m-%d-%H%M%S}-enrich.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    n = enrich.write_csv(out["rows"], a.format, path=path, all_rows=a.all)
    for line in enrich.summary_lines(out):
        print(line, file=sys.stderr)
    print(f"{n} rows → {path}", file=sys.stderr)


def main(argv=None):
    from riagraph import banner
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(banner.screen(_status(), color=banner.color_mode()))
        if not argv:
            from riagraph import data
            data.auto_update()
            return
    ap = argparse.ArgumentParser(prog="riagraph", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("mcp")
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8095)
    d = sub.add_parser("data")
    d.add_argument("action", choices=["status", "update"])
    d.add_argument("--if-newer", action="store_true", help="download only if the release is newer than yours")
    q = sub.add_parser("query")
    q.add_argument("sql")
    q.add_argument("--limit", type=int, default=200, help="JSON output only (max 2000)")
    q.add_argument("--csv", action="store_true", help="every row as CSV (for Clay, Apollo, Sheets); no row cap")
    q.add_argument("-o", "--out", help="with --csv: write to this file instead of stdout")
    e = sub.add_parser("enrich", help="contact emails for chosen reps")
    e.add_argument("file", nargs="?", help="CSV with a crd column (or one CRD per line)")
    e.add_argument("--sql", help="read-only SELECT returning a crd column, instead of a file")
    pv = e.add_mutually_exclusive_group()
    pv.add_argument("--hunter", action="store_true", help="look up the rest with your HUNTER_API_KEY")
    pv.add_argument("--apollo", action="store_true", help="look up the rest with your APOLLO_API_KEY")
    e.add_argument("--recheck", action="store_true", help="with --hunter/--apollo: also look up guessed emails")
    e.add_argument("--all", action="store_true", help="apollo/hunter formats: include reps that already have one")
    e.add_argument("--format", default="plain", choices=["plain", "clay", "apollo", "hunter"])
    e.add_argument("-o", "--out", help="output CSV (default: ~/.riagraph/exports/<time>-enrich.csv)")
    c = sub.add_parser("chart")
    c.add_argument("sql")
    c.add_argument("--kind", choices=["bar", "hbar", "line", "area", "scatter"],
                   help="default: line for years/dates, hbar for names, scatter for two numbers")
    c.add_argument("--x", help="label / x column (default: first column)")
    c.add_argument("--y", help="number column (default: first numeric column after x)")
    c.add_argument("--series", help="column that splits the data into colored series")
    c.add_argument("--title")
    c.add_argument("--no-open", action="store_true", help="write the HTML file but don't open the browser")
    r = sub.add_parser("release")
    r.add_argument("action", choices=["build", "check", "optout", "scrub"])
    r.add_argument("dir", nargs="?", help="check: the built release directory (holds manifest.json); "
                                          "optout: the email or @domain; scrub: the .duckdb file")
    r.add_argument("--data", default="data")
    r.add_argument("--out")
    r.add_argument("--against", help="check: manifest file or URL to compare with (default: the published release)")
    r.add_argument("--ship-emails", action="store_true",
                   help="build: include brochure_emails (off until the legal review clears it)")
    r.add_argument("--ship-contacts", action="store_true",
                   help="build: include producer_contacts (off until the legal review clears regulator-filed emails)")
    r.add_argument("--optout-file", help="opt-out list (default: riagraph/data/email_optout.txt in the package)")
    a = ap.parse_args(argv)

    if a.cmd == "mcp":
        from riagraph import server
        server.main()
        return
    if a.cmd == "serve":
        from riagraph import hosted
        hosted.main(a.host, a.port)
        return
    from riagraph import data
    if a.cmd in ("chart", "query", "enrich"):
        data.ensure_installed()
        data.auto_update()
    if a.cmd == "enrich":
        _enrich(a, ap, data)
        return
    if a.cmd == "data":
        if a.action == "status":
            out = data.status()
        else:
            try:
                out = data.update_if_newer() if a.if_newer else data.update()
            except data.UpdateBusy as e:
                out = {"updated": False, "reason": str(e)}
            except OSError as e:  # network failure or a download that failed its checksum: a message, not a traceback
                sys.exit(f"riagraph: {e}")
    elif a.cmd == "chart":
        from riagraph import charts
        con = data.connect()
        out = charts.make_chart(con, a.sql, kind=a.kind, x=a.x, y=a.y, series=a.series, title=a.title,
                                open_browser=not a.no_open)
        if "error" not in out:
            print(f"{out['title']}  (data as of {out['as_of']})\n")
            print(out["text_chart"])
            print(f"\n→ {out['path']}")
            return
    elif a.cmd == "query":
        from riagraph import queries
        con = data.connect()
        if a.csv:
            out = (queries.export_csv(con, a.sql, path=a.out) if a.out else
                   queries.export_csv(con, a.sql, stream=sys.stdout))
            if "error" not in out:
                if a.out:
                    print(f"{out['rows']} rows → {out['path']}  (data as of {out['as_of']})", file=sys.stderr)
                return
        else:
            out = queries.sql(con, a.sql, a.limit)
    elif a.action == "optout":
        from riagraph import release
        if not a.dir or "@" not in a.dir:
            ap.error("release optout needs an email or @domain")
        path = Path(a.optout_file) if a.optout_file else release.OPTOUT
        h = release.optout_hash(a.dir)
        have = path.read_text().split() if path.exists() else []
        if h not in have:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as fh:
                if not have:
                    fh.write("# sha256 of a lowercased email or @domain; add with: riagraph release optout ADDRESS\n")
                fh.write(h + "\n")
        out = {"added": h not in have, "hash": h, "file": str(path)}
    elif a.action == "scrub":
        from riagraph import emails, release
        if not a.dir or not a.optout_file:
            ap.error("release scrub needs the .duckdb file and --optout-file")
        hashes = emails.read_optout(Path(a.optout_file))
        out = {"deleted": release.scrub(a.dir, hashes), "hashes": len(hashes), "db": a.dir}
    elif a.action == "check":
        from riagraph import release
        against = a.against or f"{data._base()}/manifest.json"
        if a.dir is None:
            ap.error("release check needs the release directory")
        new = json.loads((Path(a.dir) / "manifest.json").read_text())
        if against.startswith(("http://", "https://")):
            try:
                old = json.loads(data._fetch(against))
            except Exception as e:  # no published release yet is fine; any other failure is not
                if getattr(e, "code", None) != 404:
                    raise
                old = None
        else:
            old = json.loads(Path(against).read_text())
        problems = release.check(new, old)
        out = {"ok": not problems, "problems": problems, "against": against}
        json.dump(out, sys.stdout, indent=2)
        print()
        if problems:
            sys.exit(1)
        return
    else:
        from riagraph import release
        out = release.build(a.data, a.out or f"{a.data}/release/{date.today().isoformat()}",
                            log=lambda m: print(m, file=sys.stderr), ship_emails=a.ship_emails,
                            ship_contacts=a.ship_contacts,
                            **({"optout": a.optout_file} if a.optout_file else {}))
    json.dump(out, sys.stdout, indent=2, default=str)
    print()
    if isinstance(out, dict) and "error" in out:
        sys.exit(1)


if __name__ == "__main__":
    main()
