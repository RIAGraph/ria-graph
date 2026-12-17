import csv
import gzip
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rep_details as rd

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<IAPDIndividualReport><Indvls>
<Indvl><Info indvlPK="11" lastNm="DOE" firstNm="JANE"/>
 <DRPs><DRP hasRegAction="N" hasCriminal="N" hasBankrupt="Y" hasCivilJudc="N" hasBond="N" hasJudgment="N"
   hasInvstgn="N" hasCustComp="Y" hasTermination="N"/></DRPs>
 <Dsgntns><Dsgntn dsgntnNm="Certified Financial Planner"/><Dsgntn dsgntnNm="Chartered Financial Analyst"/></Dsgntns>
 <OthrBuss><OthrBus desc="Insurance agent at Acme Ins. Call (303) 555-1212 or jane.doe@acme.com"/>
  <OthrBus desc="  "/></OthrBuss>
</Indvl>
<Indvl><Info indvlPK="12"/><DRPs/><Dsgntns/><OthrBuss/></Indvl>
<Indvl><Info indvlPK="13"/>
 <DRPs><DRP hasRegAction="N" hasCriminal="N" hasBankrupt="N" hasCivilJudc="N" hasBond="N" hasJudgment="N"
   hasInvstgn="N" hasCustComp="N" hasTermination="N"/></DRPs>
</Indvl>
</Indvls></IAPDIndividualReport>
"""


def _feed(tmp_path, name="iapd_individuals__IA_INDVL_Feed_12_04_2026.xml.zip"):
    z = tmp_path / "raw" / "2026-12-04" / name
    z.parent.mkdir(parents=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("IA_INDVL_Feed_12_04_2026.xml", FEED)
    return z


def _read(path):
    with gzip.open(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def test_scrub_removes_emails_and_phones():
    assert rd.scrub("Call (303) 555-1212 or jane.doe@acme.com today") == "Call [removed] or [removed] today"
    assert rd.scrub("Real estate 303.555.1212") == "Real estate [removed]"
    assert rd.scrub("OH 43204, (614)485-1188, START") == "OH 43204, [removed], START"
    assert rd.scrub("CA 90064 310)966-1300 KRAV") == "CA 90064 [removed] KRAV"
    assert rd.scrub("Since 2015, 40 hours a month") == "Since 2015, 40 hours a month"


def test_parse_feed(tmp_path):
    reps = list(rd.iter_details(_feed(tmp_path)))
    by = {r["crd"]: r for r in reps}
    assert by["11"]["disclosures"] == ["bankruptcy", "customer complaint"]
    assert by["11"]["designations"] == ["Certified Financial Planner", "Chartered Financial Analyst"]
    assert by["11"]["outside_business"] == ["Insurance agent at Acme Ins. Call [removed] or [removed]"]
    assert by["12"] == {"crd": "12", "disclosures": [], "designations": [], "outside_business": []}
    assert by["13"]["disclosures"] == []


def test_build_writes_three_tables(tmp_path):
    feed = _feed(tmp_path)
    out = rd.build(feed, tmp_path / "rep_details")
    assert out.name == "2026-12-04"
    disc = _read(out / "disclosures.csv.gz")
    assert disc == [{"crd": "11", "customer_complaint": "true", "regulatory": "false", "criminal": "false",
                     "civil": "false", "termination": "false", "bankruptcy": "true", "bond": "false",
                     "judgment": "false", "investigation": "false", "types": "bankruptcy; customer complaint"}]
    assert [r["designation"] for r in _read(out / "designations.csv.gz")] == [
        "Certified Financial Planner", "Chartered Financial Analyst"]
    ob = _read(out / "outside_business.csv.gz")
    assert len(ob) == 1 and ob[0]["crd"] == "11" and "@" not in ob[0]["description"]


def test_newest_feed(tmp_path):
    old = tmp_path / "raw" / "2026-11-17" / "iapd_individuals__IA_INDVL_Feed_11_17_2026.xml.zip"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"")
    new = _feed(tmp_path)
    assert rd.newest_feed(tmp_path / "raw") == new
