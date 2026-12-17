"""Investment-theme tags (direct indexing, private credit, crypto, ESG, estate planning, physicians ...) from Form ADV
Part 2A brochure text.

Reads the per-zip JSONL files written by brochure_archive.py / brochure_current.py
(data/raw/sec_brochures_archive/*.jsonl.gz) and writes data/brochure_themes/<date>/:
  firm_year.csv.gz  one row per firm and year: themes unioned across that year's brochures
  themes.csv.gz     one row per firm, its newest brochure year: themes + evidence (JSON: theme -> the sentence that
                    triggered it, so anyone can check the tag)
  summary.json      counts per theme

  .venv/bin/python scripts/brochure_themes.py [--workers 12] [--out DIR]

A theme counts only from a sentence that (1) names the theme, (2) has the firm as its subject ("we", "our", "the
firm", "the adviser", or the firm's own short name) and an action verb (offer, provide, recommend, invest, use ...),
and (3) is not a negation ("we do not invest in crypto"), a risk disclosure ("Cryptocurrency risk ... volatile"),
personal-trading / code-of-ethics text, or a long list of asset classes (Item 8 boilerplate). Some themes add their
own exclusions (ownership by a private equity firm; real estate agent licenses; 401(k) rollover boilerplate). Niche
client themes (physicians, athletes, business owners) need a focus word (specialize, focus, primarily, niche ...).
This trades recall for precision: a firm without a tag may still do the thing.
"""
import argparse
import collections
import csv
import datetime as dt
import gzip
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "data" / "raw" / "sec_brochures_archive"
OUT_ROOT = ROOT / "data" / "brochure_themes"


def _rx(*alts):
    return re.compile(r"\b(?:" + "|".join(alts) + r")", re.I)


# theme -> pattern. ASSET themes are the ones Item 8 boilerplate lists; a sentence naming 4+ of them is a list.
THEMES = {
    "direct indexing": _rx(r"direct[- ]index(?:ing|ed)?\b", r"custom(?:ized)? index(?:ing)?\b",
                           r"personali[sz]ed index(?:ing)?\b"),
    "tax-loss harvesting": _rx(r"tax[- ]loss harvest\w*", r"harvest(?:ing|s)? (?:of )?(?:tax |capital )?losses",
                               r"loss[- ]harvesting"),
    "private credit": _rx(r"private credit\b", r"private debt\b", r"direct lending\b"),
    "private equity": _rx(r"private equity\b"),
    "real estate investments": _rx(r"real estate (?:investment|fund|partnership|securit|propert|holding|asset|"
                                   r"strateg|portfolio|syndicat|program|offering|LP|limited partnership)\w*",
                                   r"REITs?\b", r"real assets\b", r"1031 exchanges?\b", r"Delaware statutory trusts?\b",
                                   r"\bDSTs?\b"),
    "alternatives": _rx(r"hedge funds?\b", r"alternative investments?\b", r"alternative (?:assets?|strateg(?:y|ies)|"
                        r"funds?|asset class(?:es)?)\b", r"liquid alternatives\b", r"interval funds?\b"),
    "crypto": _rx(r"crypto\w*", r"digital assets?\b", r"bitcoin\b", r"ethereum\b"),
    "esg": _rx(r"ESG\b", r"socially responsible\b", r"SRI\b", r"impact investing\b", r"impact investments?\b(?! decision)", r"sustainable invest\w*",
               r"values[- ](?:based|aligned) invest\w*", r"faith[- ]based invest\w*", r"biblically responsible\b",
               r"environmental, social,? and governance\b"),
    "annuities": _rx(r"annuit(?:y|ies)\b"),
    "insurance planning": _rx(r"insurance (?:planning|needs|analysis|review)\b", r"risk management planning\b",
                              r"long[- ]term care planning\b", r"life insurance (?:planning|needs)\b"),
    "estate planning": _rx(r"estate planning\b", r"wealth transfer planning\b"),
    "tax planning": _rx(r"tax planning\b"),
    "tax preparation": _rx(r"tax (?:return )?preparation\b", r"prepar\w* (?:\w+ ){0,2}tax returns?\b"),
    "401(k) consulting": _rx(r"plan sponsors?\b", r"3\((?:21|38)\)", r"retirement plan (?:consulting|consultant|"
                             r"advisory)\b", r"(?:401\(k\)|403\(b\)|qualified retirement) plan consulting\b"),
    "options strategies": _rx(r"covered calls?\b", r"options? (?:strateg(?:y|ies)|writing|overlay|income)\b",
                              r"writ\w* (?:covered )?(?:call|put)(?: option)?s?\b", r"protective puts?\b",
                              r"(?:call|put) writing\b"),
    "separately managed accounts": _rx(r"separately managed accounts?\b", r"SMAs?\b", r"unified managed accounts?\b",
                                       r"UMAs?\b"),
    "model portfolios": _rx(r"model portfolios?\b", r"TAMPs?\b", r"turnkey asset management\b",
                            r"model providers?\b"),
    "physicians": _rx(r"physicians\b", r"doctors\b", r"dentists\b", r"medical professionals\b",
                      r"healthcare professionals\b", r"veterinarians\b"),
    "athletes": _rx(r"(?:professional )?athletes\b", r"entertainers\b", r"sports professionals\b"),
    "business owners": _rx(r"business owners\b", r"entrepreneurs\b", r"closely[- ]held business\w*"),
}
ASSET = {"private credit", "private equity", "real estate investments", "alternatives", "crypto", "annuities",
         "options strategies"}
NICHE = {"physicians", "athletes", "business owners"}
LIST_MIN = 4  # distinct asset themes in one sentence -> treat as boilerplate list

SUBJECT = re.compile(r"\b(?:we|our|us|the (?:firm|adviser|advisor|registrant|company)|firm's|adviser's|advisor's|"
                     r"registrant's)\b", re.I)
VERB = re.compile(r"\b(?:offer|provid|recommend|invest|manag|advis|utiliz|use[sd]?\b|using|employ|implement|construct|"
                  r"build|allocat|specializ|focus|assist|help|includ|access|serv|engag|prepar|perform|conduct|act|"
                  r"incorporat|appl|harvest|sell|sold|write|writ|consider|seek|select|monitor|design|deliver|create|"
                  r"coordinat|review|analy[sz]|work)\w*", re.I)
FOCUS = re.compile(r"\b(?:speciali[sz]\w*|focus\w*|niche|dedicated|tailor\w*|primar\w*|cater\w*|exclusively|"
                   r"concentrat\w*|majority of (?:our|its) clients|predominantly|mostly)\b", re.I)
# phrases that contain a negation word but don't negate
NOT_NEG = re.compile(r"not limited to|not only|whether or not|if not\b|no (?:additional|extra|separate) "
                     r"(?:fee|charge|cost)s?|not necessarily|no longer than|no less than|no more than", re.I)
NEG = re.compile(r"\b(?:not|never|no|nor|neither|cannot|can't|don't|doesn't|won't|isn't|aren't|without|unable|"
                 r"prohibit\w*|refrain\w*|declin\w*|exclud\w*|avoid\w*)\b|n['\u2019]t\b", re.I)
RISK_OK = re.compile(r"risk (?:management|tolerance|profile|capacity|assessment)", re.I)
RISK = re.compile(r"\b(?:risk|risks|risky|volatil\w*|speculat\w*|illiquid\w*|hack\w*|fraud\w*|theft|lose|"
                  r"uncertain\w*|loss of|exacerbat\w*|adverse\w*|unpredictab\w*|impossible to predict|affected by|"
                  r"(?:beyond|outside)(?: of)? (?:the |our |its )?[\w’']+ control)\b", re.I)
PERSONAL = re.compile(r"access persons?|supervised persons?|code of ethics|personal (?:trading|securities|accounts?|"
                      r"investments?|holdings)|their own accounts?|employees? (?:may|can) (?:buy|sell|trade|invest)|"
                      r"permitted to invest",
                      re.I)
# Part 2B education text ("CFS candidates must complete a program on ... REITs") and plans the firm may make later
NOT_A_SERVICE = re.compile(r"\b(?:candidates?|curriculum|coursework|designation|in the future)\b", re.I)
# Item 9 disciplinary text names products without the firm offering them
DISCIPLINARY = re.compile(r"\b(?:violat\w*|consent order|censur\w*|sanction\w*|settle(?:d|ment)|EBSA|FINRA "
                          r"(?:found|alleged)|cease[- ]and[- ]desist)\b", re.I)
# a service the firm sends clients elsewhere for, not one it provides
REFERRAL = re.compile(r"\brefer(?:s|red|ral|rals|ring)?\b|relationships with|professionals who provide|"
                      r"consult (?:with )?(?:a|an|your|their) (?:qualified |own )?(?:tax|legal|accounting|"
                      r"professional|attorney|accountant|CPA)|qualified tax professional|engage (?:the services of )?"
                      r"(?:a |an |certain )?(?:third[- ]party|outside|other) |third[- ]party service providers|"
                      r"CFP Board|subject areas|designation|curriculum|contact information for|who speciali[sz]e "
                      r"in", re.I)
SERVICES = {"tax planning", "tax preparation", "estate planning", "insurance planning"}
# planning services are often bullet lists under a lead-in ("our planning services include: \u2022 Tax Planning ..."):
# for them a lead-in in the SERVICE_WINDOW chars before the mention stands in for "we offer"
SERVICE_CUE = re.compile(r"\b(?:services?|planning|engagements?|plans?|advice)\b[^.]{0,120}?\b(?:include[sd]?|including|"
                         r"following|areas|topics|such as|cover\w*|address\w*|consist\w*)\b", re.I)
SERVICE_WINDOW = 350
EXTRA_NOT = {
    "private equity": re.compile(r"\b(?:own(?:ed|s|ership|er)?|acqui\w+|stake|equity interest|parent|holding "
                                 r"company|transaction|capital partners|backed|sponsor\w* of (?:the|our) firm|"
                                 r"minority|majority)\b", re.I),
    "real estate investments": re.compile(r"real estate (?:agent|broker|licen|sales|brokerage|company|business|"
                                          r"activit|services|appraisal|mortgage|loan)", re.I),
    "401(k) consulting": re.compile(r"roll ?over|rolling over|roll(?:ing)? (?:it |your )?(?:assets )?over|\bIRA\b",
                                    re.I),
    "alternatives": re.compile(r"alternative investment (?:fund managers?|vehicles?)|\bAIFMs?\b", re.I),
    "business owners": re.compile(r"\b(?:network|sourc\w*)\b", re.I),
    "annuities": re.compile(r"\b(?:rollover|surrender charges?|1035)\b", re.I),
    "tax planning": re.compile(r"year[- ]end tax planning", re.I),
    "estate planning": re.compile(r"estate planning (?:purposes|attorneys?|lawyers?|documents|vehicles?|trusts?|"
                                  r"entit)", re.I),
    "physicians": re.compile(r"\b(?:death|disability|incapacit\w*|illness)\b", re.I),
}
BOUNDARY = re.compile(r"[.!?][\"\u201d\u2019')]*(?=\s)|[\u2022\u25cf\u25aa\u25a0\u279c\uf0b7](?=\s)|"
                      r"\s(?=Item \d{1,2}\b)")
MAX_SENT = 450


def _sentence(text, start, end):
    """The sentence around text[start:end], or None if it's longer than MAX_SENT (a table or a run-on list)."""
    lo = max(0, start - MAX_SENT)
    last = None
    for m in BOUNDARY.finditer(text, lo, start):
        last = m
    if last is None and lo > 0:
        return None
    s = last.end() if last else 0
    m = BOUNDARY.search(text, end, min(len(text), end + MAX_SENT))
    if m is None and end + MAX_SENT < len(text):
        return None
    e = m.end() if m else len(text)
    sent = text[s:e].strip()
    return sent if len(sent) <= MAX_SENT else None


def _aliases(firm_name):
    """Short names a brochure uses for its own firm: first word, first two words, and the initials."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z&'-]*", firm_name or "")
             if w.upper() not in {"THE", "LLC", "INC", "LP", "LLP", "LTD", "CO", "CORP", "CORPORATION", "COMPANY",
                                  "GROUP", "OF", "AND", "&"}]
    out = set()
    if words:
        if len(words[0]) >= 4 and words[0].upper() not in {"FIRST", "WEALTH", "CAPITAL", "FINANCIAL", "INVESTMENT",
                                                           "ADVISORS", "ADVISERS", "ASSET", "PRIVATE", "GLOBAL",
                                                           "AMERICAN", "NATIONAL", "UNITED", "NORTH", "SOUTH", "EAST",
                                                           "WEST", "NEW", "TRUST", "MANAGEMENT", "PARTNERS"}:
            out.add(words[0])
        if len(words) >= 2:
            out.add(" ".join(words[:2]))
        if 2 <= len(words) <= 5:
            out.add("".join(w[0] for w in words).upper())
    out = {a for a in out if len(a) >= 3}
    if not out:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(a) for a in sorted(out, key=len, reverse=True)) + r")\b",
                      re.I)


def _service_list(before):
    """The text just before a service mention introduces a list of services, with no negation in it."""
    m = None
    for m in SERVICE_CUE.finditer(before):
        pass
    return m is not None and not NEG.search(NOT_NEG.sub(" ", before[m.start():]))


def _qualifies(theme, sent, firm_rx, before=""):
    affirmative = (SUBJECT.search(sent) or (firm_rx and firm_rx.search(sent))) and (
        FOCUS.search(sent) if theme in NICHE else VERB.search(sent))
    if not affirmative and not (theme in SERVICES and _service_list(before)):
        return False
    if NEG.search(NOT_NEG.sub(" ", sent)):
        return False
    stripped = THEMES[theme].sub(" ", RISK_OK.sub(" ", sent))
    # planning services name the client's risks ("risk management and insurance planning"); only assets get the
    # risk-disclosure test
    if (theme not in SERVICES and RISK.search(stripped)) or PERSONAL.search(sent) or DISCIPLINARY.search(sent) \
            or NOT_A_SERVICE.search(sent):
        return False
    if theme in SERVICES and REFERRAL.search(sent):
        return False
    if theme in EXTRA_NOT and EXTRA_NOT[theme].search(sent):
        return False
    if theme in ASSET and sum(1 for t in ASSET if THEMES[t].search(sent)) >= LIST_MIN:
        return False
    return True


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)*")  # also catches a missing TLD
PHONE_RE = re.compile(r"(\+?1[-. ]?)?\(?\b\d{3}\)?[-. ]?\d{3}[-. ]\d{4}\b")


def scrub(text):
    """Drop email addresses and phone numbers from evidence text (it ships ungated)."""
    return PHONE_RE.sub("[removed]", EMAIL_RE.sub("[removed]", text))


def extract(text, firm_name=""):
    """(sorted themes, {theme: first qualifying sentence, emails and phones removed})."""
    text = re.sub(r"\s+", " ", text or "")
    firm_rx = _aliases(firm_name)
    evidence = {}
    for theme, rx in THEMES.items():
        for m in rx.finditer(text):
            sent = _sentence(text, m.start(), m.end())
            if sent and _qualifies(theme, sent, firm_rx, text[max(0, m.start() - SERVICE_WINDOW):m.start()]):
                evidence[theme] = scrub(sent)
                break
    return sorted(evidence), evidence


META = ("crd", "brochure_id", "date", "firm_name")


def process_file(path):
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            tags, ev = extract(r.get("text", ""), r.get("firm_name", ""))
            out.append({**{k: r.get(k, "") or "" for k in META}, "themes": tags, "evidence": ev})
    return out


def firm_year(rows):
    """Union each firm's brochures within a calendar year; keep the evidence from the newest brochure."""
    acc = {}
    for r in sorted(rows, key=lambda r: (r["crd"], r["date"])):
        if not r["crd"] or not r["date"]:
            continue
        k = (r["crd"], r["date"][:4])
        a = acc.setdefault(k, {"crd": r["crd"], "year": r["date"][:4], "date": r["date"], "firm_name": r["firm_name"],
                               "brochures": 0, "themes": set(), "evidence": {}})
        a["brochures"] += 1
        a["date"] = max(a["date"], r["date"])
        a["firm_name"] = r["firm_name"] or a["firm_name"]
        a["themes"] |= set(r["themes"])
        a["evidence"].update(r["evidence"])
    out = [{**a, "themes": sorted(a["themes"])} for a in acc.values()]
    return sorted(out, key=lambda r: (r["crd"], r["year"]))


def latest(fy):
    """Each firm's newest year."""
    best = {}
    for r in fy:
        if r["crd"] not in best or r["year"] > best[r["crd"]]["year"]:
            best[r["crd"]] = r
    return [best[c] for c in sorted(best)]


def _write(path, rows, cols):
    with gzip.open(path, "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow([";".join(r[c]) if isinstance(r[c], list) else
                        json.dumps(r[c], ensure_ascii=False, sort_keys=True) if isinstance(r[c], dict) else r[c]
                        for c in cols])


def run(src_dir=SRC_DIR, out_dir=None, workers=8):
    out_dir = Path(out_dir or OUT_ROOT / dt.date.today().isoformat())
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(Path(src_dir).glob("*.jsonl.gz"))
    rows = []
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            for f, part in zip(files, pool.map(process_file, files)):
                rows.extend(part)
                print(f"{f.name}: {len(part):,}", flush=True)
    else:
        for f in files:
            rows.extend(process_file(f))
    fy = firm_year(rows)
    _write(out_dir / "firm_year.csv.gz", fy, ["crd", "year", "date", "firm_name", "brochures", "themes"])
    lt = latest(fy)
    _write(out_dir / "themes.csv.gz", lt, ["crd", "firm_name", "year", "date", "brochures", "themes", "evidence"])
    summary = {"brochures": len(rows), "firms": len(lt), "firm_years": len(fy),
               "latest_firms_by_theme": dict(collections.Counter(t for r in lt for t in r["themes"]).most_common()),
               "latest_firms_with_any_theme": sum(1 for r in lt if r["themes"])}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return out_dir


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--src", default=str(SRC_DIR))
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    run(src_dir=a.src, out_dir=a.out, workers=a.workers)


if __name__ == "__main__":
    main()
