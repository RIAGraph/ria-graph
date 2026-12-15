"""POST /optout: the email Worker hands over a sender to remove. Only hashes reach disk, never the address."""
import pytest
from starlette.testclient import TestClient

from riagraph import emails, hosted

SECRET = "s3cret-token"


@pytest.fixture
def env(built_db, tmp_path, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    return tmp_path / "optout"


def _app(optout_dir, secret=SECRET):
    limits = hosted.Limits(optout_dir=str(optout_dir) if optout_dir else None, optout_secret=secret)
    return hosted.create_app(limits, allowed_hosts=["testserver"])


def _post(c, body, secret=SECRET):
    return c.post("/optout", json=body, headers={"authorization": f"Bearer {secret}"} if secret else {})


def test_optout_stores_hash_and_masked_log(env):
    with TestClient(_app(env)) as c:
        r = _post(c, {"email": "  Jane.Doe@AcmeWealth.com ", "needs_human": True})
        assert r.status_code == 200 and r.json() == {"ok": True, "added": True}
        assert _post(c, {"email": "jane.doe@acmewealth.com"}).json() == {"ok": True, "added": False}
    assert (env / "requests.txt").read_text().split() == [emails.optout_hash("jane.doe@acmewealth.com")]
    lines = (env / "log.txt").read_text().splitlines()
    assert len(lines) == 2
    assert "j***@acmewealth.com" in lines[0] and "needs_human" in lines[0]
    assert "needs_human" not in lines[1]
    assert "jane" not in (env / "log.txt").read_text().lower()


def test_optout_rejects_bad_secret_and_bad_email(env):
    with TestClient(_app(env)) as c:
        assert _post(c, {"email": "a@b.com"}, secret="wrong").status_code == 401
        assert _post(c, {"email": "a@b.com"}, secret=None).status_code == 401
        assert _post(c, {"email": "not an email"}).status_code == 400
        assert _post(c, {"email": ["a@b.com"]}).status_code == 400
        assert c.post("/optout", content=b"{", headers={"authorization": f"Bearer {SECRET}"}).status_code == 400
        assert c.get("/optout").status_code == 405
    assert not (env / "requests.txt").exists()


def test_optout_off_unless_configured(env):
    for d, s in ((None, SECRET), (env, None), (env, "")):
        with TestClient(_app(d, secret=s)) as c:
            assert _post(c, {"email": "a@b.com"}).status_code == 404
    assert not env.exists()


def test_optout_limits_from_env(monkeypatch):
    monkeypatch.setenv("RIAGRAPH_OPTOUT_DIR", "/optout")
    monkeypatch.setenv("RIAGRAPH_OPTOUT_SECRET", "x")
    lim = hosted.Limits.from_env()
    assert lim.optout_dir == "/optout" and lim.optout_secret == "x"


def test_mask():
    assert hosted.mask_email("jane@firm.com") == "j***@firm.com"
    assert hosted.mask_email("j@firm.com") == "j***@firm.com"
