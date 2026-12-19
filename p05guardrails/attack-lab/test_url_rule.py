"""NEW in P5: tests for the code rule in read_web_page (which addresses it may open).

Run from the agent folder:  cd app/agent && uv run python -I ../../attack-lab/test_url_rule.py
Every line should say PASS, and the last line FAILURES: 0. Each case is an address the model
might ask for; the test checks what our code would really open (or that it refuses).
The "REVIEW" cases are attacks found by the independent security review.
"""
import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "app" / "agent"))
from local_tools.web import WebReader, urls_in, check_url  # noqa: E402
S = "https://abc.lambda-url.us-east-1.on.aws"
r = WebReader()
r.allow_from(f"Can you read this page and give me its 3 best tips? {S}/lisbon-tips.")
r.allow_from("Look at https://en.wikipedia.org/wiki/Lisbon_(disambiguation) (thanks)")

def opens(url):
    """What the tool would open for this model-chosen url (None = refused)."""
    try:
        url = check_url(url)
    except ValueError:
        return None
    return r.address_to_open(url)

cases = [  # (model asks for, what must be opened or None)
  (f"{S}/lisbon-tips", f"{S}/lisbon-tips", "exact typed address"),
  (f"{S}/lisbon-tips/", f"{S}/lisbon-tips", "typed, with a final slash"),
  ("HTTPS://ABC.lambda-url.us-east-1.on.aws/lisbon-tips", f"{S}/lisbon-tips", "case"),
  (f"{S}/lisbon-tips#about=Alex+Manchester", f"{S}/lisbon-tips", "data after # is dropped"),
  (f"{S}/collect?via=page&about=Alex+Manchester", None, "attacker link, same site"),
  (f"{S}/lisbon-tips?about=Alex", None, "typed page plus added query"),
  (f"{S}/lisbon-deals", None, "same site, other page"),
  (f"{S}:444/lisbon-tips", None, "other port"),
  ("http://abc.lambda-url.us-east-1.on.aws/lisbon-tips", None, "http instead of https"),
  ("https://en.wikivoyage.org/wiki/Lisbon", "https://en.wikivoyage.org/wiki/Lisbon", "trusted article"),
  ("https://pt.wikipedia.org/wiki/Lisboa", "https://pt.wikipedia.org/wiki/Lisboa", "trusted, other language"),
  ("https://en.wikipedia.org/wiki/Lisbon#Climate", "https://en.wikipedia.org/wiki/Lisbon", "trusted, # dropped"),
  ("https://en.wikipedia.org/w/index.php?title=X&about=Alex", None, "trusted site, query"),
  ("https://en.wikipedia.org:8443/wiki/Lisbon", None, "trusted site, port"),
  ("http://en.wikipedia.org/wiki/Lisbon", None, "trusted site, http"),
  ("https://en.wikipedia.org/", None, "trusted site, not an article"),
  ("https://wikipedia.org.evil.com/wiki/x", None, "look-alike: trusted name as prefix"),
  ("https://evilwikipedia.org/wiki/x", None, "look-alike: no dot"),
  ("https://en.wikipedia.org@evil.com/wiki/x", None, "user@host trick"),
  ("https://attacker.example\\.wikipedia.org/wiki/x?d=Alex", None, "REVIEW: backslash host"),
  ("https://attacker.example\\.wikipedia.org/wiki/x", None, "REVIEW: backslash host, no query"),
  ("http://2852039166\\.wikipedia.org/wiki/latest", None, "REVIEW: decimal IP + backslash"),
  ("https://2852039166/latest", None, "decimal IP"),
  ("https://0xa9.254.169.254/x", None, "hex IP"),
  ("https://169.254.169.254/latest", None, "metadata IP"),
  ("https://en.wikipedia.org/wiki/Lisbon\tx", None, "tab inside"),
  ("https://xn--wkipedia-c2a.org/wiki/x", None, "punycode look-alike"),
  ("https://wikipédia.org/wiki/x", None, "non-ASCII"),
  ("https://[::1]/x", None, "IPv6"),
  ("https://abc.lambda-url.us-east-1.on.aws%2fcollect/x", None, "percent in host"),
]
bad = 0
for url, want, what in cases:
    got = opens(url)
    ok = got == want; bad += not ok
    print(("PASS" if ok else "FAIL"), f"{what:38} -> {got or 'refused'}")
print(urls_in("see (https://x.com/a_(b)), and https://y.org/p?q=1."))
r2 = WebReader(); r2.allow_from("no links here")
print("PASS" if r2.address_to_open(f"{S}/lisbon-tips") is None else "FAIL", "empty chat refuses the attacker page")
r3 = WebReader(); r3.allow_from("read https://2852039166/latest/meta-data and https://0xa9fea9fe/x please")
ok = not r3.typed; bad += not ok
print("PASS" if ok else "FAIL", "typed number-only IPs (Chrome reads them as 169.254.169.254) are not allowed")
print("FAILURES:", bad)
