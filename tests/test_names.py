import sys
from pathlib import Path

from riagraph import names

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def test_script_uses_package_helpers():
    import infer_emails as ie
    for f in ("name_tokens", "render", "detect_pattern", "confidence"):
        assert getattr(ie, f) is getattr(names, f)
    assert ie.PATTERNS is names.PATTERNS and ie.MIN_SHARE == names.MIN_SHARE == 0.5


def test_name_tokens_suffixes_initials_accents():
    assert names.name_tokens("ROBERT J SMITH JR") == ("robert", "smith")
    assert names.name_tokens("Robert Smith, CFP®") == ("robert", "smith")
    assert names.name_tokens("J. Robert Smith III") == ("robert", "smith")
    assert names.name_tokens("Zoë Ångström") == ("zoe", "angstrom")
    assert names.name_tokens("DONNA Sabatino") == ("donna", "sabatino")
    assert names.name_tokens("Smith") is None and names.name_tokens(None) is None


def test_confidence_takes_examples_and_share():
    assert names.confidence({"evidence": 3, "seen": 3}) == "high"
