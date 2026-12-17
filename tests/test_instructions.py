"""The MCP instructions are what an agent reads first: they must name every dataset the release ships."""
from riagraph import release, server


def test_catalog_covers_every_shipped_table():
    covered = {t for _, tables in server.CATALOG for t in tables}
    shipped = {t.name for t in release.TABLES}
    assert shipped - covered == set(), "add new tables to server.CATALOG"
    assert covered - shipped == set(), "CATALOG names a table the release does not have"


def test_instructions_list_each_dataset():
    for line, _ in server.CATALOG:
        assert line in server.INSTRUCTIONS
        assert line in server.HOSTED_INSTRUCTIONS


def test_instructions_send_what_is_here_questions_to_describe_tables():
    for text in (server.INSTRUCTIONS, server.HOSTED_INSTRUCTIONS):
        assert "what data" in text.lower() and "describe_tables" in text
    for kw in ("insurance", "family offices", "foundations", "designations", "disclosures", "13F", "401(k)",
               "Form ADV"):
        assert kw.lower() in server.INSTRUCTIONS.lower(), kw


def test_readme_lists_the_same_datasets():
    from pathlib import Path
    readme = (Path(__file__).parent.parent / "README.md").read_text()
    for line, _ in server.CATALOG:
        assert f"- {line}" in readme, line
