"""Rep disclosures, designations and outside business from the IAPD individuals feed.

The feed iapd.py already downloads (data/raw/<date>/iapd_individuals__*.zip) carries, per rep:
  <DRP has*="Y|N">           which kinds of disclosure the rep has (flags only; details live on adviserinfo.sec.gov)
  <Dsgntn dsgntnNm>          professional designations (CFP, ChFC, CFA, PFS, CIC)
  <OthrBus desc>             outside business activities, free text (emails and phone numbers are scrubbed)

  build [--feed ZIP] [--out data/rep_details]
  -> data/rep_details/<feed date>/disclosures.csv.gz, designations.csv.gz, outside_business.csv.gz
"""

import argparse
import csv
import gzip
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# feed attribute -> column name
FLAGS = [("hasCustComp", "customer_complaint"), ("hasRegAction", "regulatory"), ("hasCriminal", "criminal"),
         ("hasCivilJudc", "civil"), ("hasTermination", "termination"), ("hasBankrupt", "bankruptcy"),
         ("hasBond", "bond"), ("hasJudgment", "judgment"), ("hasInvstgn", "investigation")]

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE_RE = re.compile(r"(\+?1[-. ]?)?\(?\b\d{3}\)?[-. ]?\d{3}[-. ]\d{4}\b")
FEED_DATE_RE = re.compile(r"_(\d{2})_(\d{2})_(\d{4})\.xml\.zip$")


def scrub(text):
    """Drop email addresses and phone numbers from free text."""
    text = EMAIL_RE.sub("[removed]", text)
    return PHONE_RE.sub("[removed]", text)


def parse_indvl(el):
    crd = el.find("Info").get("indvlPK")
    flags = set()
    for d in el.findall("DRPs/DRP"):
        flags |= {col for attr, col in FLAGS if d.get(attr) == "Y"}
    designations = sorted({x.get("dsgntnNm").strip() for x in el.findall("Dsgntns/Dsgntn") if
                           (x.get("dsgntnNm") or "").strip()})
    outside = []
    for x in el.findall("OthrBuss/OthrBus"):
        t = " ".join((x.get("desc") or "").split())
        if t:
            outside.append(scrub(t).rstrip())
    return {"crd": crd, "disclosures": sorted(c.replace("_", " ") for c in flags), "designations": designations,
            "outside_business": outside}


def iter_details(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        for name in sorted(zf.namelist()):
            for _, el in ET.iterparse(zf.open(name)):
                if el.tag == "Indvl":
                    yield parse_indvl(el)
                    el.clear()


def feed_date(zip_path):
    m = FEED_DATE_RE.search(Path(zip_path).name)
    if not m:
        raise ValueError(f"no date in feed name {zip_path}")
    return f"{m.group(3)}-{m.group(1)}-{m.group(2)}"


def newest_feed(raw_dir):
    feeds = [p for p in Path(raw_dir).glob("20*/iapd_individuals__*.zip") if FEED_DATE_RE.search(p.name)]
    return max(feeds, key=feed_date) if feeds else None


def _writer(path, header):
    fh = gzip.open(path, "wt", newline="")
    w = csv.writer(fh)
    w.writerow(header)
    return fh, w


def build(feed, out_root):
    out = Path(out_root) / feed_date(feed)
    out.mkdir(parents=True, exist_ok=True)
    cols = [c for _, c in FLAGS]
    files = {"disclosures": _writer(out / "disclosures.csv.gz", ["crd", *cols, "types"]),
             "designations": _writer(out / "designations.csv.gz", ["crd", "designation"]),
             "outside_business": _writer(out / "outside_business.csv.gz", ["crd", "description"])}
    counts = {"reps": 0, "disclosures": 0, "designations": 0, "outside_business": 0}
    try:
        for r in iter_details(feed):
            counts["reps"] += 1
            if r["disclosures"]:
                have = {t.replace(" ", "_") for t in r["disclosures"]}
                files["disclosures"][1].writerow([r["crd"], *("true" if c in have else "false" for c in cols),
                                                  "; ".join(r["disclosures"])])
                counts["disclosures"] += 1
            for d in r["designations"]:
                files["designations"][1].writerow([r["crd"], d])
                counts["designations"] += 1
            for t in r["outside_business"]:
                files["outside_business"][1].writerow([r["crd"], t])
                counts["outside_business"] += 1
    finally:
        for fh, _ in files.values():
            fh.close()
    (out / "summary.json").write_text(json.dumps({"feed": str(feed), **counts}, indent=2))
    print(json.dumps(counts))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--feed", help="IAPD individuals zip (default: newest in data/raw)")
    b.add_argument("--out", default=str(ROOT / "data" / "rep_details"))
    args = ap.parse_args(argv)
    feed = Path(args.feed) if args.feed else newest_feed(ROOT / "data" / "raw")
    if not feed:
        raise SystemExit("no IAPD individuals feed found; run scripts/iapd.py snapshot first")
    build(feed, args.out)


if __name__ == "__main__":
    main()
