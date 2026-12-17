import gzip
import json
from pathlib import Path

import duckdb
import pytest

from riagraph import release


def q(db, sql):
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def cols(db, table):
    return [r[0] for r in q(db, f"select column_name from information_schema.columns where table_name='{table}' "
                                "order by ordinal_position")]


def test_firms_people_employment(built_db):
    assert q(built_db, "select crd, name, kind, aum_m, website, websites from firms order by crd") == [
        ("100", "ACME WEALTH", "sec", 1500.0, "www.acmewealth.com", "www.acmewealth.com"),
        ("200", "BETA ADVISORS", "state", 80.0, None, None)]
    assert q(built_db, "select crd, name, exams, first_registered from people where crd='1'") == [
        ("1", "JANE DOE", "S65", "2015-01-01")]
    assert q(built_db, "select firm_crd, firm_name, start, \"end\", branch_city from employment where crd='1' "
                       "order by start") == [
        ("200", "BETA ADVISORS", "2015-01-01", "2025-05-30", None),
        ("100", "ACME WEALTH", "2025-06-01", None, "DENVER")]


def test_allowlist_drops_unlisted_and_private_columns(built_db):
    assert "secret" not in cols(built_db, "adv_owners")
    assert "internal_flag" not in cols(built_db, "formd_recipients")
    assert {"street", "zip"}.isdisjoint(cols(built_db, "formd_people"))
    assert "city" in cols(built_db, "formd_people")


def test_ids_stay_text(built_db):
    # crd / zip / sec_number must not become integers (leading zeros, join keys)
    assert q(built_db, "select data_type from information_schema.columns where table_name='adv_custodians' "
                       "and column_name in ('crd','sec_number')") == [("VARCHAR",), ("VARCHAR",)]
    assert q(built_db, "select crd from adv_owners limit 1") == [("100",)]


def test_missing_sources_are_skipped_and_manifest(built_db):
    tables = {r[0] for r in q(built_db, "select table_name from information_schema.tables")}
    assert {"firms", "people", "employment", "events", "teams", "team_members", "branch_teams",
            "branch_team_members", "adv_owners", "aum_nowcast", "aum_industry", "_tables"} <= tables
    assert "f13_quarters" not in tables  # no 13F outputs in the fixture
    meta = dict(q(built_db, "select name, rows from _tables"))
    assert meta["firms"] == 2 and meta["events"] == 2
    man = json.loads((built_db.parent / "manifest.json").read_text())
    assert man["as_of"] == "2026-01-15" and man["tables"]["people"]["rows"] == 3
    assert "f13_quarters" in man["skipped"]


def test_every_spec_column_is_documented():
    for t in release.TABLES:
        assert t.desc, t.name
        assert t.name.islower() and " " not in t.name


def test_compressed_artifact(built_db):
    gz = built_db.parent / "riagraph.duckdb.gz"
    assert gz.exists() and gzip.decompress(gz.read_bytes()) == built_db.read_bytes()


def test_firm_state_fallback(data_root, tmp_path):
    """Main office withheld (private residence) or foreign: fill state from other filings, most accurate first
    (matched against firms with a known office: regulator 99.3%, ADV filing 99.2%, reps' branches 97.3%, mailing
    address 87.8%), and say where it came from."""
    from conftest import _csv, _json_gz
    snap = data_root / "events" / "snapshot"
    firms = json.loads(gzip.decompress((snap / "firms.json.gz").read_bytes()))
    base = {"kind": "state", "reg_dt": None, "filed": None, "aum_m": None, "staff": None, "advisors": None,
            "city": "", "state": ""}
    firms.update({
        "300": {**base, "name": "MAIL RIA", "country": "United States", "mail_state": "ID", "reg_states": []},
        "400": {**base, "name": "BRANCH RIA", "mail_state": "ID", "reg_states": []},
        "500": {**base, "name": "REGULATOR RIA", "mail_state": "ID", "reg_states": ["OR"]},
        "501": {**base, "name": "TWO REGULATORS", "mail_state": "", "reg_states": ["OR", "WA"]},
        "502": {**base, "kind": "sec", "name": "SEC NOTICE ONLY", "mail_state": "", "reg_states": ["OR"]},
        "600": {**base, "kind": "sec", "name": "ADV RIA", "mail_state": "ID", "reg_states": []},
        "700": {**base, "kind": "era", "name": "LONDON FUND", "country": "United Kingdom", "mail_state": "",
                "reg_states": []},
    })
    _json_gz(snap / "firms.json.gz", firms)
    people = json.loads(gzip.decompress((snap / "people.json.gz").read_bytes()))
    people.update({c: {"name": f"REP {c}", "cur": {"400": ["2020-01-01", "BRANCH RIA"]}} for c in ("41", "42", "43")})
    _json_gz(snap / "people.json.gz", people)
    reps_p = next(data_root.glob("iapd/*/reps.jsonl.gz"))
    reps = gzip.decompress(reps_p.read_bytes()).decode().splitlines()
    reps += [json.dumps({"crd": c, "spells": [["400", "2020-01-01", None]], "branch": {"400": ["X", st]},
                         "exams": [], "first": "2020-01-01"}) for c, st in (("41", "NV"), ("42", "NV"), ("43", "UT"))]
    reps_p.write_bytes(gzip.compress("\n".join(reps).encode()))
    _csv(data_root / "aum" / "2026-01-15" / "reports.csv.gz",
         ["crd", "name", "state", "as_of", "filed", "aum_m", "accounts", "clients", "indiv_share", "fund_share",
          "disc_share"],
         [["600", "ADV RIA", "FL", "2023-12-31", "2024-03-01", "10", "", "", "", "", ""],
          ["600", "ADV RIA", "GA", "2024-12-31", "2025-03-01", "12", "", "", "", "", ""]])
    out = tmp_path / "rel2"
    release.build(data_root, out)
    db = out / "riagraph.duckdb"
    got = {r[0]: r[1:] for r in q(db, "select crd, state, state_source, country from firms")}
    assert got["100"] == ("CO", "main_office", "United States")
    assert got["300"] == ("ID", "mailing_address", "United States")
    assert got["400"] == ("NV", "advisor_branches", "United States")  # reps' branches beat the mailing address
    assert got["500"] == ("OR", "state_regulator", "United States")  # most accurate source wins
    assert got["501"] == (None, None, None)  # two regulators: no guess
    assert got["502"] == (None, None, None)  # SEC firms' state lists are notice filings, not offices
    assert got["600"] == ("GA", "adv_filing", "United States")  # latest filing
    assert got["700"] == (None, None, "United Kingdom")
    assert {"mail_state", "reg_states"}.isdisjoint(cols(db, "firms"))
    assert "_firm_addr" not in {r[0] for r in q(db, "select table_name from information_schema.tables")}


def test_missing_websites_is_flagged(tmp_path):
    """A build without the Form ADV text (data/raw/adv_current) must say so, not quietly ship empty websites."""
    import shutil

    from conftest import make_data_root
    root = make_data_root(tmp_path / "d")
    shutil.rmtree(root / "raw" / "adv_current")
    logs = []
    man = release.build(root, tmp_path / "out", log=logs.append)
    assert "firms.website" in man["skipped"]
    assert any("website" in m and "adv_current" in m for m in logs)


def _man(built, **rows):
    return {"as_of": built[:10], "built": built, "skipped": [],
            "tables": {n: {"rows": r, "source": "x"} for n, r in rows.items()}}


def test_check_passes_a_normal_month():
    old = _man("2026-12-11T00:00:00+00:00", firms=1000, events=500)
    new = _man("2027-01-03T00:00:00+00:00", firms=990, events=600)
    assert release.check(new, old) == []


def test_check_flags_broken_builds():
    old = _man("2026-12-11T00:00:00+00:00", firms=1000, events=500, teams=100)
    new = _man("2026-12-01T00:00:00+00:00", firms=700, events=499)
    new["skipped"] = ["firms.website"]
    problems = release.check(new, old)
    assert any("not newer" in p for p in problems)
    assert any("teams" in p and "missing" in p for p in problems)
    assert any("firms" in p and "30%" in p for p in problems)
    assert any("events" in p and "shrank" in p for p in problems)
    assert any("firms.website" in p for p in problems)


def test_check_first_release_has_nothing_to_compare():
    assert release.check(_man("2027-01-03T00:00:00+00:00", firms=1), None) == []


def test_check_cli(tmp_path, capsys):
    from riagraph import cli
    old, new = tmp_path / "old.json", tmp_path / "rel"
    new.mkdir()
    old.write_text(json.dumps(_man("2026-12-11T00:00:00+00:00", firms=1000)))
    (new / "manifest.json").write_text(json.dumps(_man("2027-01-03T00:00:00+00:00", firms=10)))
    with pytest.raises(SystemExit):
        cli.main(["release", "check", str(new), "--against", str(old)])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and any("firms" in p for p in out["problems"])
    (new / "manifest.json").write_text(json.dumps(_man("2027-01-03T00:00:00+00:00", firms=1000)))
    cli.main(["release", "check", str(new), "--against", str(old)])
    assert json.loads(capsys.readouterr().out) == {"ok": True, "problems": [], "against": str(old)}


def test_brochure_emails_withheld_by_default(built_db):
    assert "brochure_emails" not in {r[0] for r in q(built_db, "select table_name from information_schema.tables")}
    man = json.loads((built_db.parent / "manifest.json").read_text())
    assert man["withheld"] == ["brochure_emails"] and "brochure_emails" not in man["skipped"]


def test_brochure_emails_policy(data_root, tmp_path):
    opt = tmp_path / "optout.txt"
    opt.write_text("# opt-outs\n" + release.optout_hash("Gone@BetaAdv.com ") + "\n" +
                   release.optout_hash("@optdomain.com") + "\n")
    man = release.build(data_root, tmp_path / "rel", ship_emails=True, optout=opt)
    db = tmp_path / "rel" / "riagraph.duckdb"
    got = q(db, "select crd, email, kind, rep_crd, domain_match from brochure_emails order by crd, email")
    assert got == [("100", "info@acmewealth.com", "role", None, True),
                   ("100", "jane.doe@acmewealth.com", "person", "1", True),
                   ("200", "amy@betaadv.com", "other", None, False)]
    assert cols(db, "brochure_emails") == ["crd", "firm_name", "email", "kind", "rep_crd", "rep_name",
                                           "domain_match", "brochure_id", "brochure_date", "source_url"]
    assert man["withheld"] == [] and man["tables"]["brochure_emails"]["rows"] == 3
    assert man["optout_entries"] == 2


def test_optout_cli(tmp_path, capsys):
    from riagraph import cli
    opt = tmp_path / "optout.txt"
    cli.main(["release", "optout", "Jane.Doe@AcmeWealth.com", "--optout-file", str(opt)])
    cli.main(["release", "optout", "jane.doe@acmewealth.com", "--optout-file", str(opt)])  # no duplicate
    cli.main(["release", "optout", "@acmewealth.com", "--optout-file", str(opt)])
    lines = [x for x in opt.read_text().splitlines() if x and not x.startswith("#")]
    assert lines == [release.optout_hash("jane.doe@acmewealth.com"), release.optout_hash("@acmewealth.com")]
    assert "jane" not in opt.read_text().lower()


def test_optout_list_lives_in_package():
    from riagraph import emails
    assert release.OPTOUT == emails.OPTOUT
    assert release.OPTOUT.parent.name == "data" and release.OPTOUT.parent.parent.name == "riagraph"
    assert release.OPTOUT.exists()


def test_is_opted_out_matches_address_and_domain():
    from riagraph import emails
    hashes = {emails.optout_hash("gone@betaadv.com"), emails.optout_hash("@optdomain.com")}
    assert emails.is_opted_out("Gone@BetaAdv.com ", hashes)
    assert emails.is_opted_out("anyone@OptDomain.com", hashes)
    assert not emails.is_opted_out("amy@betaadv.com", hashes)
    assert not emails.is_opted_out("", hashes) and not emails.is_opted_out(None, hashes)


def test_wheel_ships_optout_list(tmp_path):
    import shutil
    import subprocess
    import zipfile
    root = Path(__file__).resolve().parents[1]
    if not shutil.which("uv"):
        pytest.skip("uv not installed")
    r = subprocess.run(["uv", "build", "--wheel", "-q", "-o", str(tmp_path), str(root)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    names = zipfile.ZipFile(next(tmp_path.glob("*.whl"))).namelist()
    assert "riagraph/data/email_optout.txt" in names


def test_family_offices_tables(data_root, tmp_path):
    from conftest import _csv
    d = data_root / "family_offices" / "2026-01-15"
    _csv(d / "family_offices.csv",
         ["fo_id", "name", "kind", "confidence", "evidence", "crd", "cik", "city", "state", "aum_m", "f13_value_m",
          "f13_period", "formd_vehicles"],
         [["cik:0100", "BASS SID R", "sfo", "high", "13f_person", "", "0100", "FORT WORTH", "TX", "", "900.0",
           "2025-12-31", "1"]])
    _csv(d / "family_office_people.csv", ["fo_id", "name", "role", "source", "phone"],
         [["cik:0100", "Jane Roe", "CFO", "13f_signer", "8175550100"]])
    out = tmp_path / "rel_fo"
    release.build(data_root, out)
    db = out / "riagraph.duckdb"
    assert q(db, "select fo_id, cik, kind from family_offices") == [("cik:0100", "0100", "sfo")]
    assert q(db, "select name, phone from family_office_people") == [("Jane Roe", "8175550100")]


def test_bank_tables(data_root, tmp_path):
    from conftest import _csv
    d = data_root / "banks" / "2026-01-15"
    _csv(d / "banks_trust.csv",
         ["rssd", "name", "charter", "regulator", "entity_type", "parent_rssd", "parent", "city", "state", "website",
          "fdic_cert", "fiduciary_powers", "rct_period", "fiduciary_assets_m", "managed_m", "non_managed_m",
          "managed_accounts", "non_managed_accounts", "custody_m", "fiduciary_income_m", "crd", "crd_match"],
         [["0451965", "ACME TRUST CO", "state trust", "state", "NTC", "", "", "AUSTIN", "TX", "acmetrust.com", "",
           "", "", "", "", "", "", "", "", "", "900", "name_state"]])
    _csv(d / "bank_trust_quarters.csv.gz",
         ["rssd", "period", "fiduciary_assets_m", "managed_m", "non_managed_m", "managed_accounts",
          "non_managed_accounts", "custody_m", "personal_trust_m", "retirement_m", "ira_m", "foundation_endowment_m",
          "fiduciary_income_m"],
         [["0451965", "2025-12-31", "75.0", "50.0", "25.0", "10", "3", "", "", "", "", "", "0.4"]])
    out = tmp_path / "rel_banks"
    release.build(data_root, out)
    db = out / "riagraph.duckdb"
    assert q(db, "select rssd, charter, crd from banks_trust") == [("0451965", "state trust", "900")]
    assert q(db, "select rssd, fiduciary_assets_m from bank_trust_quarters") == [("0451965", 75.0)]


def test_nonprofit_tables(data_root, tmp_path):
    from conftest import _csv
    d = data_root / "nonprofits" / "2026-01-15"
    _csv(d / "nonprofits.csv",
         ["ein", "name", "kind", "ntee", "foundation_code", "city", "state", "phone", "website", "principal_officer",
          "return_type", "tax_period", "total_assets_m", "book_assets_m", "investments_public_m",
          "investments_other_m", "endowment_eoy_m", "endowment_boy_m", "grants_paid_m", "officers",
          "investment_managers", "investment_fees_m", "object_id"],
         [["012345678", "ACME FOUNDATION", "private_foundation", "T20", "04", "DENVER", "CO", "3035550100", "",
           "", "990PF", "2025-12", "107.81", "74.53", "69.32", "37.38", "", "", "9.02", "2", "ACME CAPITAL LLC",
           "0.07", "202500000000000001"]])
    _csv(d / "nonprofit_officers.csv",
         ["ein", "name", "title", "hours", "compensation", "is_trustee", "is_officer", "is_key_employee",
          "is_former", "is_entity", "tax_period"],
         [["012345678", "JANE SMITH", "PRESIDENT", "10.0", "45000", "", "", "", "", "", "2025-12"]])
    _csv(d / "nonprofit_contractors.csv",
         ["ein", "name", "services", "compensation", "city", "state", "is_investment", "crd", "crd_match",
          "tax_period"],
         [["012345678", "ACME CAPITAL LLC", "Investment Advice", "69666", "LAGUNA NIGUEL", "CA", "1", "100",
           "name_state", "2025-12"]])
    _csv(d / "nonprofit_formd.csv",
         ["ein", "cik", "issuer", "link", "roles", "offerings", "first_filed", "last_filed", "is_fund", "fund_type",
          "amount_sold_m"],
         [["012345678", "0001234", "ACME HOUSING FUND LP", "related_entity", "Promoter", "2", "2024-01-02",
           "2025-01-02", "1", "Other Investment Fund", "3.5"]])
    out = tmp_path / "rel_np"
    release.build(data_root, out)
    db = out / "riagraph.duckdb"
    assert q(db, "select ein, kind, total_assets_m from nonprofits") == [("012345678", "private_foundation", 107.81)]
    assert q(db, "select name, compensation from nonprofit_officers") == [("JANE SMITH", 45000)]
    assert q(db, "select name, crd from nonprofit_contractors") == [("ACME CAPITAL LLC", "100")]
    assert q(db, "select ein, cik, link from nonprofit_formd") == [("012345678", "0001234", "related_entity")]


def test_f5500_sf_rows_and_ins_brokers(data_root, tmp_path):
    from conftest import _csv
    d = data_root / "form5500" / "2026-01-15"
    cols = ["year", "ack_id", "form", "sponsor_ein", "plan_num", "plan_name", "sponsor_name", "city", "state", "zip",
            "phone", "business_code", "participants", "assets", "is_401k", "pension_codes", "sch_c", "advisors",
            "advisor_crds", "advisor_comp", "managed_account", "recordkeepers", "broker_comp", "admin_fees"]
    _csv(d / "plans.csv.gz", cols,
         [["2024", "a1", "5500", "1", "001", "BIG PLAN", "BIG CO", "X", "TX", "75201", "", "", "500", "9000000", "1",
           "2J", "1", "ACME", "100", "5000", "", "EMPOWER", "23517.0", ""],
          ["2024", "sf1", "5500-SF", "2", "001", "SMALL PLAN", "SMALL CO", "Y", "TX", "76426", "", "", "15", "352707",
           "1", "2J", "", "", "", "0", "", "", "1200.0", "1195.0"]])
    _csv(d / "ins_brokers.csv.gz",
         ["year", "ack_id", "sponsor_ein", "plan_num", "sponsor_name", "sponsor_state", "benefit", "carrier",
          "carrier_naic", "covered", "broker", "broker_type", "broker_city", "broker_state", "broker_zip",
          "commissions", "fees", "crd"],
         [["2024", "a1", "1", "001", "BIG CO", "TX", "welfare", "BCBS", "54631", "873", "SEUBERT",
           "insurance agent or broker", "PITTSBURGH", "PA", "15212", "22267.0", "0.0", ""]])
    out = tmp_path / "rel_5500"
    release.build(data_root, out)
    db = out / "riagraph.duckdb"
    assert q(db, "select form, broker_comp, admin_fees from f5500_plans order by form") == [
        ("5500", 23517.0, None), ("5500-SF", 1200.0, 1195.0)]
    assert q(db, "select broker, carrier_naic, commissions from f5500_ins_brokers") == [("SEUBERT", "54631", 22267.0)]


def _scrub_db(path):
    con = duckdb.connect(str(path))
    con.execute("create table brochure_emails(crd varchar, email varchar)")
    con.executemany("insert into brochure_emails values (?, ?)",
                    [["1", "Gone@BetaAdv.com"], ["2", "stay@betaadv.com"], ["3", "x@optdomain.com"], ["4", None]])
    con.execute("create table producer_contacts(npn varchar, email varchar)")
    con.executemany("insert into producer_contacts values (?, ?)", [["9", " gone@betaadv.com "], ["8", "a@b.com"]])
    con.execute("create table firms(crd varchar, name varchar)")
    con.execute("insert into firms values ('1', 'Beta')")
    con.execute("create table _tables(name varchar, rows bigint, description varchar, source varchar)")
    con.executemany("insert into _tables values (?, ?, '', '')",
                    [["brochure_emails", 4], ["producer_contacts", 2], ["firms", 1]])
    con.close()


def test_scrub_deletes_opted_out_rows_from_every_email_table(tmp_path):
    db = tmp_path / "r.duckdb"
    _scrub_db(db)
    hashes = {release.optout_hash("gone@betaadv.com"), release.optout_hash("@optdomain.com")}
    out = release.scrub(db, hashes)
    assert out == {"brochure_emails": 2, "producer_contacts": 1}
    assert q(db, "select crd from brochure_emails order by crd") == [("2",), ("4",)]
    assert q(db, "select npn from producer_contacts") == [("8",)]
    assert q(db, "select count(*) from firms") == [(1,)]
    assert dict(q(db, "select name, rows from _tables")) == {"brochure_emails": 2, "producer_contacts": 1, "firms": 1}
    assert release.scrub(db, hashes) == {"brochure_emails": 0, "producer_contacts": 0}
    assert release.scrub(db, set()) == {}


def test_scrub_cli(tmp_path, capsys):
    from riagraph import cli
    db = tmp_path / "r.duckdb"
    _scrub_db(db)
    opt = tmp_path / "requests.txt"
    opt.write_text(release.optout_hash("gone@betaadv.com") + "\n\n# comment\n")
    cli.main(["release", "scrub", str(db), "--optout-file", str(opt)])
    out = json.loads(capsys.readouterr().out)
    assert out == {"deleted": {"brochure_emails": 1, "producer_contacts": 1}, "hashes": 1, "db": str(db)}
    with pytest.raises(SystemExit):
        cli.main(["release", "scrub", str(db)])  # needs an explicit list: never guesses which one


def test_manifest_has_checksum_of_the_upload(built_db):
    import hashlib
    man = json.loads((built_db.parent / "manifest.json").read_text())
    gz = (built_db.parent / "riagraph.duckdb.gz").read_bytes()
    assert man["sha256_gz"] == hashlib.sha256(gz).hexdigest()
