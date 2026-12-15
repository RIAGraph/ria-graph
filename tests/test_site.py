"""riagraph.com one-pager (site/): links that must work, assets that must ship, and no third-party code."""
import re
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
HTML = (SITE / "index.html").read_text()


def test_connect_url_and_key_links():
    assert "https://mcp.riagraph.com/mcp" in HTML
    assert 'href="https://github.com/RIAGraph/ria-graph"' in HTML
    assert 'href="https://tally.so/r/PRAZyQ"' in HTML


def test_local_assets_exist():
    for src in re.findall(r'src="([^"]+)"', HTML):
        assert (SITE / src).is_file(), src


def test_no_third_party_scripts_or_styles():
    assert not re.search(r'<script[^>]+src=', HTML)
    assert not re.search(r'<link[^>]+stylesheet', HTML)


def test_images_have_alt_and_size():
    for tag in re.findall(r"<img[^>]+>", HTML):
        assert 'alt="' in tag and 'width="' in tag and 'height="' in tag, tag


def test_optout_contact():
    assert 'href="mailto:optout@riagraph.com"' in HTML
    assert "within minutes" in HTML and "next monthly release" in HTML
