import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import infer_emails as ie


def test_name_tokens():
    assert ie.name_tokens("Jane A. Doe, Jr.") == ("jane", "doe")
    assert ie.name_tokens("Mary-Kate O'Brien") == ("marykate", "obrien")
    assert ie.name_tokens("José Núñez III") == ("jose", "nunez")
    assert ie.name_tokens("William \"Bill\" Smith") == ("william", "smith")
    assert ie.name_tokens("Cher") is None


def test_detect_and_render_round_trip():
    cases = {"jane.doe": "first.last", "jdoe": "flast", "janedoe": "firstlast", "jane_doe": "first_last",
             "j.doe": "f.last", "janed": "firstl", "doej": "lastf", "doe.jane": "last.first", "jane": "first",
             "doe": "last"}
    for local, pattern in cases.items():
        assert ie.detect_pattern(local, "jane", "doe") == pattern
        assert ie.render(pattern, "jane", "doe") == local
    assert ie.detect_pattern("info", "jane", "doe") is None


def test_learn_patterns_picks_majority_and_email_domain():
    people = [
        {"domain": "acme.com", "name": "Jane Doe", "email": "jane.doe@acme.com"},
        {"domain": "acme.com", "name": "Bob Smith", "email": "bob.smith@acme.com"},
        {"domain": "acme.com", "name": "Al Gore", "email": "agore@acme.com"},
        {"domain": "other.com", "name": "Sam Other", "email": "sam.other@bigbd.com"},
        {"domain": "acme.com", "name": "Carla Reyes", "email": ""},
    ]
    learned = ie.learn_patterns(people)
    assert learned["acme.com"] == {"pattern": "first.last", "email_domain": "acme.com", "evidence": 2, "seen": 3}
    assert learned["other.com"]["email_domain"] == "bigbd.com"


def test_guess_emails_only_for_people_without_email():
    people = [
        {"domain": "acme.com", "name": "Jane Doe", "email": "jane.doe@acme.com", "title": "CEO", "role": "leadership"},
        {"domain": "acme.com", "name": "Carla Reyes", "email": "", "title": "Marketing Lead", "role": "marketing"},
        {"domain": "nopattern.com", "name": "Zed Zed", "email": "", "title": "Advisor", "role": "advisor"},
    ]
    learned = ie.learn_patterns(people)
    guesses = ie.guess_emails(people, learned)
    assert [(g["name"], g["guessed_email"], g["confidence"]) for g in guesses] == [
        ("Carla Reyes", "carla.reyes@acme.com", "low")]


def test_confidence_levels():
    assert ie.confidence({"evidence": 5, "seen": 5}) == "high"
    assert ie.confidence({"evidence": 2, "seen": 2}) == "medium"
    assert ie.confidence({"evidence": 1, "seen": 1}) == "low"
    assert ie.confidence({"evidence": 3, "seen": 6}) == "low"


def test_guess_emails_skips_names_whose_first_name_is_not_real():
    people = [
        {"domain": "acme.com", "name": "Jane Doe", "email": "jane.doe@acme.com"},
        {"domain": "acme.com", "name": "Carla Reyes", "email": ""},
        {"domain": "acme.com", "name": "Frequently Asked Questions", "email": ""},
        {"domain": "acme.com", "name": "Smarter Future", "email": ""},
    ]
    learned = ie.learn_patterns(people)
    guesses = ie.guess_emails(people, learned, first_names={"jane", "carla"})
    assert [g["name"] for g in guesses] == ["Carla Reyes"]


def test_load_first_names_keeps_names_seen_3_plus_times(tmp_path):
    (tmp_path / "agents.csv").write_text("first,last\nJane,Doe\nJANE,Roe\nJane,Poe\nZork,Q\n")
    (tmp_path / "advisors.csv").write_text("first,last\nCarla,A\nCarla,B\nCarla,C\n")
    assert ie.load_first_names(tmp_path) == {"jane", "carla"}
