"""Person-name helpers for email formats: tokenize a name, render or detect a local part, rate a learned format.

Shared by `riagraph enrich` and scripts/infer_emails.py.
"""
import re
import unicodedata

PATTERNS = {
    "first.last": lambda f, s: f"{f}.{s}",
    "first_last": lambda f, s: f"{f}_{s}",
    "firstlast": lambda f, s: f"{f}{s}",
    "flast": lambda f, s: f"{f[0]}{s}",
    "f.last": lambda f, s: f"{f[0]}.{s}",
    "firstl": lambda f, s: f"{f}{s[0]}",
    "first.l": lambda f, s: f"{f}.{s[0]}",
    "lastf": lambda f, s: f"{s}{f[0]}",
    "last.first": lambda f, s: f"{s}.{f}",
    "first": lambda f, s: f,
    "last": lambda f, s: s,
}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "esq"}
MIN_SHARE = 0.5  # majority format must explain at least half the evidence


def name_tokens(name):
    """'Jane A. Doe, Jr.' -> ('jane', 'doe'); None if no usable first + last."""
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    name = re.sub(r"\"[^\"]*\"|\([^)]*\)", " ", name.split(",")[0])
    tokens = []
    for t in name.split():
        t = re.sub(r"[^a-z]", "", t.lower())
        if len(t) > 1 and t not in SUFFIXES:
            tokens.append(t)
    return (tokens[0], tokens[-1]) if len(tokens) >= 2 else None


def render(pattern, first, last):
    return PATTERNS[pattern](first, last)


def detect_pattern(local, first, last):
    return next((p for p in PATTERNS if render(p, first, last) == local), None)


def confidence(lp):
    share = lp["evidence"] / lp["seen"]
    if lp["evidence"] >= 3 and share >= 0.8:
        return "high"
    if lp["evidence"] >= 2 and share >= 0.6:
        return "medium"
    return "low"


def display_name(name):
    """'BOB SMITH JR' -> ('Bob', 'Smith') for an import file; ('', '') when there is no first + last."""
    name = re.sub(r"\"[^\"]*\"|\([^)]*\)", " ", (name or "").split(",")[0])
    words = []
    for w in name.split():
        w = w.strip(".,;:")
        plain = re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", w).encode("ascii", "ignore").decode().lower())
        if len(plain) > 1 and plain not in SUFFIXES:
            words.append(w.title() if w.isupper() else w)
    return (words[0], words[-1]) if len(words) >= 2 else ("", "")
