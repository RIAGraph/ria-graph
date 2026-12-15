"""riagraph.enrich: free guess from the installed release (the script harness is tests/test_enrich.py)."""
import duckdb
import pytest

from conftest import make_data_root
from riagraph import emails, enrich, release


def _db(tmp_path, ship=True, optout=()):
    root = make_data_root(tmp_path / "data", enrich=True)
    opt = tmp_path / "optout.txt"
    opt.write_text("".join(emails.optout_hash(x) + "\n" for x in optout))
    release.build(root, tmp_path / "rel", ship_emails=ship, optout=opt, log=lambda *a: None)
    return duckdb.connect(str(tmp_path / "rel" / "riagraph.duckdb"), read_only=True)


def _by_crd(out):
    return {r["crd"]: r for r in out["rows"]}


def test_brochure_guess_and_dual_registration(tmp_path):
    out = enrich.free_guess(_db(tmp_path), ["1", "2", "3", "4", "5", "6"], optout=set())
    r = _by_crd(out)
    assert set(enrich.COLUMNS) <= set(r["1"])
    assert (r["1"]["method"], r["1"]["email"], r["1"]["guessed_email"]) == ("brochure", "jane.doe@acmewealth.com", "")
    assert r["1"]["source_url"].endswith("BRCHR_VRSN_ID=12")
    assert (r["4"]["first"], r["4"]["last"], r["4"]["method"]) == ("Bob", "Smith", "brochure")
    john = r["2"]
    assert (john["method"], john["email"], john["guessed_email"]) == ("guessed", "", "john.roe@acmewealth.com")
    assert (john["pattern"], john["evidence"], john["confidence"], john["domain"]) == (
        "first.last", 2, "medium", "acmewealth.com")
    carl = r["5"]  # open at ACME (has a website) and BETA: BETA wins because his brochure email is there
    assert (carl["firm_crd"], carl["other_firm_crds"], carl["email"]) == ("200", "100", "carl@betaadv.com")
    assert r["6"]["method"] == "guessed" and r["6"]["guessed_email"] == "dee@betaadv.com"
    assert r["6"]["confidence"] == "low"
    assert out["summary"]["by_method"] == {"brochure": 3, "guessed": 3, "none": 0}


def test_hosted_mode_never_guesses(tmp_path):
    out = enrich.free_guess(_db(tmp_path), ["1", "2", "6"], guesses=False, optout=set())
    r = _by_crd(out)
    assert r["1"]["email"] == "jane.doe@acmewealth.com"
    for crd in ("2", "6"):
        assert (r[crd]["method"], r[crd]["guessed_email"], r[crd]["pattern"]) == ("none", "", "")
    assert r["2"]["domain"] == "acmewealth.com" and r["2"]["first"] == "John"
    assert "guess" not in str(out["rows"]).replace("guessed_email", "")


def test_optouts_hide_addresses_and_domains_without_a_hint(tmp_path):
    con = _db(tmp_path, optout=())
    out = enrich.free_guess(con, ["1", "2", "3", "5", "6"],
                            optout={emails.optout_hash("@betaadv.com"), emails.optout_hash("jane.doe@acmewealth.com")})
    r = _by_crd(out)
    assert "betaadv" not in str(out) and "jane.doe" not in str(out)
    assert (r["1"]["method"], r["1"]["guessed_email"]) == ("none", "")  # the guess would be the opted-out address
    assert (r["3"]["method"], r["3"]["domain"]) == ("none", "")
    assert r["5"]["firm_crd"] == "100"  # his BETA email is gone, so the firm with a website is used
    assert all(set(x) == set(r["2"]) for x in out["rows"])


def test_missing_brochure_emails_table(tmp_path):
    out = enrich.free_guess(_db(tmp_path, ship=False), ["1", "2"], optout=set())
    assert {r["method"] for r in out["rows"]} == {"none"}
    assert any("brochure_emails" in n for n in out["notes"])


def test_select_reps(tmp_path):
    con = _db(tmp_path)
    crds, notes = enrich.select_reps(con, crds=["2", " 1", "2", "999"])
    assert crds == ["2", "1"] and any("999" in n or "1 CRD" in n for n in notes)
    crds, _ = enrich.select_reps(con, sql="select crd from people where crd in ('3', '4') order by crd")
    assert crds == ["3", "4"]
    crds, notes = enrich.select_reps(con, crds=["1", "2", "3"], cap=2)
    assert crds == ["1", "2"] and any("first 2" in n for n in notes)
    with pytest.raises(ValueError, match="crd"):
        enrich.select_reps(con, sql="select name from people")
    with pytest.raises(ValueError):
        enrich.select_reps(con)


def test_pick_firm():
    spells = [("100", "2024-01-01"), ("200", "2018-01-01"), ("300", "2025-01-01")]
    assert enrich.pick_firm(spells, evidence={"200"}, websites={"100": "a.com"}) == "200"
    assert enrich.pick_firm(spells, evidence=set(), websites={"100": "a.com"}) == "100"
    assert enrich.pick_firm(spells, evidence=set(), websites={}) == "300"
    assert enrich.pick_firm([], set(), {}) is None


def test_learn_format_needs_majority():
    rows = [("jane.doe@a.com", "Jane Doe"), ("bob.smith@a.com", "Bob Smith"), ("al@a.com", "Al Gore")]
    lp = enrich.learn_format(rows)
    assert (lp["pattern"], lp["email_domain"], lp["evidence"], lp["seen"]) == ("first.last", "a.com", 2, 3)
    assert enrich.learn_format([("jane.doe@a.com", "Jane Doe"), ("bsmith@a.com", "Bob Smith"),
                                ("al@a.com", "Al Gore")]) is None
    assert enrich.learn_format([("info@a.com", "Jane Doe")]) is None


def _export_rows():
    base = dict.fromkeys(enrich.COLUMNS, "")
    return [dict(base, crd="1", first="Jane", last="Doe", firm_crd="100", firm_name="ACME", domain="acme.com",
                 email="jane.doe@acme.com", method="brochure", source_url="https://x/12"),
            dict(base, crd="2", first="John", last="Roe", firm_crd="100", firm_name="ACME", domain="acme.com",
                 guessed_email="john.roe@acme.com", method="guessed", pattern="first.last", evidence=2,
                 confidence="medium")]


def _read(buf):
    import csv
    import io
    return list(csv.DictReader(io.StringIO(buf.getvalue())))


def test_write_csv_plain_and_clay_have_every_row():
    import io
    for fmt in ("plain", "clay"):
        buf = io.StringIO()
        assert enrich.write_csv(_export_rows(), fmt, stream=buf) == 2
        got = _read(buf)
        assert [r["crd"] for r in got] == ["1", "2"] and list(got[0])[:3] == ["crd", "first", "last"]
        assert got[1]["email"] == "" and got[1]["guessed_email"] == "john.roe@acme.com"


def test_write_csv_apollo_and_hunter_only_missing_emails_unless_all():
    import io
    buf = io.StringIO()
    assert enrich.write_csv(_export_rows(), "apollo", stream=buf) == 1
    got = _read(buf)
    assert list(got[0])[:5] == ["First Name", "Last Name", "Company", "Website", "Email"]
    assert got[0]["Email"] == "" and got[0]["Guessed Email"] == "john.roe@acme.com" and got[0]["CRD"] == "2"
    buf = io.StringIO()
    assert enrich.write_csv(_export_rows(), "hunter", stream=buf, all_rows=True) == 2
    got = _read(buf)
    assert list(got[0])[:4] == ["First name", "Last name", "Domain", "Company"]
    assert got[0]["Email"] == "jane.doe@acme.com" and got[0]["Source URL"] == "https://x/12"
    with pytest.raises(ValueError):
        enrich.write_csv([], "salesforce", stream=io.StringIO())


def test_write_csv_keeps_provider_columns_and_never_a_key(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTER_API_KEY", "sk_SECRET")
    rows = _export_rows()
    rows[1].update(provider="hunter", provider_email="jroe@acme.com", provider_score=90, provider_status="valid",
                   email="jroe@acme.com", method="hunter")
    p = tmp_path / "out.csv"
    enrich.write_csv(rows, "plain", path=p)
    text = p.read_text()
    assert "provider_score" in text.splitlines()[0] and "jroe@acme.com" in text and "sk_SECRET" not in text


def _cli_db(tmp_path, monkeypatch):
    _db(tmp_path).close()
    monkeypatch.setenv("RIAGRAPH_DB", str(tmp_path / "rel" / "riagraph.duckdb"))
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(emails, "OPTOUT", tmp_path / "no-optouts.txt")


def test_cli_enrich_file_end_to_end(tmp_path, monkeypatch, capsys):
    import csv
    from riagraph import cli
    _cli_db(tmp_path, monkeypatch)
    src = tmp_path / "reps.csv"
    src.write_text("CRD,note\n1,a\n2,b\n6,c\n")
    out = tmp_path / "out.csv"
    cli.main(["enrich", str(src), "-o", str(out)])
    rows = list(csv.DictReader(out.open()))
    assert [(r["crd"], r["method"]) for r in rows] == [("1", "brochure"), ("2", "guessed"), ("6", "guessed")]
    err = capsys.readouterr().err
    assert "3 reps" in err and "brochure 1" in err and str(out) in err


def test_cli_enrich_sql_default_path_and_format(tmp_path, monkeypatch, capsys):
    from riagraph import cli
    _cli_db(tmp_path, monkeypatch)
    cli.main(["enrich", "--sql", "select crd from people where crd in ('1', '2')", "--format", "apollo"])
    files = list((tmp_path / "home" / "exports").glob("*enrich*.csv"))
    assert len(files) == 1
    lines = files[0].read_text().splitlines()
    assert lines[0].startswith("First Name,Last Name") and len(lines) == 2  # Jane has an email: left out


def test_cli_enrich_provider_without_key_fails_before_work(tmp_path, monkeypatch, capsys):
    from riagraph import cli
    _cli_db(tmp_path, monkeypatch)
    monkeypatch.delenv("HUNTER_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["enrich", "--sql", "select crd from people", "--hunter", "-o", str(tmp_path / "o.csv")])
    assert "HUNTER_API_KEY" in capsys.readouterr().err and not (tmp_path / "o.csv").exists()


def test_cli_enrich_with_provider(tmp_path, monkeypatch, capsys):
    from riagraph import cli, providers
    _cli_db(tmp_path, monkeypatch)
    monkeypatch.setenv("HUNTER_API_KEY", "sk_SECRET")

    class FakeHunter:
        name = "hunter"

        def find(self, first, last, domain, company=""):
            return {"email": f"{first[0]}{last}@acmewealth.com".lower(), "score": 88, "status": "valid"}

    monkeypatch.setattr(providers, "get", lambda name: FakeHunter())
    monkeypatch.setattr(providers, "THROTTLE", 0)
    out = tmp_path / "o.csv"
    cli.main(["enrich", "--sql", "select crd from people where crd in ('1', '2')", "--hunter", "--recheck",
              "-o", str(out)])
    text = out.read_text()
    assert "jroe@acmewealth.com" in text and "sk_SECRET" not in text
    err = capsys.readouterr().err
    assert "hunter: looked up 1" in err and "sk_SECRET" not in err


def _mcp(tmp_path, monkeypatch, args, hosted_limits=None):
    import asyncio

    from mcp import Client

    from riagraph import server
    if not (tmp_path / "rel").exists():
        _cli_db(tmp_path, monkeypatch)

    async def go():
        async with Client(server.build_server(hosted=hosted_limits)) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            return names, await c.call_tool("enrich", args)
    return asyncio.run(go())


def test_mcp_enrich_local_writes_file(tmp_path, monkeypatch):
    names, res = _mcp(tmp_path, monkeypatch, {"crds": ["1", "2", "6"], "format": "clay"})
    out = res.structured_content
    assert "enrich" in names and not res.is_error
    assert out["summary"]["by_method"] == {"brochure": 1, "guessed": 2, "none": 0}
    assert out["path"] and open(out["path"]).readline().startswith("crd,first,last")
    assert out["rows"][1]["guessed_email"] == "john.roe@acmewealth.com" and out["rows_written"] == 3


def test_mcp_enrich_local_provider_needs_env_key(tmp_path, monkeypatch):
    monkeypatch.delenv("APOLLO_API_KEY", raising=False)
    _, res = _mcp(tmp_path, monkeypatch, {"crds": ["2"], "provider": "apollo"})
    assert "APOLLO_API_KEY" in res.structured_content["error"]


def test_mcp_enrich_hosted_no_guesses_no_provider_no_file(tmp_path, monkeypatch):
    from riagraph import hosted
    limits = hosted.Limits()
    names, res = _mcp(tmp_path, monkeypatch, {"sql": "select crd from people where crd in ('1', '2', '6')"}, limits)
    out = res.structured_content
    assert "enrich" in names and "path" not in out
    assert "guess" not in str(out["rows"]) and {r["method"] for r in out["rows"]} == {"brochure", "none"}
    assert out["rows"][0]["email"] == "jane.doe@acmewealth.com"
    assert not (tmp_path / "home" / "exports").exists()
    _, res = _mcp(tmp_path, monkeypatch, {"crds": ["2"], "provider": "hunter"}, limits)
    assert "install RIAGraph locally" in res.structured_content["error"]


def test_write_csv_neutralizes_formulas():
    import io
    buf = io.StringIO()
    enrich.write_csv([{"crd": "1", "first": "=cmd()", "last": "@x", "firm_name": "+Acme"}], "plain", stream=buf)
    got = _read(buf)[0]
    assert (got["first"], got["last"], got["firm_name"]) == ("'=cmd()", "'@x", "'+Acme")
