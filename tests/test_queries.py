import asyncio
import gzip
import json

import pytest

from riagraph import data, queries


@pytest.fixture
def con(built_db):
    c = data.connect(built_db)
    yield c
    c.close()


def test_search_firms(con):
    r = queries.search_firms(con, name="acme")
    assert [f["crd"] for f in r["firms"]] == ["100"]
    r = queries.search_firms(con, state="tx")
    assert [f["name"] for f in r["firms"]] == ["BETA ADVISORS"]
    r = queries.search_firms(con, min_aum_m=100)
    assert [f["crd"] for f in r["firms"]] == ["100"]
    assert queries.search_firms(con, kind="era")["firms"] == []


def test_firm_profile(con):
    p = queries.firm_profile(con, "100")
    assert p["firm"]["name"] == "ACME WEALTH" and p["firm"]["website"] == "www.acmewealth.com"
    assert p["as_of"] == "2026-01-15"
    assert [o["name"] for o in p["owners"]] == ["DOE, JANE"]  # current filing only, not the 2024 row too
    assert p["custodians"][0]["custodian"] == "SCHWAB"
    assert p["aum_nowcast"]["nowcast_m"] == 1700
    assert p["current_people"] == 2
    assert [t["team_id"] for t in p["teams_joined"]] == ["T1"]
    lt = p["likely_teams"]
    assert lt["estimate"] and lt["teams"][0]["team_id"] == "100-1" and lt["total"] == 1
    assert lt["teams"][0]["members"] == "JANE DOE; JOHN ROE"
    assert {e["type"] for e in p["recent_events"]} == {"advisor_move", "aum_change"}
    assert p["services"]["year"] == "current" and p["services"]["bd_affiliate"] == 1
    assert p["services"]["bd_reps"] == 4
    assert "pension consulting" in p["services"]["tags"] and p["services"]["sma_equity_pct"] == 70
    assert queries.firm_profile(con, "nope") == {"error": "no firm with CRD nope"}


def test_firm_profile_ids_and_deals(con):
    p = queries.firm_profile(con, "100")
    assert p["lei"] == {"lei": "5493002789CX3L0CJP65", "method": "adv_1p", "gleif_status": "ISSUED"}
    assert p["affiliated_broker_dealers"] == [{"bd_sec_number": "8-70001", "bd_crd": "77",
                                               "bd_name": "ACME SECURITIES, INC.", "bd_active": True}]
    assert "broker_dealer" not in p  # ACME is not itself a broker-dealer
    # deals as buyer, newest first; low-confidence rows (e.g. ACME's own holding company) left out
    assert [(d["role"], d["target_crd"], d["kind"]) for d in p["deals"]] == [
        ("acquirer", "200", "new_control_owner"), ("acquirer", "300", "absorbed")]
    b = queries.firm_profile(con, "200")
    assert b["broker_dealer"]["sec_number"] == "8-70002" and b["broker_dealer"]["cik"] == "0123"
    assert [(d["role"], d["acquirer_name"]) for d in b["deals"]] == [("target", "ACME WEALTH")]


def test_search_firms_by_tag(con):
    # the latest row per firm counts: 100's current filing has pension consulting, 200's 2024 filing has
    # retirement plans; 100's older 2024 row must not match on its own
    assert [f["crd"] for f in queries.search_firms(con, tag="pension consulting")["firms"]] == ["100"]
    assert {f["crd"] for f in queries.search_firms(con, tag="AUM FEE")["firms"]} == {"100", "200"}
    assert queries.search_firms(con, tag="hybrid", name="acme")["total"] == 1
    assert queries.search_firms(con, tag="affiliated broker-dealer")["total"] == 1
    assert queries.search_firms(con, tag="retirement plans")["firms"][0]["tags"].startswith("institutional")
    assert queries.search_firms(con, tag="nothing like this")["total"] == 0



def test_search_firms_by_brochure_theme(con):
    # brochure themes match whole theme names; ADV tags still match by substring; both columns come back
    r = queries.search_firms(con, tag="Direct Indexing")
    assert [f["crd"] for f in r["firms"]] == ["100"]
    assert r["firms"][0]["themes"] == "direct indexing;estate planning"
    assert "tags" in r["firms"][0]
    assert queries.search_firms(con, tag="direct")["total"] == 0  # no partial theme matches
    assert queries.search_firms(con, tag="pension consulting")["total"] == 1  # ADV tag search unchanged


def test_firm_profile_brochure_themes(con):
    p = queries.firm_profile(con, "100")
    bt = p["brochure_themes"]
    assert bt["themes"] == ["direct indexing", "estate planning"] and bt["date"] == "2026-03-01"
    assert bt["evidence"]["direct indexing"] == "We offer direct indexing to taxable clients."
    assert queries.firm_profile(con, "200")["brochure_themes"]["themes"] == []

def test_people(con):
    r = queries.search_people(con, name="doe")
    assert [(p["crd"], p["current_firms"]) for p in r["people"]] == [("1", "ACME WEALTH")]
    assert {p["crd"] for p in queries.search_people(con, firm_crd="100")["people"]} == {"1", "2"}
    p = queries.person_profile(con, "1")
    assert p["person"]["name"] == "JANE DOE"
    assert [e["firm_crd"] for e in p["employment"]] == ["100", "200"]  # newest first
    assert p["roles"][0]["role"] == "owner"
    assert p["teams"][0]["team_id"] == "T1"
    assert p["likely_team"]["team_id"] == "100-1" and p["likely_team"]["estimate"]
    assert [m["crd"] for m in p["likely_team"]["members"]] == ["2"]  # the others, not the person
    assert "likely_team" not in queries.person_profile(con, "3")
    assert p["private_placements_sold"][0]["issuer"] == "FUND LP"


def test_recent_events(con):
    r = queries.recent_events(con, since="2026-01-01")
    assert [e["type"] for e in r["events"]] == ["aum_change"]
    r = queries.recent_events(con, types=["advisor_move"], since="2000-01-01")
    assert r["events"][0]["subject_name"] == "JANE DOE"
    # default window: 30 days before the data date
    assert [e["date"] for e in queries.recent_events(con)["events"]] == ["2026-01-10"]


def test_sql_is_read_only_and_capped(con):
    r = queries.sql(con, "select crd from firms order by crd", limit=1)
    assert r["rows"] == [{"crd": "100"}] and r["truncated"] is True
    for bad in ["drop table firms", "create table x(a int)", "copy firms to 'x.csv'",
                "select * from read_csv('/etc/hosts')", "set enable_external_access=true"]:
        assert "error" in queries.sql(con, bad), bad


def test_describe_tables_is_compact(con):
    d = queries.describe_tables(con)
    t = {x["name"]: x for x in d["tables"]}
    assert t["firms"]["rows"] == 2
    assert t["firms"]["columns"].startswith("crd text, name text, kind text")
    assert "aum_m num" in t["firms"]["columns"]
    assert "_tables" not in t
    assert "$ millions" in d["notes"]
    one = queries.describe_tables(con, table="firms")
    assert [x["name"] for x in one["tables"]] == ["firms"]


def test_team_moves(con):
    r = queries.team_moves(con, state="co", since="2025-01-01")
    assert r["total"] == 1
    t = r["teams"][0]
    assert (t["to_name"], t["to_aum_m"], t["from_name"], t["size"]) == ("ACME WEALTH", 1500.0, "BETA ADVISORS", 2)
    assert t["members"] == "JANE DOE; JOHN ROE"
    assert queries.team_moves(con, state="CO", min_aum_m=2000, since="2025-01-01")["teams"] == []
    assert queries.team_moves(con, state="CO", since="2025-07-01")["teams"] == []  # last move 2025-06-20
    assert queries.team_moves(con, firm_crd="200", direction="left", since="2025-01-01")["total"] == 1
    assert queries.team_moves(con, firm_crd="200", direction="joined", since="2025-01-01")["total"] == 0
    assert queries.team_moves(con)["since"] == "2025-01-15"  # default: a year before the data date


def test_download_installs_release(tmp_path, built_db, monkeypatch):
    src = tmp_path / "srv"
    src.mkdir()
    (src / "riagraph.duckdb.gz").write_bytes(gzip.compress(built_db.read_bytes()))
    (src / "manifest.json").write_text(json.dumps({"as_of": "2026-01-15"}))
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("RIAGRAPH_DB", raising=False)
    info = data.update(base_url=src.as_uri())
    assert info["as_of"] == "2026-01-15"
    assert data.db_path().read_bytes() == built_db.read_bytes()
    assert data.status()["as_of"] == "2026-01-15"


def test_people_designations_and_disclosures(con):
    assert [p["name"] for p in queries.search_people(con, designation="cfp")["people"]] == ["JANE DOE"]
    assert [p["name"] for p in queries.search_people(con, designation="Chartered Financial Analyst")["people"]] == [
        "AMY POE"]
    assert queries.search_people(con, designation="cfp", state="tx")["total"] == 0
    p = queries.person_profile(con, "1")
    assert p["designations"] == ["Certified Financial Planner"]
    assert p["disclosures"] == [] and p["outside_business"] == ["Licensed insurance agent"]
    p = queries.person_profile(con, "2")
    assert p["disclosures"] == ["customer complaint", "termination"]
    assert p["disclosure_details"] == "https://adviserinfo.sec.gov/individual/summary/2"


def test_mcp_server_lists_and_calls_tools(built_db, monkeypatch):
    from mcp import Client

    from riagraph import server
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    srv = server.build_server()

    async def go():
        async with Client(srv) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            res = await c.call_tool("search_firms", {"name": "beta"})
            tagged = await c.call_tool("search_firms", {"tag": "pension consulting"})
            cfp = await c.call_tool("search_people", {"designation": "CFP"})
            return names, res, tagged, cfp

    names, res, tagged, cfp = asyncio.run(go())
    assert [p["crd"] for p in json.loads(cfp.content[0].text)["people"]] == ["1"]
    assert [f["crd"] for f in json.loads(tagged.content[0].text)["firms"]] == ["100"]
    assert {"data_status", "update_data", "describe_tables", "sql", "search_firms", "firm_profile",
            "search_people", "person_profile", "recent_events", "team_moves"} <= names
    assert not res.is_error
    assert res.structured_content["firms"][0]["crd"] == "200"


def test_mcp_server_reports_package_version():
    from mcp import Client

    from riagraph import __version__, server

    async def go():
        async with Client(server.build_server()) as c:
            return c.server_info

    info = asyncio.run(go())
    assert info.name == "riagraph" and info.version == __version__ != ""
    assert info.icons and info.icons[0].src.startswith("https://") and info.icons[0].mime_type == "image/png"


def test_mcp_chart_tool(built_db, tmp_path, monkeypatch):
    from mcp import Client

    from riagraph import server
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path))
    monkeypatch.setenv("RIAGRAPH_NO_OPEN", "1")

    async def go():
        async with Client(server.build_server()) as c:
            assert "chart" in {t.name for t in (await c.list_tools()).tools}
            return await c.call_tool("chart", {"query": "select name, aum_m from firms order by 2 desc"})

    res = asyncio.run(go())
    assert not res.is_error
    out = res.structured_content
    assert out["kind"] == "hbar" and "ACME WEALTH" in out["text_chart"] and out["opened_in_browser"] is False


def test_cli_chart(built_db, tmp_path, monkeypatch, capsys):
    from riagraph import cli
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path))
    cli.main(["chart", "select state, count(*) n from firms group by 1 order by 1", "--no-open", "--title", "Firms"])
    out = capsys.readouterr().out
    assert out.startswith("Firms  (data as of 2026-01-15)")
    assert "CO" in out and "TX" in out and "→ " + str(tmp_path / "charts") in out


def test_export_csv_writes_every_row(built_db, tmp_path):
    import csv
    con = data.connect(built_db)
    out = queries.export_csv(con, "select range i, 'a,b' s from range(2500)", path=tmp_path / "x.csv")
    assert out["rows"] == 2500 and out["columns"] == ["i", "s"]  # no 2000-row cap: it's a file, not a chat reply
    rows = list(csv.reader(open(out["path"])))
    assert rows[0] == ["i", "s"] and rows[1] == ["0", "a,b"] and len(rows) == 2501
    assert out["as_of"] == "2026-01-15"
    assert "error" in queries.export_csv(con, "select nope from firms", path=tmp_path / "bad.csv")
    assert not (tmp_path / "bad.csv").exists()


def test_export_csv_default_path(built_db, tmp_path, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path))
    out = queries.export_csv(data.connect(built_db), "select crd, name from firms", name="Colorado firms!")
    assert out["path"].startswith(str(tmp_path / "exports")) and out["path"].endswith("-colorado-firms.csv")


def test_cli_query_csv(built_db, tmp_path, monkeypatch, capsys):
    from riagraph import cli
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    cli.main(["query", "select crd, name from firms order by crd", "--csv"])
    assert capsys.readouterr().out.splitlines() == ["crd,name", "100,ACME WEALTH", "200,BETA ADVISORS"]
    cli.main(["query", "select crd from firms", "--csv", "-o", str(tmp_path / "f.csv")])
    assert (tmp_path / "f.csv").read_text().splitlines()[0] == "crd"
    assert "2 rows" in capsys.readouterr().err


def test_mcp_export_csv_tool(built_db, tmp_path, monkeypatch):
    from mcp import Client

    from riagraph import server
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path))

    async def go():
        async with Client(server.build_server()) as c:
            return await c.call_tool("export_csv", {"query": "select crd, name from firms", "name": "firms"})

    res = asyncio.run(go())
    assert not res.is_error and res.structured_content["rows"] == 2
    assert open(res.structured_content["path"]).readline().strip() == "crd,name"


def test_export_csv_neutralizes_spreadsheet_formulas(built_db, tmp_path):
    """Filer text that starts like a formula must not run when the CSV is opened in Excel or Sheets."""
    import csv
    con = data.connect(built_db)
    sql = ("select * from (values ('=HYPERLINK(\"http://x\")'), ('+1 555'), ('-cmd'), ('@SUM(A1)'), "
           "(chr(9) || '=x'), (chr(13) || '=x'), ('plain'), ('a=b')) t(s)")
    out = queries.export_csv(con, sql, path=tmp_path / "f.csv")
    vals = [r[0] for r in list(csv.reader(open(out["path"], newline="")))[1:]]
    assert vals == ["'=HYPERLINK(\"http://x\")", "'+1 555", "'-cmd", "'@SUM(A1)", "'\t=x", "'\r=x", "plain", "a=b"]
    nums = list(csv.reader(open(queries.export_csv(con, "select -5 n, -1.5 d", path=tmp_path / "n.csv")["path"])))
    assert nums[1] == ["-5", "-1.5"]  # real numbers stay numbers


@pytest.mark.parametrize("hosted_mode", [False, True])
def test_every_tool_has_annotations_and_argument_descriptions(hosted_mode, tmp_path):
    from mcp import Client

    from riagraph import hosted, server
    limits = hosted.Limits(export_dir=str(tmp_path)) if hosted_mode else None

    async def go():
        async with Client(server.build_server(hosted=limits)) as c:
            return (await c.list_tools()).tools

    tools = asyncio.run(go())
    assert len(tools) >= 12
    for t in tools:
        a = t.annotations
        assert a is not None and a.title, t.name
        assert a.read_only_hint is not None and a.destructive_hint is False, t.name
        assert a.open_world_hint is not None, t.name
        for arg, spec in t.input_schema.get("properties", {}).items():
            assert len(spec.get("description", "")) >= 10, f"{t.name}.{arg}"
    by = {t.name: t.annotations for t in tools}
    for name in ("search_firms", "firm_profile", "sql", "team_moves", "describe_tables", "data_status"):
        assert by[name].read_only_hint is True and by[name].open_world_hint is False, name
    if not hosted_mode:
        assert by["update_data"].read_only_hint is False and by["update_data"].open_world_hint is True
        assert by["enrich"].open_world_hint is True


def _add_13f_and_reports(db):
    import duckdb
    c = duckdb.connect(str(db))
    c.execute("create table f13_positions (crd varchar, period date, prev_period date, issuer varchar, class varchar, "
              "cusip varchar, ticker varchar, kind varchar, family varchar, value bigint, shares bigint, "
              "prev_value bigint, prev_shares bigint, status varchar)")
    c.execute("""insert into f13_positions values
        ('100', '2026-06-30', '2026-03-31', 'VANGUARD INDEX FDS', 'S&P 500 ETF', '922908363', 'VOO', 'etf',
         'Vanguard', 5000000, 100, 4000000, 80, 'increased'),
        ('100', '2026-06-30', '2026-03-31', 'NVIDIA CORP', 'COM', '67066G104', '', 'stock', '', 3000000, 50,
         null, null, 'new'),
        ('100', '2026-06-30', '2026-03-31', 'OLD CO', 'COM', '1', '', 'stock', '', 0, 0, 900000, 9, 'closed'),
        ('200', '2026-06-30', null, 'X', 'COM', '2', '', 'stock', '', 1, 1, null, null, 'new')""")
    c.execute("create table aum_reports (crd varchar, name varchar, state varchar, as_of varchar, filed date, "
              "aum_m double, accounts bigint, clients bigint)")
    c.execute("""insert into aum_reports values
        ('100', 'ACME', 'CO', '2025-12', '2026-03-18', 7469.53, 9147, 2764),
        ('100', 'ACME', 'CO', '2024-12', '2025-03-31', 5958.85, 7713, 2384),
        ('100', 'ACME', 'CO', '2024-12', '2025-01-15', 5000.00, 7000, 2000),
        ('100', 'ACME', 'CO', '2023-12', null, 4592.82, 6933, 2080)""")
    c.close()


def test_firm_profile_13f_positions_and_client_history(built_db):
    _add_13f_and_reports(built_db)
    c = data.connect(built_db)
    try:
        p = queries.firm_profile(c, "100")
    finally:
        c.close()
    top = p["top_positions_13f"]
    assert [t["name"] for t in top] == ["VOO", "NVIDIA CORP COM"]  # closed positions left out, largest first
    assert top[0] == {"name": "VOO", "ticker": "VOO", "issuer": "VANGUARD INDEX FDS", "class": "S&P 500 ETF",
                      "kind": "etf", "value_m": 5.0, "prev_value_m": 4.0, "shares_change_pct": 0.25,
                      "status": "increased"}
    assert top[1]["prev_value_m"] is None and top[1]["status"] == "new"
    assert p["position_changes_13f"] == {"period": "2026-06-30", "prev_period": "2026-03-31", "new": 1,
                                         "increased": 1, "decreased": 0, "unchanged": 0, "closed": 1}
    h = p["client_history"]
    assert [r["as_of"] for r in h] == ["2025-12", "2024-12", "2023-12"]  # one row per year: the latest filing
    assert h[0]["clients"] == 2764 and h[0]["clients_change_pct"] == 0.1594 and h[0]["avg_account_k"] == 816.6
    assert h[0]["aum_change_pct"] == 0.2535 and h[1]["clients_change_pct"] == 0.1462
    assert h[2]["clients_change_pct"] is None


def test_firm_profile_without_new_13f_columns(con):
    # old releases: f13_positions without ticker/status, no aum_reports -> the new keys are simply absent
    p = queries.firm_profile(con, "100")
    assert "top_positions_13f" not in p and "client_history" not in p


def test_firm_disclosures_and_sec_actions(con):
    f = queries.firm_profile(con, "100")
    d = f["disclosures"]
    assert d["types"] == ["SEC/CFTC regulatory", "SRO regulatory"] and d["items"] == ["11C(4)", "11E(2)"]
    assert d["drps_firm"] == 1 and d["drps_affiliates"] == 2 and d["drp_filed"] == "2024-03-15"
    assert d["details"] == "https://adviserinfo.sec.gov/firm/summary/100"
    assert [a["release_no"] for a in f["sec_actions"]] == ["34-1, IA-9"]
    assert f["sec_actions"][0]["url"] == "https://x/ia-9.pdf" and f["sec_actions"][0]["method"] == "name_state"
    assert f["sec_actions_mentioned"] == 1  # LR-8 names the firm (e.g. a rep's employer) without charging it
    b = queries.firm_profile(con, "200")
    assert b["disclosures"] == {} and b["sec_actions"] == [] and b["sec_actions_mentioned"] == 0
    p = queries.person_profile(con, "2")
    assert [(a["release_no"], a["method"]) for a in p["sec_actions"]] == [("LR-7", "crd_in_text")]
    assert queries.person_profile(con, "1")["sec_actions"] == []


def test_firm_profile_form_crs(con):
    crs = queries.firm_profile(con, "100")["form_crs"]
    assert crs["crs_url"] == "https://reports.adviserinfo.sec.gov/crs/crs_100.pdf"
    assert crs["disciplinary_history"] is False and crs["account_minimum"] == 250000
    assert crs["fee_types"] == ["asset-based", "hourly"] and crs["conflicts"] == ["third-party payments"]
    assert crs["services"] == "financial planning; portfolio management"
    assert "form_crs" not in queries.firm_profile(con, "200")  # no CRS on file
