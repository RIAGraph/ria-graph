import csv
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sec_actions as sa

LR_PAGE = """<table><tbody>
<tr class="pr-list-page-row"><td><time datetime="2016-12-28T14:26:02Z" class="datetime">Dec. 28, 2016</time></td>
<td><div class='release-view__respondents'><a href='/enforcement-litigation/litigation-releases/lr-23714'>AJN Investments,
 LLC et al.</a></div>
  <div class="view-table_subfield view-table_subfield_release_number">
    <span class="view-table_subfield_label">Release No.</span>
    <span class="view-table_subfield_value">LR-23714</span></div>
  <div class="view-table_subfield view-table_subfield_see_also"><span class="view-table_subfield_value">
    <a href="/files/litigation/complaints/2016/comp23714.pdf" type="application/pdf"> SEC Complaint</a></span></div>
</td></tr>
<tr class="pr-list-page-row"><td><time datetime="2016-12-27T14:26:02Z" class="datetime">Dec. 27, 2016</time></td>
<td><div class='release-view__respondents'><a href='/enforcement-litigation/litigation-releases/lr-23713'>Smith &amp;
 Jones Capital, LLC</a></div>
  <div class="view-table_subfield view-table_subfield_release_number">
    <span class="view-table_subfield_value">LR-23713</span></div></td></tr>
</tbody></table>
<a class="usa-pagination__link usa-pagination__next-page" href="?year=2016&amp;month=All&amp;page=1" rel="next">Next</a>
"""

AP_PAGE = """<tr class="pr-list-page-row"><td><time datetime="2016-12-29T13:22:51Z">Dec. 29, 2016</time></td>
<td><div class='release-view__respondents'><a href='https://www.sec.gov/files/litigation/admin/2016/ia-4600.pdf'>Acme
 Advisors LLC and John Q. Public</a></div>
  <div class="view-table_subfield view-table_subfield_release_number">
    <span class="view-table_subfield_value">34-79704, IA-4600</span></div>
  <div class="view-table_subfield view-table_subfield_file_number">
    <span class="view-table_subfield_label">File Number:</span>
    <span class="view-table_subfield_value">3-17756</span></div></td></tr>
"""

LR_DETAIL = """<html><body><nav>menu Securities and Exchange Commission</nav>
<div class="clearfix text-formatted usa-prose field field--name-body field--type-text-with-summary field__item">
<p>The SEC charged Smith &amp; Jones Capital, LLC, a Denver, Colorado investment adviser.</p>
<p>It also charged its owner, Jane Roe (CRD No. 1234567), of Denver.</p></div>
<div class="footer">Return to top</div></body></html>"""


def test_parse_listing_lr():
    rows, more = sa.parse_listing(LR_PAGE, "litigation")
    assert more is True
    assert rows[0] == {"date": "2016-12-28", "kind": "litigation", "release_no": "LR-23714",
                       "title": "AJN Investments, LLC et al.", "file_no": "",
                       "url": "https://www.sec.gov/enforcement-litigation/litigation-releases/lr-23714"}
    assert rows[1]["title"] == "Smith & Jones Capital, LLC"


def test_parse_listing_ap():
    rows, more = sa.parse_listing(AP_PAGE, "administrative")
    assert more is False
    r = rows[0]
    assert r["release_no"] == "34-79704, IA-4600" and r["file_no"] == "3-17756"
    assert r["url"] == "https://www.sec.gov/files/litigation/admin/2016/ia-4600.pdf"
    assert sa.is_advisers_act(r["release_no"]) and not sa.is_advisers_act("34-79702, AAER-3840")


def test_body_text():
    t = sa.body_text(LR_DETAIL)
    assert t.startswith("The SEC charged Smith & Jones Capital, LLC")
    assert "menu" not in t and "Return to top" not in t


def test_norm_name():
    assert sa.norm_name("Smith & Jones Capital, L.L.C.") == "SMITH AND JONES CAPITAL LLC"
    assert sa.norm_name("The Acme Advisors, Incorporated") == "ACME ADVISORS INC"
    assert sa.norm_name("ACME ADVISORS INC.") == "ACME ADVISORS INC"
    assert sa.norm_name("Foo Asset Management, L.P.") == "FOO ASSET MANAGEMENT LP"


def test_title_keys():
    k = sa.title_keys("AJN Investments, LLC et al.")
    assert "AJN INVESTMENTS LLC" in k and "AJN INVESTMENTS" in k
    # the SEC writes the same firm several ways: commas and "and" inside a name do not matter
    for t in ("Merrill Lynch, Pierce and Fenner & Smith Incorporated; Harvest Volatility Management LLC",
              "Merrill Lynch, Pierce, Fenner & Smith Inc., and Harvest Volatility Management LLC"):
        k = sa.title_keys(t)
        assert sa.match_key("MERRILL LYNCH, PIERCE, FENNER & SMITH INCORPORATED") in k, t
        assert "HARVEST VOLATILITY MANAGEMENT LLC" in k
    k = sa.title_keys("Tarek D. Bahgat, Lauramarie Colangelo, and WealthCFO, LLC")
    assert "WEALTHCFO LLC" in k and "TAREK D BAHGAT" in k
    k = sa.title_keys("SEC v. Teshuater LLC, Larry Leonard, II, and FutureGen Company (d/b/a FutureGen Capital), "
                      "Defendants")
    assert "FUTUREGEN CO" in k and "TESHUATER LLC" in k and not any("DEFENDANT" in x for x in k)
    # a name is only ever whole pieces of the title, never part of one
    assert "SMITH CAPITAL LLC" not in sa.title_keys("John Smith Capital LLC")
    assert "JONES CAPITAL LLC" not in sa.title_keys("Smith & Jones Capital, LLC")
    # a lone word before "and" is part of the next name, not a respondent of its own
    k = sa.title_keys("Smith and Jones Capital, LLC and Jane Roe")
    assert "SMITH JONES CAPITAL LLC" in k and "JONES CAPITAL LLC" not in k and "JANE ROE" in k


def test_crd_mentions():
    assert sa.crd_mentions("Jane Roe (CRD No. 1234567) and Acme (CRD #105) and CRD Number: 2") == [
        (1234567, 10), (105, 37), (2, 51)]
    assert sa.crd_mentions("no numbers here") == []


def _index():
    firms = {"501": {"names": {"SMITH & JONES CAPITAL, LLC", "SMITH & JONES"}, "state": "CO"},
             "502": {"names": {"ACME ADVISORS LLC"}, "state": "NY"},
             "503": {"names": {"ACME ADVISORS LLC"}, "state": "TX"},  # same name twice: never name-matched
             "504": {"names": {"JOHN Q PUBLIC"}, "state": "CO"}}  # sole proprietor: a person's name, never matched
    people = {"1234567": "JANE ROE", "7654321": "BOB SMITH"}
    return sa.Index(firms, people)


def test_match_crd_in_text_needs_the_name_nearby():
    idx = _index()
    text = sa.body_text(LR_DETAIL)
    m = sa.match_action({"title": "Smith & Jones Capital, LLC"}, text, idx)
    assert {"firm_crd": "501", "crd": "", "method": "name_state", "role": "respondent"} in m
    # Jane Roe's CRD is given, but she is not in the title: named in the release, not a listed respondent
    assert {"firm_crd": "", "crd": "1234567", "method": "crd_in_text", "role": "mentioned"} in m
    m = sa.match_action({"title": "Jane Roe"}, text, idx)
    assert {"firm_crd": "", "crd": "1234567", "method": "crd_in_text", "role": "respondent"} in m
    # a CRD whose registered name is not next to it is ignored
    assert sa.match_action({"title": "X"}, "Bob Jones (CRD No. 7654321)", idx) == []


def test_match_name_needs_unique_name_and_state():
    idx = _index()
    assert sa.match_action({"title": "Smith & Jones Capital, LLC"}, "an adviser in Austin, Texas", idx) == []
    assert sa.match_action({"title": "Acme Advisors LLC"}, "of New York, New York", idx) == []  # ambiguous
    assert sa.match_action({"title": "John Q. Public"}, "of Denver, Colorado", idx) == []


def test_build(tmp_path):
    raw = tmp_path / "raw"
    (raw / "listings").mkdir(parents=True)
    (raw / "listings" / "litigation-2016-0.html").write_text(LR_PAGE)
    (raw / "listings" / "administrative-2016-0.html").write_text(AP_PAGE)
    (raw / "text" / "litigation").mkdir(parents=True)
    with gzip.open(raw / "text" / "litigation" / "LR-23713.txt.gz", "wt") as fh:
        fh.write(sa.body_text(LR_DETAIL))
    out = sa.build(raw, tmp_path / "out", _index(), today="2026-12-17")
    with gzip.open(out / "sec_actions.csv.gz", "rt") as fh:
        acts = {r["release_no"]: r for r in csv.DictReader(fh)}
    assert set(acts) == {"LR-23714", "LR-23713", "34-79704, IA-4600"}
    assert acts["LR-23713"]["has_text"] == "true" and acts["LR-23714"]["has_text"] == "false"
    assert acts["34-79704, IA-4600"]["advisers_act"] == "true"
    with gzip.open(out / "sec_action_matches.csv.gz", "rt") as fh:
        ms = list(csv.DictReader(fh))
    assert {(m["release_no"], m["firm_crd"], m["crd"], m["method"], m["role"]) for m in ms} == {
        ("LR-23713", "501", "", "name_state", "respondent"), ("LR-23713", "", "1234567", "crd_in_text", "mentioned")}
    assert json.loads((out / "summary.json").read_text())["actions"] == 3
