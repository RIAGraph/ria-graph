"""riagraph command.

  riagraph mcp                      run the MCP server over stdio (what agents connect to)
  riagraph data status|update       show / download the monthly release
  riagraph query "SELECT ..."       run read-only SQL against it, print JSON
  riagraph release build [--data data] [--out data/release/<date>]   build a release from pipeline outputs
"""

import argparse
import json
import sys
from datetime import date


def main(argv=None):
    ap = argparse.ArgumentParser(prog="riagraph", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("mcp")
    d = sub.add_parser("data")
    d.add_argument("action", choices=["status", "update"])
    q = sub.add_parser("query")
    q.add_argument("sql")
    q.add_argument("--limit", type=int, default=200)
    r = sub.add_parser("release")
    r.add_argument("action", choices=["build"])
    r.add_argument("--data", default="data")
    r.add_argument("--out")
    a = ap.parse_args(argv)

    if a.cmd == "mcp":
        from riagraph import server
        server.main()
        return
    from riagraph import data
    if a.cmd == "data":
        out = data.status() if a.action == "status" else data.update()
    elif a.cmd == "query":
        from riagraph import queries
        con = data.connect()
        out = queries.sql(con, a.sql, a.limit)
    else:
        from riagraph import release
        out = release.build(a.data, a.out or f"{a.data}/release/{date.today().isoformat()}",
                            log=lambda m: print(m, file=sys.stderr))
    json.dump(out, sys.stdout, indent=2, default=str)
    print()
    if isinstance(out, dict) and "error" in out:
        sys.exit(1)


if __name__ == "__main__":
    main()
