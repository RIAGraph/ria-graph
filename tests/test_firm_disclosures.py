import csv
import gzip
import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import firm_disclosures as fd

ITEM11_NO = """<Item11 Q11="N"/><Item11A Q11A1="N" Q11A2="N"/><Item11B Q11B1="N" Q11B2="N"/>
<Item11C Q11C1="N" Q11C2="N" Q11C3="N" Q11C4="N" Q11C5="N"/><Item11D Q11D1="N" Q11D2="N" Q11D3="N" Q11D4="N" Q11D5="N"/>
<Item11E Q11E1="N" Q11E2="N" Q11E3="N" Q11E4="N"/><Item11F Q11F="N"/><Item11G Q11G="N"/>
<Item11H Q11H1A="N" Q11H1B="N" Q11H1C="N" Q11H2="N"/>"""

SEC_FEED = f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDFirmSECReport GenOn="2026-12-04"><Firms>
<Firm><Info FirmCrdNb="100" BusNm="ACME ADVISORS" LegalNm="ACME ADVISORS LLC"/><MainAddr State="NY"/>
 <Filing Dt="2026-03-30"/><FormInfo><Part1A>
 {ITEM11_NO.replace('Q11="N"', 'Q11="Y"').replace('Q11C4="N"', 'Q11C4="Y"').replace('Q11E2="N"', 'Q11E2="Y"')
            .replace('Q11H1C="N"', 'Q11H1C="Y"')}
 </Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="200" BusNm="CLEAN CAPITAL"/><Filing Dt="2026-02-01"/><FormInfo><Part1A>{ITEM11_NO}</Part1A>
 </FormInfo></Firm>
<Firm><Info FirmCrdNb="300" BusNm="NO ITEM 11"/><Filing Dt="2026-02-01"/><FormInfo><Part1A/></FormInfo></Firm>
</Firms></IAPDFirmSECReport>
"""

STATE_FEED = f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDFirmStateReport GenOn="2026-12-04"><Firms>
<Firm><Info FirmCrdNb="400" BusNm="SMALL STATE RIA"/><Filing Dt="2025-11-01"/><FormInfo><Part1A>
 {ITEM11_NO.replace('Q11A1="N"', 'Q11A1="Y"').replace('Q11G="N"', 'Q11G="Y"')}
 </Part1A></FormInfo></Firm>
</Firms></IAPDFirmStateReport>
"""


def _feeds(tmp_path):
    d = tmp_path / "raw" / "2026-12-04"
    d.mkdir(parents=True)
    for name, body in [("iapd_firms_sec__IA_FIRM_SEC_Feed_12_04_2026.xml.gz", SEC_FEED),
                       ("iapd_firms_state__IA_FIRM_STATE_Feed_12_04_2026.xml.gz", STATE_FEED)]:
        with gzip.open(d / name, "wt", encoding="iso-8859-1") as fh:
            fh.write(body)
    return d


def _csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL)
    w.writerows(rows)
    return buf.getvalue()


def _bulk(tmp_path):
    """A tiny SEC bulk zip: two filings for firm 100 (the later one counts), one ERA filing for 500."""
    z = tmp_path / "adv_bulk" / "adv-filing-data-20111105-20241231-part1.zip"
    z.parent.mkdir(parents=True)
    p = "x/x/"
    base = _csv([["FilingID", "DateSubmitted", "1E1"], ["1", "03/01/2023 10:00:00 AM", "100"],
                 ["2", "03/15/2024 10:00:00 AM", "100"], ["3", "05/01/2024 10:00:00 AM", "600"]])
    era = _csv([["FilingID", "DateSubmitted", "1E1"], ["9", "01/02/2024 10:00:00 AM", "500"]])
    reg_head = ["FilingID", "Filed Against", "ReferenceID", "Remove-Affiliate", "Remove-Expired",
                "Remove-Filed in Error"]
    reg = _csv([reg_head, ["1", "Advisory Firm", "11", "", "", ""],  # old filing: ignored
                ["2", "Advisory Firm", "21", "", "", ""], ["2", "Affiliates", "22", "", "", ""],
                ["2", "Firm and Affiliates", "23", "", "", ""],
                ["2", "Affiliates", "24", "Y", "", ""],  # being removed: not counted
                ["2", "Affiliates", "22", "", "", ""]])  # same ReferenceID twice: counted once
    crim = _csv([reg_head, ["2", "Affiliates", "31", "", "", ""], ["9", "Advisory Firm", "91", "", "", ""]])
    civ = _csv([reg_head])
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(p + "IA_ADV_Base_A_20111105_20241231.csv", base.encode("latin-1"))
        zf.writestr(p + "ERA_ADV_Base_20111105_20241231.csv", era.encode("latin-1"))
        zf.writestr(p + "IA_DRP_Regulatory_20210101_20241231.csv", reg.encode("latin-1"))
        zf.writestr(p + "IA_DRP_Criminal_20111105_20241231.csv", crim.encode("latin-1"))
        zf.writestr(p + "ERA_DRP_Criminal_20111105_20241231.csv", crim.encode("latin-1"))
        zf.writestr(p + "IA_DRP_Civil_Judicial_20111105_20241231.csv", civ.encode("latin-1"))
    return z.parent


def _read(path):
    with gzip.open(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def test_item11_flags_from_feed(tmp_path):
    firms = {r["crd"]: r for r in fd.iter_feed_firms(_feeds(tmp_path))}
    a = firms["100"]
    assert a["filed"] == "2026-03-30"
    assert a["items"] == ["11C(4)", "11E(2)", "11H(1)(c)"]
    assert a["flags"] == {"regulatory_sec_cftc", "regulatory_sro", "civil"}
    assert firms["200"]["items"] == [] and firms["200"]["flags"] == set()
    assert firms["300"]["items"] == []
    assert firms["400"]["flags"] == {"criminal", "pending_proceeding"}


def test_drp_counts_use_each_firms_last_bulk_filing(tmp_path):
    counts = fd.drp_counts(_bulk(tmp_path))
    assert counts["100"] == {"drp_filed": "2024-03-15", "drps_firm": 2, "drps_affiliates": 2, "drps_criminal": 1,
                             "drps_regulatory": 3, "drps_civil": 0}
    assert counts["500"]["drps_firm"] == 1 and counts["500"]["drps_criminal"] == 1
    assert counts["600"] == {"drp_filed": "2024-05-01", "drps_firm": 0, "drps_affiliates": 0, "drps_criminal": 0,
                             "drps_regulatory": 0, "drps_civil": 0}


def test_build_keeps_only_firms_with_a_disclosure(tmp_path):
    out = fd.build(_feeds(tmp_path), tmp_path / "out", bulk_dir=_bulk(tmp_path))
    assert out.name == "2026-12-04"
    rows = {r["crd"]: r for r in _read(out / "firm_disclosures.csv.gz")}
    assert set(rows) == {"100", "400"}
    a = rows["100"]
    assert a["as_of"] == "2026-12-04" and a["filed"] == "2026-03-30"
    assert a["regulatory_sec_cftc"] == "true" and a["criminal"] == "false" and a["civil"] == "true"
    assert a["items"] == "11C(4); 11E(2); 11H(1)(c)"
    assert a["types"] == "SEC/CFTC regulatory; SRO regulatory; civil court"
    assert a["drps_firm"] == "2" and a["drp_filed"] == "2024-03-15"
    assert rows["400"]["drps_firm"] == ""  # no bulk filing: counts blank, not zero


def test_build_without_bulk(tmp_path):
    out = fd.build(_feeds(tmp_path), tmp_path / "out", bulk_dir=None)
    rows = _read(out / "firm_disclosures.csv.gz")
    assert len(rows) == 2 and all(r["drps_firm"] == "" for r in rows)
