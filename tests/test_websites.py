from riagraph.websites import adv_websites, pick_website


def adv(*urls):
    return "\n".join(f" Address of Website/Account on Publicly Available Social Media Platform:   {u}" for u in urls)


JANUS = adv("https://www.rbadvisors.com", "https://www.linkedin.com/company/rba/",
            "https://bsky.app/profile/janus-henderson.bsky.social", "https://www.threads.com/@janus",
            "https://www.janushendersoncharitable.org/", "https://indices.janushenderson.com/",
            "https://www.janushenderson.com", "https://www.reddit.com/user/JanusHenderson/")


def test_adv_websites_drops_social_and_dupes():
    assert adv_websites(JANUS) == ["https://www.rbadvisors.com", "https://www.janushendersoncharitable.org/",
                                   "https://indices.janushenderson.com/", "https://www.janushenderson.com"]
    assert adv_websites("nothing") == []


def test_pick_prefers_domain_matching_firm_name():
    assert pick_website(JANUS, "JANUS HENDERSON INVESTORS") == "https://www.janushenderson.com"
    ptma = adv("https://www.texasclass.com/", "https://ptma.com/", "https://ncclass.com/")
    assert pick_website(ptma, "PTMA INVESTMENT ADVISORS") == "https://ptma.com/"
    # initials count: Richard Bernstein Advisors -> rbadvisors.com
    assert pick_website(adv("https://www.other.com", "https://www.rbadvisors.com"),
                        "RICHARD BERNSTEIN ADVISORS, LLC") == "https://www.rbadvisors.com"


def test_pick_tiebreak_least_extra_text_then_order():
    sky = adv("http://www.skyviewadv.com", "https://skyviewvpp.com/")
    assert pick_website(sky, "SKYVIEW INVESTMENT ADVISORS, LLC") == "http://www.skyviewadv.com"


def test_pick_falls_back_to_first():
    assert pick_website(adv("https://a-site.com", "https://b-site.com"), "ZEBRA LLC") == "https://a-site.com"
    assert pick_website(adv("https://a-site.com"), None) == "https://a-site.com"
    assert pick_website("nothing", "ACME") is None
    # generic words alone don't make a match
    assert pick_website(adv("https://x1.com", "https://bestwealthcapital.com"), "SMITH WEALTH CAPITAL") == \
        "https://x1.com"
