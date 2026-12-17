import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import adv_schedules as ad
import adv_state_items as st

# Layout copied from real marked text of IAPD Form ADV PDFs (2026-12-17); [x]/[ ] are checkboxes, (o)/( ) radios.
TEXT = """FORM ADV
Primary Business Name: LOREM WEALTH LLC CRD Number: 999001
Other-Than-Annual Amendment - All Sections Rev. 10/2021
5/26/2026 5:24:04 PM
Item 5 Information About Your Advisory Business - Employees, Clients, and Compensation
B. (1) Approximately how many of the employees reported in 5.A. perform investment advisory functions (including research)?
2
(2) Approximately how many of the employees reported in 5.A. are registered representatives of a broker-dealer?
3
(1) Number of (2) Fewer than (3) Amount of Regulatory Assets
Type of Client Client(s) 5 Clients under Management
(a) Individuals (other than high net worth individuals) 12 [ ] $ 1,568,629
(b) High net worth individuals [x] $ 322,586
(c) Banking or thrift institutions [ ] $
(d) Investment companies $
(f) Pooled investment vehicles (other than investment companies and $
business development companies)
(g) Pension and profit sharing plans (but not the plan participants or 1,200 [ ] $ 9,000
government pension plans)
(n) Other: [ ] $
Compensation Arrangements
E. You are compensated for your investment advisory services by (check all that apply):
[x] (1) A percentage of assets under your management
[ ] (2) Hourly charges
[x] (4) Fixed fees (other than subscription fees)
[ ] (6) Performance-based fees
Item 5 Information About Your Advisory Business - Regulatory Assets Under Management
F. (1) Do you provide continuous and regular supervisory or management services to securities portfolios? (o) ( )
Item 5 Information About Your Advisory Business - Advisory Activities
G. What type(s) of advisory services do you provide? Check all that apply.
[x] (1) Financial planning services
[ ] (2) Portfolio management for individuals and/or small businesses
[x] (6) Pension consulting services
[x] (12) Other(specify): TAX PREPARATION
H. If you provide financial planning services, to how many clients did you provide these services during your last fiscal year?
(o) 0
Yes No
I. (1) Do you participate in a wrap fee program? (o) ( )
K. Separately Managed Account Clients
SECTION 5.K.(1) Separately Managed Accounts
(a) Asset Type Mid-year End of year
(i) Exchange-Traded Equity Securities % %
(b) Asset Type End of year
(i) Exchange-Traded Equity Securities 60 %
(iii) U.S. Government/Agency Bonds 25 %
(x) Securities Issued by Pooled Investment Vehicles (other than Registered Investment Companies or Business Development 0 %
Companies)
(xi) Cash and Cash Equivalents 15 %
SECTION 5.K.(2) Separately Managed Accounts - Use of Borrowingsand Derivatives
[x] No information is required to be reported in this Section 5.K.(2) per the instructions of this Section 5.K.(2)
Item 6 Other Business Activities
A. You are actively engaged in business as a (check all that apply):
[ ] (1) broker-dealer (registered or unregistered)
[x] (6) insurance broker or agent
[x] (12) accountant or accounting firm
If you engage in other business using a name that is different from the names reported in Items 1.A. or 1.B.(1), complete Section 6.A.
B. (1) Are you actively engaged in any other business not listed in Item 6.A. (other than giving investment advice)? (o) ( )
Item 7 Financial Industry Affiliations
You have a related person that is a (check all that apply):
[x] (1) broker-dealer, municipal securities dealer, or government securities broker or dealer (registered or unregistered)
[ ] (2) other investment adviser (including financial planners)
[x] (16) sponsor, general partner, managing member (or equivalent) of pooled investment vehicles
Note that Item 7.A. should not be used to disclose that some of your employees perform investment advisory functions
Item 7 Private Fund Reporting
B. Are you an adviser to any private fund? ( ) (o)
Item 8 Participation or Interest in Client Transactions
[x] (1) buy securities for yourself from advisory clients
"""


def test_parse_items_reads_checkboxes_and_tables():
    v = st.parse_items(TEXT)
    assert v["5G1"] == "Y" and v["5G2"] == "N" and v["5G6"] == "Y" and v["5G12"] == "Y"
    assert v["5G12-Other"] == "TAX PREPARATION"
    assert v["5E1"] == "Y" and v["5E4"] == "Y" and v["5E6"] == "N"
    assert v["6A6"] == "Y" and v["6A12"] == "Y" and v["6A1"] == "N"
    assert v["7A1"] == "Y" and v["7A16"] == "Y" and v["7A2"] == "N"
    assert "8A1" not in v and "5K2" not in v  # Item 8 and 5.K.(2) boxes are not Item 5-7 tags
    assert v["5I1"] == "Y" and v["5B2"] == "3"
    assert (v["5D.a.1"], v["5D.a.2"], v["5D.a.3"]) == ("12", "N", "1,568,629")
    assert (v["5D.b.1"], v["5D.b.2"], v["5D.b.3"]) == ("", "Y", "322,586")
    assert (v["5D.g.1"], v["5D.g.3"]) == ("1,200", "9,000")
    assert v.get("5D.c.2") == "N" and not v.get("5D.d.3")
    assert v["SMA.i"] == "60" and v["SMA.iii"] == "25" and v["SMA.x"] == "0" and v["SMA.xi"] == "15"
    assert st.filed_date(TEXT) == "2026-05-26"


def test_parsed_items_feed_the_shared_tag_logic():
    r = ad.items_row(st.getter(st.parse_items(TEXT)))
    tags = r["tags"].split("; ")
    for t in ("financial planning", "pension consulting", "aum fee", "flat fee", "high net worth", "retirement plans",
              "affiliated broker-dealer", "insurance", "cpa firm", "private funds", "wrap programs", "equities",
              "fixed income", "cash"):
        assert t in tags, t
    assert "hybrid" in tags  # 3 BD reps and the firm advises individuals (5G1)
    assert r["bd_reps"] == 3 and r["wrap"] == 1 and r["insurance"] == 1 and r["broker_dealer"] == 0
    assert r["client_types"] == "individuals; high net worth individuals; pension and profit sharing plans"
    assert r["services_other"] == "TAX PREPARATION"
    assert r["sma_equity_pct"] == 60.0 and r["sma_fixed_income_pct"] == 25.0


def test_no_hybrid_without_bd_reps():
    v = st.parse_items(TEXT.replace("broker-dealer?\n3\n", "broker-dealer?\n0\n"))
    assert v["5B2"] == "0" and "hybrid" not in ad.items_row(st.getter(v))["tags"].split("; ")


OLD_5D = """Item 5 Information About Your Advisory Business - Employees, Clients, and Compensation
(1) What types of clients do you have? Indicate the approximate percentage that each type of client comprises of your total number of clients. If a
None Up to 10% 11-25% 26-50% 51-75% 76-99% 100%
(a) Individuals (other than high net worth individuals) ( ) ( ) ( ) (o) ( ) ( ) ( )
(b) High net worth individuals (o) ( ) ( ) ( ) ( ) ( ) ( )
(i) Corporations or other businesses not listed above ( ) (o) ( ) ( ) ( ) ( ) ( )
(2) Indicate the approximate amount of your regulatory assets under management (reported in Item 5.F. below) attributable to each of the following
None Up to 25% Up to 50% Up to 75% >75%
(a) Individuals (other than high net worth individuals) ( ) ( ) ( ) ( ) (o)
(j) State or municipal government entities (o) ( ) ( ) ( ) ( )
Compensation Arrangements
E. You are compensated for your investment advisory services by (check all that apply):
[x] (1) A percentage of assets under your management
[x] (2) Hourly charges
Item 5 Information About Your Advisory Business - Regulatory Assets Under Management
"""


def test_old_form_client_ranges_map_to_current_letters():
    r = ad.items_row(st.getter(st.parse_items(OLD_5D)))
    assert r["client_types"] == "individuals; corporations or other businesses"
    assert r["compensation"] == "percent of AUM; hourly charges"


def test_old_form_wrap_checkboxes():
    text = ("I. If you participate in a wrap fee program, do you (check all that apply):\n"
            "[ ] (1) sponsor the wrap fee program?\n[{}] (2) act as a portfolio manager for the wrap fee program?\n")
    assert st.parse_items(text.format("x"))["5I1"] == "Y"
    assert st.parse_items(text.format(" "))["5I1"] == "N"


def test_numbered_list_stops_when_numbering_restarts():
    text = ("Item 7 Financial Industry Affiliations\n[ ] (1) broker-dealer\n[ ] (2) other investment adviser\n"
            "[x] (1) something else later on the page\n[x] (3) not part of the list\n")
    v = st.parse_items(text)
    assert v["7A1"] == "N" and v["7A2"] == "N" and "7A3" not in v


def test_unanswered_or_missing_items_give_no_tags():
    v = st.parse_items("FORM ADV\nItem 5 Information About Your Advisory Business - Employees\n")
    r = ad.items_row(st.getter(v))
    assert r["tags"] == "" and r["services"] == ""


def test_state_items_reads_a_folder(tmp_path):
    with gzip.open(tmp_path / "999001.txt.gz", "wt") as fh:
        fh.write(TEXT)
    with gzip.open(tmp_path / "999002.txt.gz", "wt") as fh:
        fh.write("FORM ADV\n3/30/2026 7:52:44 PM\nItem 3 Form of Organization\nItem 7 Financial Industry Affiliations\n")
    (tmp_path / "status.json").write_text("{}")
    rows = st.state_items(tmp_path)
    assert len(rows) == 1 and rows[0]["crd"] == "999001"  # 999002 has no Item 5: no row and rows[0]["year"] == "current"
    assert rows[0]["filed"] == "2026-05-26" and "financial planning" in rows[0]["tags"]
    assert set(ad.ITEM_FIELDS) <= set(rows[0])


def test_merge_current_prefers_newer_filing():
    monthly = [{"crd": "1", "year": "current", "filed": "2026-10-01", "tags": "m"},
               {"crd": "2", "year": "current", "filed": "2026-03-01", "tags": "m"},
               {"crd": "1", "year": "2024", "filed": "2024-03-01", "tags": "old"}]
    state = [{"crd": "1", "year": "current", "filed": "2026-05-01", "tags": "s"},
             {"crd": "2", "year": "current", "filed": "2026-06-01", "tags": "s"},
             {"crd": "3", "year": "current", "filed": "2026-06-01", "tags": "s"}]
    out = {(r["crd"], r["year"]): r["tags"] for r in ad.merge_current_items(monthly, state)}
    assert out == {("1", "current"): "m", ("2", "current"): "s", ("3", "current"): "s", ("1", "2024"): "old"}


# 12x12 checkbox and 17x21 radio images as the IAPD PDFs draw them (# dark, . light).
BOX_ON = ["+#+#+#+#+#+#", "+##########.", "##.........+", "##.......#..", "+#......##.+", "##.#...###..",
          "##.##.###..+", "+#.#####....", "+#..###....+", "##...#.....+", "##.........+", "#.+.+.+.+.+."]
BOX_OFF = ["+++++++#++++", "+##########.", *["##.........+"] * 9, "+.+.+++.+++."]
RADIO_OFF = ["#" * 17] * 8 + ["#######++++######", "#####+#####++####", "#######....######", "####+#......+####",
                              *["###+#........+###"] * 4, "####+#......+####", "####+++....++####",
                              "#######++++######", "#" * 17, "#" * 17]
RADIO_ON = RADIO_OFF[:12] + ["###+#...##...+###", "###+#..####..+###", "###+#..####..+###",
                             "###+#...##...+###"] + RADIO_OFF[16:]


def _img(rows):
    Image = pytest.importorskip("PIL.Image")
    im = Image.new("L", (len(rows[0]), len(rows)))
    im.putdata([{"#": 0, "+": 150, ".": 255}[c] for r in rows for c in r])
    return im


def test_mark_classifies_checkbox_and_radio_images():
    assert st.classify(_img(BOX_ON)) == "[x]"
    assert st.classify(_img(BOX_OFF)) == "[ ]"
    assert st.classify(_img(RADIO_ON)) == "(o)"
    assert st.classify(_img(RADIO_OFF)) == "( )"
    assert st.classify(_img(["." * 30] * 30)) is None


def test_lines_join_words_and_marks_by_row():
    items = [(100.0, 50.0, "Financial"), (100.5, 35.0, "[x]"), (101.0, 100.0, "planning"), (120.0, 35.0, "[ ]"),
             (119.0, 50.0, "Hourly")]
    assert st.lines(items) == ["[x] Financial planning", "[ ] Hourly"]
