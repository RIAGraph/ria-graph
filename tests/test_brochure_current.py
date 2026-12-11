import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import brochure_current as bc

FEED = ('<?xml version="1.0" encoding="ISO-8859-1"?><IAPDFirmSECReport><Firms>'
        '<Firm><Info FirmCrdNb="1" BusNm="A"/><Rgstn FirmType="Registered" St="APPROVED"/></Firm>'
        '<Firm><Info FirmCrdNb="2" BusNm="B"/><Rgstn FirmType="ERA" St="ACTIVE"/></Firm>'
        '<Firm><Info FirmCrdNb="3" BusNm="C"/><Rgstn FirmType="Registered" St="APPROVED"/></Firm>'
        '</Firms></IAPDFirmSECReport>')


def test_registered_firms_skips_era(tmp_path):
    p = tmp_path / "f.xml.gz"
    p.write_bytes(gzip.compress(FEED.encode("latin-1")))
    assert bc.registered_firms([p]) == {"1": "A", "3": "C"}


def test_iso_date():
    assert bc.iso_date("12/6/2026") == "2026-12-06"
    assert bc.iso_date("") == ""


def test_store_records_rows_and_resumes(tmp_path):
    s = bc.Store(tmp_path, "2026-12-09", {"1": "A", "3": "C", "5": "E"})
    assert s.todo(10) == ["1", "3", "5"]
    s.add_brochure("1", "999", "A FORM ADV PART 2A", "12/6/2026", "brochure text")
    s.finish("1", "ok", 1)
    s.finish("3", "none", 0)
    s.finish("5", "error", 0)
    s2 = bc.Store(tmp_path, "2026-12-09", {"1": "A", "3": "C", "5": "E"})
    assert s2.todo(10) == ["5"]  # errors are retried
    assert s2.counts() == {"ok": 1, "none": 1, "error": 1, "todo": 1, "brochures": 1}
    out = s2.export()
    rows = [json.loads(line) for line in gzip.open(out, "rt")]
    assert rows == [{"crd": "1", "brochure_id": "999", "version": "", "date": "2026-12-06", "file": "iapd_1_999",
                     "firm_name": "A", "sec_number": "", "brochure_name": "A FORM ADV PART 2A", "filing_id": "",
                     "text": "brochure text"}]
    assert out.name == "iapd_current_2026-12-09.jsonl.gz"


def test_store_skips_duplicate_brochure(tmp_path):
    s = bc.Store(tmp_path, "d", {"1": "A"})
    s.add_brochure("1", "999", "n", "1/2/2026", "t")
    s.add_brochure("1", "999", "n", "1/2/2026", "t")
    assert s.counts()["brochures"] == 1
