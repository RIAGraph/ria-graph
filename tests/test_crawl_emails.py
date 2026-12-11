import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import crawl_emails as ce


def test_extract_emails_plain_mailto_and_obfuscated():
    html = """
    <p>Email jane.doe@acmewealth.com today</p>
    <a href="mailto:Info@AcmeWealth.com?subject=Hi">Contact</a>
    <span>bob [at] acmewealth [dot] com</span>
    <img src="logo@2x.png"> <script>sentry: abc123@o12345.ingest.sentry.io</script>
    <p>user@example.com</p>
    """
    assert ce.extract_emails(html) == {"jane.doe@acmewealth.com", "info@acmewealth.com", "bob@acmewealth.com"}


def test_extract_emails_cloudflare_protected():
    # "a@b.co" encoded with key 0x42
    key = 0x42
    enc = f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in "a@b.co")
    html = f'<a href="/cdn-cgi/l/email-protection" data-cfemail="{enc}">[email&#160;protected]</a>'
    assert ce.extract_emails(html) == {"a@b.co"}


def test_classify_email():
    assert ce.classify_email("info@acme.com", "acme.com") == ("generic", True)
    assert ce.classify_email("jane.doe@acme.com", "www.acme.com") == ("personal", True)
    assert ce.classify_email("jane@gmail.com", "acme.com") == ("personal", False)


def test_pick_contact_links_same_site_ranked_and_capped():
    base = "https://www.acme.com/"
    hrefs = [
        "https://www.acme.com/blog/post-1", "/contact-us", "https://www.acme.com/meet-our-team",
        "https://linkedin.com/in/jane", "mailto:x@acme.com", "/about", "/our-team/jane-doe",
        "https://other.com/contact", "/leadership", "/staff", "/people", "/contact-us#form",
    ]
    links = ce.pick_contact_links(base, hrefs, limit=5)
    assert links[0] == "https://www.acme.com/contact-us"
    assert len(links) == 5
    assert all(link.startswith("https://www.acme.com/") for link in links)
    assert "https://www.acme.com/blog/post-1" not in links


def test_linkedin_links():
    hrefs = ["https://www.linkedin.com/in/dirk/", "https://www.linkedin.com/company/acme", "/about"]
    assert ce.linkedin_links(hrefs) == {"https://www.linkedin.com/in/dirk", "https://www.linkedin.com/company/acme"}


def test_website_from_email_skips_free_providers():
    assert ce.website_from_email("JIM@GWEVANS.COM") == "http://gwevans.com"
    assert ce.website_from_email("bob@gmail.com") == ""
    assert ce.website_from_email("") == ""


def test_build_targets_dedupes_domains(tmp_path):
    (tmp_path / "firms.csv").write_text(
        "crd,name,website\n1,Acme,http://www.acme.com\n2,Acme Dup,https://acme.com\n3,NoSite,\n")
    (tmp_path / "agencies.csv").write_text(
        "npn,name,email,imo_tier\n9,Big IMO,ops@bigimo.com,likely\n8,Shop,a@gmail.com,likely\n7,Small,x@small.com,\n")
    targets = ce.build_targets(tmp_path)
    assert [(t["domain"], t["entity_type"], t["entity_id"]) for t in targets] == [
        ("acme.com", "firm", "1"), ("bigimo.com", "agency", "9")]


def test_is_person_name():
    assert ce.is_person_name("Jane A. Doe, CFP®")
    assert ce.is_person_name("DIRK D. RABENOLD")
    assert ce.is_person_name("Mary-Kate O'Brien")
    assert not ce.is_person_name("Our Services")
    assert not ce.is_person_name("Contact Us Today For A Free Consultation")
    assert not ce.is_person_name("Wealth Management")


def test_extract_people_name_then_title():
    text = "\n".join([
        "Meet Our Team", "Jane A. Doe, CFP®", "Founder & Wealth Advisor", "jane@acme.com",
        "Bob Smith", "Director of Advisor Recruiting", "Our Services", "Retirement Planning",
        "Carla Reyes", "Marketing Coordinator",
    ])
    people = ce.extract_people(text)
    assert [(p["name"], p["title"], p["role"]) for p in people] == [
        ("Jane A. Doe", "Founder & Wealth Advisor", "leadership"),
        ("Bob Smith", "Director of Advisor Recruiting", "recruiter"),
        ("Carla Reyes", "Marketing Coordinator", "marketing"),
    ]
    assert people[0]["credentials"] == "CFP®"


def test_role_category():
    assert ce.role_category("Senior Financial Advisor") == "advisor"
    assert ce.role_category("VP, Business Development & Recruiting") == "recruiter"
    assert ce.role_category("Chief Compliance Officer") == "compliance"
    assert ce.role_category("Client Service Associate") == "operations"
    assert ce.role_category("Managing Partner") == "leadership"


def test_match_email_to_person():
    emails = {"jdoe@acme.com", "bob.smith@acme.com", "info@acme.com", "carla@acme.com"}
    assert ce.match_email("Jane A. Doe", emails) == "jdoe@acme.com"
    assert ce.match_email("Bob Smith", emails) == "bob.smith@acme.com"
    assert ce.match_email("Carla Reyes", emails) == "carla@acme.com"
    assert ce.match_email("Zed Nobody", emails) == ""


def test_extract_emails_is_fast_on_huge_encoded_blobs():
    import random
    import string
    import time
    random.seed(0)
    blob = "".join(random.choice(string.ascii_letters + string.digits + "+/") for _ in range(2_000_000))
    page = f'<img src="data:image/png;base64,{blob}"> <a href="mailto:jane@acme.com">x</a> a@b.{blob[:500]}'
    t = time.time()
    found = ce.extract_emails(page)
    assert time.time() - t < 2
    assert "jane@acme.com" in found


def test_extract_emails_is_fast_on_long_whitespace_runs():
    # epwealth.com froze the whole crawl for ~3 h: huge whitespace runs + an unbounded \s* regex
    import time
    page = ("<div>" + " " * 200_000 + "</div>") * 5 + '<a href="mailto:jane@acme.com">x</a> bob [at] acme [dot] com'
    t = time.time()
    found = ce.extract_emails(page)
    assert time.time() - t < 2
    assert found == {"jane@acme.com", "bob@acme.com"}


def test_load_targets_csv_dedupes_and_normalizes(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("domain,url,entity_type,entity_id,entity_name\n"
                 "www.diamond-consultants.com,https://www.diamond-consultants.com,recruiting_firm,d,Diamond\n"
                 "diamond-consultants.com,https://diamond-consultants.com/team,recruiting_firm,d2,Dup\n"
                 "cross-search.com,https://cross-search.com,recruiting_firm,c,Cross-Search\n")
    t = ce.load_targets_csv(p)
    assert [(x["domain"], x["entity_name"]) for x in t] == [("diamond-consultants.com", "Diamond"),
                                                            ("cross-search.com", "Cross-Search")]
