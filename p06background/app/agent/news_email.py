"""NEW in P6 step 4: the news email.

After the news job has judged its stories, the ones that really are about cybersecurity go out in
ONE plain-text email, to ONE address. The rules, all decided here in code (never by the model):
  - the address comes from the server's settings (SSM Parameter Store), never from the caller or
    the repo; SES (in sandbox mode) also refuses any address that hasn't been verified;
  - a story is emailed at most once: an all-or-nothing write marks it in the watcher's table, and a
    story the watcher never recorded can't be emailed at all (so a hand-made request can't add one);
  - at most MAX_EMAILS_PER_DAY emails a day (UTC), counted in the same table;
  - plain text only: no HTML, so nothing in it can hide a link or load an image;
  - every link in the email comes from this file or is the BBC article's address rebuilt by
    news.py; the model's text has had every link and long number taken out (news.no_links).
"""

import logging
import os
import re
import time

import boto3
from botocore.config import Config

log = logging.getLogger("news")

REGION = os.environ.get("AWS_REGION", "us-east-1")
EMAIL_PARAMETER = os.environ.get("NEWS_EMAIL_PARAMETER")  # SSM parameter holding the one address
SEEN_TABLE = os.environ.get("SEEN_TABLE")  # the watcher's table of stories
MAX_EMAILS_PER_DAY = 3
KEEP_DAYS = 30
AWS_CALLS = Config(connect_timeout=5, read_timeout=30, retries={"total_max_attempts": 3})
# Sending: one try only. A retry after a lost answer could send the same email again.
SEND_ONCE = Config(connect_timeout=5, read_timeout=30, retries={"total_max_attempts": 1})
EMAIL = re.compile(r"[^@\s]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")
ARTICLE = re.compile(r"https://www\.bbc\.co\.uk/news/articles/[a-z0-9]{8,20}")

# Trusted help, chosen by us: the only links in the email besides the BBC articles
HELP_LINKS = [
    ("Check if your email address was in a data breach", "https://haveibeenpwned.com"),
    ("UK government advice on staying secure online (NCSC)", "https://www.ncsc.gov.uk/cyberaware/home"),
]


def recipient() -> str:
    """The one address, from the server's settings. Missing or odd: refuse (fail closed)."""
    if not EMAIL_PARAMETER:
        raise RuntimeError("NEWS_EMAIL_PARAMETER is not set")
    value = boto3.client("ssm", region_name=REGION, config=AWS_CALLS).get_parameter(
        Name=EMAIL_PARAMETER)["Parameter"]["Value"].strip()
    if not EMAIL.fullmatch(value):
        raise RuntimeError("the news email setting is not a plain email address")
    return value


def claim(table, story_id: str, now: float) -> bool:
    """Mark the story as emailed. True only the first time, and only for a story the watcher
    recorded (the row must exist)."""
    try:
        table.update_item(
            Key={"id": story_id}, UpdateExpression="SET emailed_at = :now",
            ConditionExpression="attribute_exists(id) AND attribute_not_exists(emailed_at)",
            ExpressionAttributeValues={":now": int(now)})
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def release(table, story_ids: list[str]) -> None:
    """Undo claim() when the email didn't go, so a later try may send it."""
    for story_id in story_ids:
        table.update_item(Key={"id": story_id}, UpdateExpression="REMOVE emailed_at")


def take_quota(table, now: float, n: int = 1) -> bool:
    """Count one email for today (UTC). False if today's MAX_EMAILS_PER_DAY are used. n=-1 gives one back."""
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    kwargs = {}
    if n > 0:
        kwargs = {"ConditionExpression": "attribute_not_exists(used) OR used < :max"}
    try:
        table.update_item(
            Key={"id": f"email#{day}"}, UpdateExpression="ADD used :n SET expires_at = :exp",
            ExpressionAttributeValues={":n": n, ":exp": int(now) + KEEP_DAYS * 86400,
                                       **({":max": MAX_EMAILS_PER_DAY} if n > 0 else {})},
            **kwargs)
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def compose(stories: list[dict]) -> tuple[str, str]:
    """(subject, body) in plain text. Every field was cleaned in news.py (no line breaks, no links)."""
    def headline(story):
        return re.sub(r"\s*-\s*BBC News$", "", story["headline"]).strip()[:150] or "A BBC cybersecurity story"

    if len(stories) == 1:
        subject = f"Cyber news: {headline(stories[0])}"
    else:
        subject = f"Cyber news: {len(stories)} new stories from the BBC"
    parts = ["New cybersecurity news from the BBC, picked and summarised by your news agent.", ""]
    for number, story in enumerate(stories, 1):
        if not ARTICLE.fullmatch(story["address"]):  # news.py rebuilt it; check again before we send it
            raise ValueError("a story without a BBC article address")
        parts += [f"{number}. {headline(story)}", "", story["summary"], ""]
        if story["what_to_do"]:
            parts += [f"What to do: {story['what_to_do']}", ""]
        if story["affects_you"]:
            parts += [f"Does this affect you? {story['affects_you']}", ""]
        parts += [f"Read it on the BBC: {story['address']}", "", ""]
    parts += ["Trusted help (these links come from the agent's code, never from the AI):"]
    parts += [f"- {text}: {url}" for text, url in HELP_LINKS]
    parts += ["", "The summaries were written by an AI and can be wrong: check the BBC article before acting.",
              f"You get at most {MAX_EMAILS_PER_DAY} of these emails a day.",
              "Sent by AgentCore Lab, P6 (the news watcher)."]
    return subject[:200], "\n".join(parts)


def send_news(results: list[dict], now: float | None = None) -> str:
    """Email the cybersecurity stories among the results. Returns what happened, for the log."""
    now = time.time() if now is None else now
    cyber = [r for r in results if r.get("status") == "judged" and r.get("is_cyber") is True]
    if not cyber:
        return "nothing to send"
    address = recipient()
    if not SEEN_TABLE:
        raise RuntimeError("SEEN_TABLE is not set")
    table = boto3.resource("dynamodb", region_name=REGION, config=AWS_CALLS).Table(SEEN_TABLE)
    claimed, quota_taken = [], False
    try:
        for story in cyber:
            if claim(table, story["id"], now):
                claimed.append(story)
        if not claimed:
            return "already sent"
        if not take_quota(table, now):
            release(table, [r["id"] for r in claimed])
            skipped, claimed = claimed, []
            return f"daily limit reached ({MAX_EMAILS_PER_DAY} emails): {len_stories(skipped)} not sent"
        quota_taken = True
        subject, body = compose(claimed)
    except Exception:  # nothing was sent: undo what we can, then let the job count the problem
        undo(table, claimed, now, quota_taken)
        raise
    try:
        boto3.client("sesv2", region_name=REGION, config=SEND_ONCE).send_email(
            FromEmailAddress=address, Destination={"ToAddresses": [address]},
            Content={"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                                "Body": {"Text": {"Data": body, "Charset": "UTF-8"}}}})
    except Exception as error:
        if refused(error):  # SES clearly said no: nothing went, so a later try may send it
            undo(table, claimed, now, quota_taken)
        # Otherwise (a timeout, a lost connection) the email may have gone: keep the marks, so it is
        # never sent twice. Either way the job counts a problem and the alarm tells the owner.
        raise
    mine = claimed
    return f"sent {len(mine)} {'story' if len(mine) == 1 else 'stories'}"


def len_stories(stories: list[dict]) -> str:
    return f"{len(stories)} {'story' if len(stories) == 1 else 'stories'}"


def refused(error: Exception) -> bool:
    """True if SES answered with a clear "no" (so nothing was sent), not a timeout or lost answer."""
    return bool(getattr(error, "response", {}).get("Error", {}).get("Code"))


def undo(table, claimed: list[dict], now: float, quota_taken: bool) -> None:
    """Best effort: release the stories and give back the day's count, so a later try may send them."""
    try:
        release(table, [r["id"] for r in claimed])
        if quota_taken:
            take_quota(table, now, -1)
    except Exception as error:
        log.warning("couldn't undo the email marks: %s", type(error).__name__)
