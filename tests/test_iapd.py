import csv
import io
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import iapd as lm

INDVL = """<Indvl>
  <Info lastNm="DOE" firstNm="JANE" indvlPK="123" actvAGReg="Y"/>
  <CrntEmps>
    <CrntEmp orgNm="CETERA" orgPK="105644" city="NEWARK" state="NJ">
      <CrntRgstns><CrntRgstn regAuth="NJ" regCat="RA" st="APPROVED" stDt="2026-10-27"/>
                  <CrntRgstn regAuth="NY" regCat="RA" st="APPROVED" stDt="2026-11-02"/></CrntRgstns>
      <BrnchOfLocs><BrnchOfLoc city="VERONA " state="NJ"/></BrnchOfLocs>
    </CrntEmp>
  </CrntEmps>
  <Exms><Exm exmCd="S7" exmDt="2005-05-04"/><Exm exmCd="S66" exmDt="2013-06-03"/></Exms>
  <PrevRgstns>
    <PrevRgstn orgPK="6413" regBeginDt="2019-10-01" regEndDt="2026-11-04"/>
    <PrevRgstn orgPK="7691" regBeginDt="2016-05-09" regEndDt="2019-10-01"/>
  </PrevRgstns>
  <EmpHss><EmpHs fromDt="05/2004" orgNm="X"/></EmpHss>
</Indvl>"""


def rep(crd, spells, branch=("CITY", "ST"), exams=()):
    return lm.Rep(crd=crd, spells=[(f, date.fromisoformat(b), date.fromisoformat(e) if e else None) for f, b, e in spells],
                  first=min(date.fromisoformat(b) for _, b, _ in spells), exams=set(exams), branch={s[0]: branch for s in spells})


# --- parsing -----------------------------------------------------------------

def test_parse_indvl_spells_current_branch_and_first_date():
    r = lm.parse_indvl(ET.fromstring(INDVL))
    assert r["crd"] == "123"
    assert ["105644", "2026-10-27", None] in r["spells"]  # current spell starts at earliest current registration
    assert ["6413", "2019-10-01", "2026-11-04"] in r["spells"]
    assert r["branch"] == {"105644": ["VERONA", "NJ"]}
    assert r["exams"] == ["S66", "S7"]
    assert r["first"] == "2004-05-01"  # earliest of exams, spells, employment history


def test_load_feed_reads_every_file_in_zip(tmp_path):
    z = tmp_path / "feed.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a.xml", f"<IAPDIndividualReport><Indvls>{INDVL}</Indvls></IAPDIndividualReport>")
        zf.writestr("b.xml", f"<IAPDIndividualReport><Indvls>{INDVL.replace('123', '456')}</Indvls></IAPDIndividualReport>")
    assert sorted(r["crd"] for r in lm.iter_feed(z)) == ["123", "456"]


# --- moves -------------------------------------------------------------------

def test_move_is_end_at_one_firm_then_start_at_another_within_a_year():
    r = rep("1", [("A", "2015-01-01", "2020-03-01"), ("B", "2020-03-15", None)])
    assert lm.find_moves([r]) == [lm.Move("1", "A", "B", date(2020, 3, 1))]


def test_no_move_when_gap_over_a_year_or_already_dual_registered():
    gap = rep("1", [("A", "2015-01-01", "2018-01-01"), ("B", "2019-06-01", None)])
    dual = rep("2", [("A", "2015-01-01", "2020-03-01"), ("B", "2016-01-01", None)])  # B held alongside A
    assert lm.find_moves([gap, dual]) == []


def test_mass_transfer_excluded_but_team_move_kept():
    # firm A has 10 reps; 6 go to B the same month (acquisition), firm C has 20 reps and 3 go to D (team move)
    reps = [rep(f"a{i}", [("A", "2010-01-01", "2020-05-10" if i < 6 else None)] + ([("B", "2020-05-11", None)] if i < 6 else []))
            for i in range(10)]
    reps += [rep(f"c{i}", [("C", "2010-01-01", "2021-02-01" if i < 3 else None)] + ([("D", "2021-02-02", None)] if i < 3 else []))
             for i in range(20)]
    hist = lm.History(reps)
    assert {(m.src, m.dst) for m in hist.voluntary} == {("C", "D")}
    assert len(hist.voluntary) == 3
    assert ("A", lm.ym(date(2020, 5, 1))) in hist.mass_firm_month


# --- features and labels -----------------------------------------------------

def test_diff_snapshots_finds_movers_and_branch_colleagues_left_behind():
    prev = {"1": {"firms": {"A"}, "branch": {"A": ("DALLAS", "TX")}},
            "2": {"firms": {"A"}, "branch": {"A": ("DALLAS", "TX")}},
            "3": {"firms": {"A"}, "branch": {"A": ("AUSTIN", "TX")}},
            "4": {"firms": {"A"}, "branch": {"A": ("DALLAS", "TX")}}}
    cur = {"1": {"firms": {"B"}, "branch": {"B": ("DALLAS", "TX")}},
           "2": {"firms": {"A"}, "branch": {"A": ("DALLAS", "TX")}},
           "3": {"firms": {"A"}, "branch": {"A": ("AUSTIN", "TX")}}}  # 4 left the industry: not a move
    movers, alerts = lm.diff_snapshots(prev, cur)
    assert movers == [{"crd": "1", "from_firm": "A", "to_firm": "B", "branch_city": "DALLAS", "branch_state": "TX"}]
    assert alerts == [{"crd": "2", "firm": "A", "branch_city": "DALLAS", "branch_state": "TX", "branch_size": 3,
                       "colleagues_left": 1, "left_crds": "1"}]


def test_no_alerts_at_big_branches():
    prev = {str(i): {"firms": {"A"}, "branch": {"A": ("NYC", "NY")}} for i in range(60)}
    cur = {str(i): {"firms": {"A"}, "branch": {"A": ("NYC", "NY")}} for i in range(1, 60)}
    cur["0"] = {"firms": {"B"}, "branch": {"B": ("NYC", "NY")}}
    movers, alerts = lm.diff_snapshots(prev, cur)
    assert len(movers) == 1 and alerts == []


# --- firm history file (SEC monthly RIA CSV) -----------------------------------

def test_read_sec_ria_csv_aum_and_employees():
    text = ("Organization CRD#,5F(2)(c),5B(1) How many employees\r\n"
            "105644,\"1,234,567\",12\r\n"
            "999,,\r\n")
    got = lm.read_sec_ria_rows(csv.DictReader(io.StringIO(text)))
    assert got == {"105644": (1.234567, 12)}


# --- outcomes ------------------------------------------------------------------

def test_firm_file_rows_handles_pipe_text_and_xlsx(tmp_path):
    z1 = tmp_path / "ia073007.zip"
    with zipfile.ZipFile(z1, "w") as zf:
        zf.writestr("x.txt", "Organization CRD #|5F(2)(c)|5B(1)\n105644|2000000|3\n")
    assert lm.read_sec_ria_rows(lm.firm_file_rows(z1)) == {"105644": (2.0, 3)}

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Organization CRD#", "5F(2)(c)", "5B(1)"])
    ws.append([105644, 5000000, 7])
    buf = io.BytesIO()
    wb.save(buf)
    z2 = tmp_path / "ia010215.zip"
    with zipfile.ZipFile(z2, "w") as zf:
        zf.writestr("report.xlsx", buf.getvalue())
    assert lm.read_sec_ria_rows(lm.firm_file_rows(z2)) == {"105644": (5.0, 7)}


def test_placeholder_file_without_crd_column_gives_nothing():
    text = 'The file for "Registered Investment Advisers, January 2019" is unavailable due to the shutdown.\n'
    assert lm.read_sec_ria_rows(csv.DictReader(io.StringIO(text))) == {}


def test_bare_xlsx_file_and_month_from_names(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["Organization CRD#", "5F(2)(c)", "5B(1)"])
    wb.active.append([7, 3000000, 2])
    p = tmp_path / "ia09022025.xlsx"
    wb.save(p)
    assert lm.read_sec_ria_rows(lm.firm_file_rows(p)) == {"7": (3.0, 2)}
    assert lm.sec_ria_file_month("/x/ia09022025.xlsx") == (2025, 9)
    assert lm.sec_ria_file_month("/x/ia042125.xlsx") == (2025, 4)
    assert lm.sec_ria_file_month("/x/ia122025.zip") == (2025, 12)
    assert lm.sec_ria_file_month("/x/ia042025-exempt.xlsx") is None
