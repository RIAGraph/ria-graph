"""Agents writing SQL need the join paths up front, and must not mistake the dataset date for the date of a fact."""
import asyncio
import re

import pytest

from riagraph import data, queries, release, server


@pytest.fixture
def con(built_db):
    c = data.connect(built_db)
    yield c
    c.close()


def _sql_tool_description(built_db, monkeypatch, hosted=None):
    from mcp import Client
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))

    async def go():
        async with Client(server.build_server(hosted=hosted)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    tools = asyncio.run(go())
    sql = tools["sql"]
    return " ".join([sql.description or "", str(sql.input_schema)])


def test_join_map_names_only_real_columns(con):
    # every table.column in the map exists in the release: a wrong join hint costs more than none
    refs = set(re.findall(r"\b([a-z0-9_]+)\.([a-z0-9_]+)\b", queries.JOINS))
    assert len(refs) >= 15
    declared = {t.name: set(t.cols) for t in release.TABLES if t.cols}
    built = {}
    for t, c in con.execute("select table_name, column_name from information_schema.columns").fetchall():
        built.setdefault(t, set()).add(c)
    for table, col in refs:
        cols = declared.get(table) or built.get(table)
        assert cols is not None, f"{table} is not a release table"
        assert col in cols, f"{table}.{col} does not exist"


def test_join_map_covers_the_core_paths():
    j = queries.JOINS
    for path in ("employment.firm_crd = firms.crd", "team_members.team_id = teams.team_id",
                 "f13_filers.cik", "formd_issuer_ria.ria_crd", "f5500_providers.crd", "events.subject_crd"):
        assert path in j, path


def test_sql_tool_and_describe_tables_carry_the_join_map(con, built_db, monkeypatch):
    assert queries.JOINS in queries.describe_tables(con)["notes"]
    assert "employment.firm_crd = firms.crd" in _sql_tool_description(built_db, monkeypatch)


def test_instructions_say_as_of_is_the_dataset_date_not_the_fact_date():
    for text in (server.INSTRUCTIONS, server.HOSTED_INSTRUCTIONS):
        low = text.lower()
        assert "as_of" in text and "dataset" in low and "own date" in low
        assert "last_filed" in text


def test_recent_events_gives_aum_changes_their_filing_date(con):
    e = queries.recent_events(con, types=["aum_change"], since="2000-01-01")["events"][0]
    # seen in the feed on 2026-01-10, but the ADV behind it was filed 2025-03-01
    assert e["date"] == "2026-01-10" and e["filed"] == "2025-03-01"
    move = queries.recent_events(con, types=["advisor_move"], since="2000-01-01")["events"][0]
    assert "filed" not in move


def test_aum_filing_date_is_blank_when_a_later_filing_replaced_it():
    # a filing after the event: the firm's last_filed no longer says which ADV moved the AUM
    assert queries._aum_filed("2026-01-10", "2026-06-01") is None
    assert queries._aum_filed("2026-01-10", "2025-03-01") == "2025-03-01"
    assert queries._aum_filed("2026-01-10", None) is None
