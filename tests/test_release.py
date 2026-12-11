import gzip
import json

import duckdb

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
    assert {"firms", "people", "employment", "events", "teams", "team_members", "adv_owners", "aum_nowcast",
            "aum_industry", "_tables"} <= tables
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
