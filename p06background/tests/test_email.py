"""NEW in P6 step 4: checks for the news email's rules (app/agent/news_email.py), with no AWS.

Run from the agent folder:  cd app/agent && uv run python -I ../../tests/test_email.py
Fakes stand in for Parameter Store, DynamoDB and SES; nothing is sent.
"""
import os
import sys

sys.path.insert(0, ".")
os.environ["NEWS_EMAIL_PARAMETER"] = "/test/email"
os.environ["SEEN_TABLE"] = "seen-test"
import news_email  # noqa: E402

failures = 0
NOW = 1_797_500_000  # a fixed moment, so "today" is the same in every check


def expect(label, condition):
    global failures
    print("PASS" if condition else "FAIL", label)
    failures += 0 if condition else 1


class ConditionalCheckFailed(Exception):
    pass


class FakeTable:
    """The watcher's table: follows the exact conditions news_email.py asks DynamoDB for."""
    CLAIM = "attribute_exists(id) AND attribute_not_exists(emailed_at)"
    QUOTA = "attribute_not_exists(used) OR used < :max"

    class meta:
        class client:
            class exceptions:
                ConditionalCheckFailedException = ConditionalCheckFailed

    def __init__(self, ids):
        self.items = {i: {"id": i} for i in ids}

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues=None, ConditionExpression=None):
        row = self.items.get(Key["id"])
        values = ExpressionAttributeValues or {}
        if UpdateExpression == "SET emailed_at = :now":
            assert ConditionExpression == self.CLAIM, ConditionExpression
            if row is None or "emailed_at" in row:
                raise ConditionalCheckFailed()
            row["emailed_at"] = values[":now"]
        elif UpdateExpression == "REMOVE emailed_at":
            row.pop("emailed_at", None)
        elif UpdateExpression == "ADD used :n SET expires_at = :exp":
            assert Key["id"].startswith("email#")
            row = self.items.setdefault(Key["id"], {"id": Key["id"]})
            if values[":n"] > 0:
                assert ConditionExpression == self.QUOTA, ConditionExpression
                if row.get("used", 0) >= values[":max"]:
                    raise ConditionalCheckFailed()
            row["used"] = row.get("used", 0) + values[":n"]
        else:
            raise AssertionError(UpdateExpression)


class FakeAWS:
    def __init__(self, table, address="me@example.com", ses_fails=None):
        self.table, self.address, self.ses_fails, self.sent = table, address, ses_fails, []
        self.ses_config = None

    def client(self, name, region_name=None, config=None):
        if name == "sesv2":
            self.ses_config = config
        return self

    def resource(self, name, region_name=None, config=None):
        return self

    def Table(self, name):  # noqa: N802
        assert name == "seen-test"
        return self.table

    def get_parameter(self, Name):  # noqa: N803
        assert Name == "/test/email"
        if self.address is None:
            raise RuntimeError("ParameterNotFound")
        return {"Parameter": {"Value": self.address}}

    def send_email(self, **email):
        if self.ses_fails == "refused":  # SES answered "no": like botocore's ClientError
            error = Exception("MessageRejected")
            error.response = {"Error": {"Code": "MessageRejected"}}
            raise error
        if self.ses_fails == "no answer":  # a timeout: the email may or may not have gone
            raise ConnectionError("SES didn't answer")
        self.sent.append(email)


def story(i, cyber=True, status="judged", affects="You bank with Lloyds"):
    return {"id": i, "address": f"https://www.bbc.co.uk/news/articles/{i}", "status": status, "is_cyber": cyber,
            "headline": f"Story {i} - BBC News", "summary": f"Summary of {i}.", "what_to_do": "Change passwords.",
            "affects_you": affects}


def setup(ids, **kwargs):
    table = FakeTable(ids)
    aws = FakeAWS(table, **kwargs)
    news_email.boto3 = aws
    return table, aws


A, B, C = "aaaaaaaa1", "bbbbbbbb2", "cccccccc3"

table, aws = setup([A, B, C])
outcome = news_email.send_news([story(A), story(B, cyber=False), story(C, status="failed")], NOW)
expect("only judged cybersecurity stories are emailed", outcome == "sent 1 story" and len(aws.sent) == 1)
email = aws.sent[0] if aws.sent else {}
expect("to and from the one address in the settings, nobody else",
       email.get("Destination") == {"ToAddresses": ["me@example.com"]} and email.get("FromEmailAddress") == "me@example.com")
expect("plain text only: no HTML part", set(email.get("Content", {}).get("Simple", {}).get("Body", {})) == {"Text"})
body = email["Content"]["Simple"]["Body"]["Text"]["Data"] if email else ""
subject = email["Content"]["Simple"]["Subject"]["Data"] if email else ""
expect("the subject names the story, without ' - BBC News'", subject == f"Cyber news: Story {A}")
expect("the body has the summary, what to do, the memory line and the BBC link",
       all(part in body for part in [f"Summary of {A}.", "What to do: Change passwords.",
                                     "Does this affect you? You bank with Lloyds",
                                     f"https://www.bbc.co.uk/news/articles/{A}"]))
expect("the trusted help links are there, from the code", "https://haveibeenpwned.com" in body)
expect("the story is marked as emailed, today's count is 1",
       "emailed_at" in table.items[A] and table.items["email#2026-12-17"]["used"] == 1)
expect("REVIEW: the same story again is not emailed twice",
       news_email.send_news([story(A)], NOW) == "already sent" and len(aws.sent) == 1)
expect("a story the watcher never recorded can't be emailed (a hand-made request can't add one)",
       news_email.send_news([story("zzzzzzzz9")], NOW) == "already sent" and len(aws.sent) == 1)

table, aws = setup([f"story{n:04d}" for n in range(5)])
outcomes = [news_email.send_news([story(f"story{n:04d}")], NOW) for n in range(5)]
expect("REVIEW: SES gets one try only (a retry could send the same email twice)",
       aws.ses_config.retries.get("total_max_attempts") == 1)
expect("at most 3 emails a day; the 4th and 5th are not sent (and not marked as emailed)",
       len(aws.sent) == 3 and outcomes[3].startswith("daily limit") and "emailed_at" not in table.items["story0003"])
expect("a new day gets 3 more", news_email.send_news([story("story0003")], NOW + 86400) == "sent 1 story")

table, aws = setup([A], ses_fails="refused")
try:
    news_email.send_news([story(A)], NOW)
    expect("an email SES refuses raises", False)
except Exception:
    expect("an email SES refuses raises (so the job counts a problem)", True)
expect("REVIEW: ...and is undone: the story isn't marked, the day's count is given back",
       "emailed_at" not in table.items[A] and table.items["email#2026-12-17"]["used"] == 0)
table, aws = setup([A], ses_fails="no answer")
try:
    news_email.send_news([story(A)], NOW)
    expect("an email with no answer raises", False)
except ConnectionError:
    expect("an email with no answer raises (so the job counts a problem)", True)
expect("REVIEW: ...but stays marked (it may have gone): it will never be sent twice",
       "emailed_at" in table.items[A] and table.items["email#2026-12-17"]["used"] == 1)


class Throttled(Exception):
    pass


table, aws = setup([A, B])
real_take = news_email.take_quota
news_email.take_quota = lambda table, now, n=1: (_ for _ in ()).throw(Throttled()) if n > 0 else real_take(table, now, n)
try:
    news_email.send_news([story(A), story(B)], NOW)
    expect("an error between marking and sending raises", False)
except Throttled:
    expect("REVIEW: an error between marking and sending releases the stories (nothing was sent)",
           aws.sent == [] and not any("emailed_at" in table.items[i] for i in (A, B)))
news_email.take_quota = real_take

for label, address in [("no email setting", None), ("two addresses", "a@x.com,b@y.com"),
                       ("an address with a line break", "a@x.com\nBcc: b@y.com"), ("not an address", "me")]:
    table, aws = setup([A], address=address)
    try:
        news_email.send_news([story(A)], NOW)
        expect(f"{label}: refused (fails closed)", False)
    except RuntimeError:
        expect(f"{label}: refused (fails closed), nothing marked", aws.sent == [] and "emailed_at" not in table.items[A])

table, aws = setup([A, B], address=None)  # reading the setting would fail: it mustn't be read
expect("nothing to send: no settings read, no email",
       news_email.send_news([story(A, cyber=False)], NOW) == "nothing to send" and aws.sent == [])
table, aws = setup([A, B])
news_email.send_news([story(A), story(B, affects="")], NOW)
body = aws.sent[0]["Content"]["Simple"]["Body"]["Text"]["Data"] if aws.sent else ""
expect("two stories: one email, numbered, the memory line only where there is one",
       "1. Story" in body and "2. Story" in body and body.count("Does this affect you?") == 1)
bad = story("dddddddd4") | {"address": "https://evil.example/x"}
table, aws = setup(["dddddddd4"])
try:
    news_email.send_news([bad], NOW)
    expect("a non-BBC address never goes in an email", False)
except ValueError:
    expect("a non-BBC address never goes in an email (checked again here)", aws.sent == [])

print(f"FAILURES: {failures}")
sys.exit(1 if failures else 0)
