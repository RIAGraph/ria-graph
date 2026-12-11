"""Current (2025-26) Form ADV Part 2 brochures for every SEC-registered RIA, fetched through Chrome.

The SEC stopped publishing brochures in bulk after 2024, and the IAPD brochure links return 404 to scripts
(Cloudflare), so the fetch runs in a Chrome tab on files.adviserinfo.sec.gov. This script is the local side: it
serves the to-do list, takes each PDF the page posts back, runs pdftotext, and keeps the text. IAPD only serves a
firm's current brochures, so this is one snapshot per firm, not every 2025 filing.

  1. .venv/bin/python scripts/brochure_current.py serve --firms data/raw/<date>/iapd_firms_sec__*.xml.gz
  2. In Chrome, open any https://files.adviserinfo.sec.gov/IAPD/Content/Common/crd_iapd_Brochure.aspx?BRCHR_VRSN_ID=...
     page and run the snippet from `brochure_current.py js` in it (DevTools console).
     Progress: GET http://127.0.0.1:8765/status. Stop and restart either side at any time; finished firms are kept.
  3. .venv/bin/python scripts/brochure_current.py export   (-> data/raw/sec_brochures_archive/iapd_current_<date>.jsonl.gz,
     same row format as brochure_archive.py, so brochure_fields.py picks it up)

Work files: data/raw/sec_brochures_current/<date>/{rows,state}.jsonl
"""
import argparse
import datetime as dt
import gzip
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
WORK_DIR = ROOT / "data" / "raw" / "sec_brochures_current"
ARCHIVE_DIR = ROOT / "data" / "raw" / "sec_brochures_archive"
PORT = 8765


def registered_firms(paths):
    """IAPD SEC firm feed -> {crd: name} for registered firms (exempt reporting advisers have no brochure)."""
    out = {}
    for p in paths:
        opener = gzip.open if str(p).endswith(".gz") else open
        with opener(p, "rb") as fh:
            for _, el in ET.iterparse(fh):
                if el.tag != "Firm":
                    continue
                info, reg = el.find("Info"), el.find("Rgstn")
                if reg is not None and reg.get("FirmType") == "Registered":
                    out[info.get("FirmCrdNb")] = info.get("BusNm") or info.get("LegalNm") or ""
                el.clear()
    return out


def iso_date(mdy):
    if not mdy:
        return ""
    m, d, y = (int(x) for x in mdy.split("/"))
    return f"{y:04d}-{m:02d}-{d:02d}"


def pdftotext(data):
    p = subprocess.run(["pdftotext", "-q", "-", "-"], input=data, capture_output=True, timeout=120)
    if p.returncode != 0 and not p.stdout:
        raise ValueError(f"pdftotext exit {p.returncode}")
    return p.stdout.decode("utf-8", "replace")


class Store:
    """rows.jsonl holds one brochure per line; state.jsonl one finished firm per line (last status wins)."""

    def __init__(self, root, run_date, firms):
        self.dir = Path(root) / run_date
        self.dir.mkdir(parents=True, exist_ok=True)
        self.run_date, self.firms, self.lock = run_date, firms, Lock()
        self.rows_path, self.state_path = self.dir / "rows.jsonl", self.dir / "state.jsonl"
        self.status, self.seen = {}, set()
        if self.state_path.exists():
            for line in self.state_path.read_text().splitlines():
                r = json.loads(line)
                self.status[r["crd"]] = r["status"]
        if self.rows_path.exists():
            with open(self.rows_path) as fh:
                for line in fh:
                    r = json.loads(line)
                    self.seen.add((r["crd"], r["brochure_id"]))
        self.handed_out = set()

    def todo(self, n):
        with self.lock:
            out = [c for c in self.firms if self.status.get(c) not in ("ok", "none") and c not in self.handed_out][:n]
            self.handed_out.update(out)
            return out

    def add_brochure(self, crd, vid, name, mdy, text):
        with self.lock:
            if (crd, vid) in self.seen:
                return
            row = {"crd": crd, "brochure_id": vid, "version": "", "date": iso_date(mdy), "file": f"iapd_{crd}_{vid}",
                   "firm_name": self.firms.get(crd, ""), "sec_number": "", "brochure_name": name, "filing_id": "",
                   "text": text}
            with open(self.rows_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.seen.add((crd, vid))

    def finish(self, crd, status, n):
        with self.lock:
            self.status[crd] = status
            self.handed_out.discard(crd)
            with open(self.state_path, "a") as fh:
                fh.write(json.dumps({"crd": crd, "status": status, "brochures": n}) + "\n")

    def counts(self):
        c = {"ok": 0, "none": 0, "error": 0}
        for s in self.status.values():
            c[s] = c.get(s, 0) + 1
        c["todo"] = sum(1 for f in self.firms if self.status.get(f) not in ("ok", "none"))
        c["brochures"] = len(self.seen)
        return c

    def export(self, out_dir=None):
        out = Path(out_dir or self.dir) / f"iapd_current_{self.run_date}.jsonl.gz"
        tmp = Path(str(out) + ".part")
        with open(self.rows_path, encoding="utf-8") as src, gzip.open(tmp, "wt", encoding="utf-8") as dst:
            for line in src:
                dst.write(line)
        tmp.replace(out)
        return out


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj=None):
            body = json.dumps(obj if obj is not None else {}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self._cors()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "https://files.adviserinfo.sec.gov")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def do_OPTIONS(self):  # noqa: N802
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/todo":
                return self._send(200, store.todo(int(q.get("n", 20))))
            if u.path == "/status":
                return self._send(200, store.counts())
            self._send(404)

        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if u.path == "/brochure":
                try:
                    store.add_brochure(q["crd"], q["id"], q.get("name", ""), q.get("date", ""), pdftotext(data))
                except Exception as e:
                    return self._send(422, {"error": repr(e)})
                return self._send(200)
            if u.path == "/finish":
                store.finish(q["crd"], q["status"], int(q.get("n", 0)))
                return self._send(200)
            self._send(404)

        def log_message(self, *a):
            pass
    return H


JS = r"""
(async () => {
  const L = 'http://127.0.0.1:%d', W = 3;
  window.__bc = {done: 0, brochures: 0, errors: 0, stop: false, last: ''};
  const st = window.__bc;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  async function get(u, tries = 4) {
    for (let i = 0; i < tries; i++) {
      try { const r = await fetch(u); if (r.ok) return r; if (r.status === 404) return r; } catch (e) {}
      await sleep(5000 * (i + 1));
    }
    throw new Error('failed ' + u);
  }
  async function firm(crd) {
    const d = await (await get('https://api.adviserinfo.sec.gov/search/firm/' + crd)).json();
    const hit = d.hits && d.hits.hits && d.hits.hits[0];
    const list = hit ? ((JSON.parse(hit._source.iacontent).brochures || {}).brochuredetails || []) : [];
    let n = 0;
    for (const b of list) {
      const r = await get('/IAPD/Content/Common/crd_iapd_Brochure.aspx?BRCHR_VRSN_ID=' + b.brochureVersionID);
      if ((r.headers.get('content-type') || '').indexOf('pdf') < 0) continue;
      const q = new URLSearchParams({crd, id: b.brochureVersionID, name: b.brochureName || '', date: b.dateSubmitted || ''});
      const p = await fetch(L + '/brochure?' + q, {method: 'POST', body: await r.arrayBuffer()});
      if (p.ok) n++;
    }
    const status = list.length === 0 ? 'none' : (n ? 'ok' : 'error');
    await fetch(L + '/finish?' + new URLSearchParams({crd, status, n}), {method: 'POST'});
    st.brochures += n;
  }
  async function worker() {
    while (!st.stop) {
      const batch = await (await fetch(L + '/todo?n=10')).json();
      if (!batch.length) return;
      for (const crd of batch) {
        if (st.stop) return;
        try { await firm(crd); } catch (e) {
          st.errors++; st.last = String(e);
          await fetch(L + '/finish?' + new URLSearchParams({crd, status: 'error', n: 0}), {method: 'POST'}).catch(() => {});
        }
        st.done++;
      }
    }
  }
  await Promise.all(Array.from({length: W}, worker));
  st.finished = true;
})();
'started'
""" % PORT


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--firms", nargs="+", required=True, help="IAPD SEC firm feed xml(.gz)")
    s.add_argument("--date", default=dt.date.today().isoformat(), help="run folder name (reuse it to resume)")
    sub.add_parser("js")
    e = sub.add_parser("export")
    e.add_argument("--date", default=dt.date.today().isoformat())
    a = ap.parse_args(argv)
    if a.cmd == "js":
        print(JS)
    elif a.cmd == "serve":
        firms = registered_firms(a.firms)
        store = Store(WORK_DIR, a.date, firms)
        print(f"{len(firms):,} registered firms; {json.dumps(store.counts())}; http://127.0.0.1:{PORT}", flush=True)
        ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(store)).serve_forever()
    elif a.cmd == "export":
        store = Store(WORK_DIR, a.date, {})
        out = store.export(ARCHIVE_DIR)
        print(f"{len(store.seen):,} brochures -> {out}")


if __name__ == "__main__":
    sys.exit(main())
