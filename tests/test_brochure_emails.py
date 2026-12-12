import csv
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import brochure_emails as be


def _rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def _snapshot(d, people):
    d.mkdir(parents=True, exist_ok=True)
    (d / "people.json.gz").write_bytes(gzip.compress(json.dumps(people).encode()))


def _read(path):
    with gzip.open(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def test_kind():
    assert be.kind_of("info") == "role"
    assert be.kind_of("compliance.dept") == "role"
    assert be.kind_of("hrobinson") == "other"  # "hr" only as a whole word
    assert be.kind_of("hr") == "role"
    assert be.kind_of("jane.doe") == "other"


def test_match_rep():
    reps = [("1", "JANE DOE"), ("2", "JOHN ROE"), ("3", "Jane Dorsey")]
    assert be.match_rep("jane.doe", reps) == ("1", "JANE DOE")
    assert be.match_rep("jroe", reps) == ("2", "JOHN ROE")
    assert be.match_rep("jane", reps) is None  # two Janes: ambiguous
    assert be.match_rep("info", reps) is None


def test_build(tmp_path):
    rows = tmp_path / "rows.jsonl"
    _rows(rows, [
        {"crd": "100", "brochure_id": "11", "date": "2025-03-01", "firm_name": "ACME WEALTH",
         "text": "Contact Jane at jane.doe@acmewealth.com or info@acmewealth.com. Old: jdoe@gmail.com"},
        {"crd": "100", "brochure_id": "12", "date": "2026-03-01", "firm_name": "ACME WEALTH",
         "text": "Questions: JANE.DOE@ACMEWEALTH.COM. Logo: banner@2x.png"},
        {"crd": "200", "brochure_id": "21", "date": "2026-01-01", "firm_name": "BETA ADVISORS", "text": "No email."},
    ])
    _snapshot(tmp_path / "snap", {"1": {"name": "JANE DOE", "cur": {"100": ["2025-06-01", "ACME WEALTH"]}},
                                  "2": {"name": "JOHN ROE", "cur": {"200": ["2020-01-01", "BETA ADVISORS"]}}})
    out = tmp_path / "out"
    stats = be.build(rows, tmp_path / "snap", out)
    got = {r["email"]: r for r in _read(out / "emails.csv.gz")}
    assert set(got) == {"jane.doe@acmewealth.com", "info@acmewealth.com", "jdoe@gmail.com"}  # policy is in release
    jane = got["jane.doe@acmewealth.com"]
    assert (jane["crd"], jane["brochure_id"], jane["brochure_date"]) == ("100", "12", "2026-03-01")  # newest wins
    assert (jane["kind"], jane["rep_crd"], jane["rep_name"]) == ("person", "1", "JANE DOE")
    assert jane["source_url"].endswith("BRCHR_VRSN_ID=12")
    assert got["info@acmewealth.com"]["kind"] == "role" and got["info@acmewealth.com"]["rep_crd"] == ""
    assert stats["brochures"] == 3 and stats["emails"] == 3
