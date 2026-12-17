import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import brochure_themes as bt


def themes(text, firm=""):
    return bt.extract(text, firm)[0]


def test_affirmative_offers_tag():
    assert themes("We offer direct indexing through Parametric for taxable accounts.") == ["direct indexing"]
    assert themes("The Firm may implement tax-loss harvesting in client accounts.") == ["tax-loss harvesting"]
    assert themes("We may invest client accounts in digital assets such as bitcoin.") == ["crypto"]
    assert themes("We may write covered calls on positions in client accounts.") == ["options strategies"]
    assert themes("We construct model portfolios that we manage on a discretionary basis.") == ["model portfolios"]
    assert themes("We recommend separately managed accounts run by third-party managers.") == [
        "separately managed accounts"]
    assert themes("We incorporate ESG criteria when we construct portfolios for interested clients.") == ["esg"]
    assert themes("We may recommend private credit funds to qualified clients.") == ["private credit"]
    assert themes("We may recommend that clients invest in hedge funds.") == ["alternatives"]
    assert themes("We may recommend fixed and variable annuities.") == ["annuities"]


def test_planning_list_tags_each_service():
    t = themes("Our financial planning services include estate planning, tax planning and insurance planning.")
    assert t == ["estate planning", "insurance planning", "tax planning"]


def test_tax_preparation_and_retirement_plan_consulting():
    assert themes("We also prepare individual income tax returns for clients.") == ["tax preparation"]
    assert themes("We provide 3(21) fiduciary services to plan sponsors of 401(k) plans.") == ["401(k) consulting"]


def test_rollover_boilerplate_is_not_401k_consulting():
    assert themes("We may recommend that you roll over your 401(k) to an IRA that we manage.") == []


def test_negations_do_not_tag():
    for t in ["We do not invest in cryptocurrency.", "The firm does not recommend annuities.",
              "We never use options strategies.", "We do not provide tax preparation services.",
              "We do not offer direct indexing or tax-loss harvesting."]:
        assert themes(t) == [], t


def test_not_limited_to_is_not_a_negation():
    assert themes("Our services include, but are not limited to, estate planning.") == ["estate planning"]


def test_risk_disclosures_do_not_tag():
    for t in ["Cryptocurrency Risk. We note cryptocurrency is highly volatile and speculative.",
              "Investments in private equity funds that we may recommend are illiquid and involve risk.",
              "Options strategies we use carry the risk of loss."]:
        assert themes(t) == [], t


def test_tax_loss_harvesting_word_loss_is_not_a_risk_cue():
    assert themes("There is no additional fee when we perform tax-loss harvesting.") == ["tax-loss harvesting"]


def test_long_asset_class_lists_do_not_tag():
    t = ("We may advise on equities, bonds, private equity, hedge funds, real estate funds, options strategies and "
         "cryptocurrency.")
    assert themes(t) == []


def test_ownership_by_private_equity_is_not_a_theme():
    assert themes("The firm is owned by a private equity firm that acquired a stake in us.") == []


def test_real_estate_agent_is_not_real_estate_investing():
    assert themes("Our representatives are licensed real estate agents and we provide real estate services.") == []
    assert themes("We may recommend real estate investment trusts and real estate funds.") == [
        "real estate investments"]


def test_personal_trading_is_not_a_theme():
    assert themes("Access persons may trade cryptocurrency in their own accounts, and we monitor that.") == []


def test_needs_a_subject():
    # a third party's offering, no first-person / firm subject
    assert themes("Betterment may offer cryptocurrency trading.") == []
    # the firm's own short name counts as a subject
    assert themes("Smith Wealth recommends annuities when appropriate.", "SMITH WEALTH MANAGEMENT, LLC") == [
        "annuities"]


def test_niches_need_a_focus_cue():
    assert themes("We specialize in serving physicians and dentists.") == ["physicians"]
    assert themes("We focus on professional athletes and entertainers.") == ["athletes"]
    assert themes("Our clients are primarily business owners and their families.") == ["business owners"]
    assert themes("We serve individuals, physicians and trusts.") == []


def test_evidence_is_the_triggering_sentence():
    text = "Item 4. Advisory Business. We offer direct indexing to taxable clients. Other text follows here."
    tags, ev = bt.extract(text, "")
    assert tags == ["direct indexing"]
    assert ev["direct indexing"] == "We offer direct indexing to taxable clients."


def _write(path, rows):
    with gzip.open(path, "wt") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def test_run_writes_latest_and_firm_year(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src / "a.jsonl.gz", [
        {"crd": "9", "brochure_id": "1", "date": "2020-01-02", "firm_name": "X", "text": "We recommend annuities."},
        {"crd": "9", "brochure_id": "2", "date": "2024-03-01", "firm_name": "X",
         "text": "We offer estate planning."},
        {"crd": "9", "brochure_id": "3", "date": "2024-03-01", "firm_name": "X",
         "text": "We use model portfolios."},
        {"crd": "8", "brochure_id": "4", "date": "2024-03-01", "firm_name": "Y", "text": "Nothing to see."},
    ])
    out = bt.run(src_dir=src, out_dir=tmp_path / "out", workers=1)
    with gzip.open(out / "themes.csv.gz", "rt") as fh:
        latest = fh.read().splitlines()
    assert latest[0] == "crd,firm_name,year,date,brochures,themes,evidence"
    assert latest[1].startswith("8,Y,2024,2024-03-01,1,,")
    assert latest[2].startswith("9,X,2024,2024-03-01,2,estate planning;model portfolios,")
    assert "We use model portfolios." in latest[2]
    with gzip.open(out / "firm_year.csv.gz", "rt") as fh:
        fy = fh.read().splitlines()
    assert fy[0] == "crd,year,date,firm_name,brochures,themes"
    assert fy[1:] == ["8,2024,2024-03-01,Y,1,", "9,2020,2020-01-02,X,1,annuities",
                      "9,2024,2024-03-01,X,2,estate planning;model portfolios"]


def test_more_false_positive_shapes():
    for t in ["The Adviser may have incentives that could impact investment decisions, including fees.",
              "These factors are beyond the Adviser's control and could be exacerbated by cryptocurrencies.",
              "The private credit industry, and our activities, are affected by general economic conditions.",
              "Main Capital NL is the alternative investment fund manager of the funds we advise.",
              "The firm sources deals primarily through a network of bankers and entrepreneurs."]:
        assert themes(t) == [], t


def test_referrals_structures_and_disciplinary_text_do_not_tag():
    for t in ["The Firm has relationships with professionals who provide legal, tax preparation and insurance services.",
              "We recommend that you consult with a qualified tax professional before any tax planning strategy.",
              "We may refer clients to an estate planning attorney.",
              "Our employees are generally permitted to invest in real estate funds and hedge funds we advise.",
              "We use an alternative investment vehicle or blocker structure for certain investors.",
              "EBSA found that we violated ERISA by not notifying clients of the manager's allocation to crypto."]:
        assert themes(t) == [], t


def test_sentence_ends_after_closing_quote():
    text = 'Digital assets include "coins." We offer direct indexing to clients.'
    assert bt.extract(text)[1]["direct indexing"] == "We offer direct indexing to clients."


def test_service_bullet_lists_tag_planning_services():
    text = ("Item 4. Our financial planning services may include the following: \u2022 Tax Planning \u2022 Estate "
            "Planning: advance planning for incapacity \u2022 Risk Management and Insurance Planning: evaluating risk "
            "\u2022 Tax return preparation")
    assert themes(text) == ["estate planning", "insurance planning", "tax planning", "tax preparation"]
    t = "This planning engagement will include one or more of the following areas: Tax Planning, and Estate Planning."
    assert themes(t) == ["estate planning", "tax planning"]


def test_service_lists_after_a_negation_do_not_tag():
    text = "The following services are not provided by the firm: \u2022 Tax preparation \u2022 Estate planning"
    assert themes(text) == []
    assert themes("Trusts were established for family estate planning purposes.") == []


def test_service_false_positive_shapes():
    for t in ["Reviews may be triggered by contributions and withdrawals, year-end tax planning, market events.",
              "CFP Board's financial planning subject areas include insurance planning and estate planning.",
              "We may recommend that you engage the services of certain third-party service providers, including "
              "attorneys for tax planning or estate planning."]:
        assert themes(t) == [], t


def test_designation_text_future_plans_and_referral_contacts_do_not_tag():
    for t in ["CFS candidates must complete a program on mutual funds, REITs and taxation that we sponsor.",
              "We may provide you with contact information for attorneys who specialize in estate planning.",
              "Investors include our employees and their related estate planning vehicles.",
              "We may in the future establish separately managed accounts for large investors."]:
        assert themes(t) == [], t


def test_evidence_has_emails_and_phones_removed():
    tags, ev = bt.extract("We offer direct indexing to clients; ask jane.doe@gmail.com or bo@acmecap, or call (303) 555-1234.")
    assert tags == ["direct indexing"]
    assert "@" not in ev["direct indexing"] and "555-1234" not in ev["direct indexing"]
    assert "[removed]" in ev["direct indexing"]
