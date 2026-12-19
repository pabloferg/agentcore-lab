"""NEW in P6: the news watcher. EventBridge Scheduler runs it every hour.

It does the cheap part of the job, with no model:
  1. read the BBC Technology feed (RSS: a list of stories as XML), from one fixed address;
  2. keep real BBC news articles published in the last day;
  3. skip stories it has already seen (a DynamoDB table remembers them for 30 days);
  4. keep the ones whose headline or summary mentions a cybersecurity word.

Only those "candidates" are worth waking the agent for: they go to the background news job (its own
Runtime, app/agent/news.py), which reads each article and decides. A story counts as handled only
once the news job has accepted it; until then it's "pending", and a later run tries it again.

Everything in the feed is untrusted text from outside: it's cleaned (no invisible characters, no
< or >), cut to a short length and logged as data, and the only addresses kept are BBC article
addresses rebuilt by us (nothing after "?"). Caps keep a strange or tampered feed from waking the
agent too often: at most 5 new stories per run and 10 per day. The independent security review
shaped most of these rules (see tests/test_watcher.py, cases marked REVIEW).
"""

import json
import logging
import os
import re
import time
import unicodedata
import uuid
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import boto3
from botocore.config import Config

log = logging.getLogger()
log.setLevel(logging.INFO)

FEED_URL = "https://feeds.bbci.co.uk/news/technology/rss.xml"
MAX_FEED_BYTES = 1_000_000  # the real feed is about 15 KB; refuse anything far bigger
FETCH_SECONDS = 15  # the whole download, not each read
MAX_ITEMS = 100  # the real feed has about 20
MAX_AGE_HOURS = 24  # older stories are ignored, so the very first run doesn't send last week's news
MAX_PER_RUN = 5  # new stories handed on per run...
MAX_PER_DAY = 10  # ...and per day (UTC), however many the feed holds
RETRY_AFTER = 30 * 60  # a story still "pending" this long after it was claimed can be tried again
SEEN_DAYS = 30  # how long the table remembers a story
MAX_TEXT = 300  # characters kept from a headline or a summary
KEYWORDS = (
    "cyber", "hack", "breach", "ransom", "malware", "phish", "scam", "data leak", "leaked",
    "spyware", "password", "vulnerab", "exploit", "ddos", "stolen data", "fraud",
)
# A BBC news article: https://www.bbc.co.uk/news/articles/<letters and digits>, on .co.uk or .com
ARTICLE = re.compile(r"^https://www\.bbc\.(?:co\.uk|com)/news/articles/([a-z0-9]{8,20})(?:[?#].*)?$")


def article_address(link: str) -> str | None:
    """Our own copy of a BBC article address, or None for anything else (audio, video, other sites)."""
    match = ARTICLE.match(link.strip())
    return f"https://www.bbc.co.uk/news/articles/{match.group(1)}" if match else None


# Unicode categories with no visible letter: format marks (zero-width, right-to-left overrides, the
# invisible "tag" letters that can hide instructions for a model), private use, broken and unassigned.
INVISIBLE = {"Cf", "Co", "Cs", "Cn"}


def clean(text: str | None) -> str:
    """Feed text as plain, short, single-line data: no invisible characters, no < or >."""
    text = "".join(c for c in text or "" if unicodedata.category(c) not in INVISIBLE and c not in "<>")
    return re.sub(r"\s+", " ", text).strip()[:MAX_TEXT]


def parse_feed(data: bytes) -> list[dict]:
    """The feed's stories that are BBC articles: id, headline, summary, address, published (epoch s).

    ElementTree doesn't fetch outside files named in the XML, and Python's XML parser (expat 2.4+)
    stops "billion laughs" tricks, so reading an untrusted feed this way is safe.
    """
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        # RSS never needs these; they are how XML attacks start. Refuse, whatever the parser version.
        raise ValueError("feed declares a DOCTYPE or an entity: refused")
    stories, ids = [], set()
    for item in ET.fromstring(data).findall("./channel/item")[:MAX_ITEMS]:
        address = article_address(item.findtext("link") or "")
        try:
            when = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:  # a date with no time zone: read it as UTC, not as the machine's zone
            when = when.replace(tzinfo=timezone.utc)
        published = when.timestamp()
        if address and address not in ids:
            ids.add(address)
            stories.append({
                "id": address.rsplit("/", 1)[1],
                "headline": clean(item.findtext("title")),
                "summary": clean(item.findtext("description")),
                "address": address,
                "published": int(published),
            })
    return stories


def is_candidate(story: dict, now: float) -> bool:
    """From the last day (not the future), and mentions a cybersecurity word. Crude on purpose: the
    agent decides for real."""
    text = f"{story['headline']} {story['summary']}".lower()
    recent = now - MAX_AGE_HOURS * 3600 <= story["published"] <= now + 3600
    return recent and any(word in text for word in KEYWORDS)


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect could lead anywhere, even to plain http where text can be changed on the way."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError(f"the feed redirected ({code}): refused")


def fetch_feed(url: str = FEED_URL, seconds: float = FETCH_SECONDS) -> bytes:
    """The feed's bytes: no redirects, at most MAX_FEED_BYTES, within `seconds` in total."""
    deadline = time.monotonic() + seconds
    opener = urllib.request.build_opener(NoRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": "agentcore-lab news watcher"})
    data = b""
    with opener.open(request, timeout=10) as response:
        while chunk := response.read1(64 * 1024):  # what has arrived so far, so the deadline is checked often
            data += chunk
            if len(data) > MAX_FEED_BYTES:
                raise ValueError(f"feed larger than {MAX_FEED_BYTES} bytes: refused")
            if time.monotonic() > deadline:
                raise TimeoutError(f"feed took longer than {seconds} s: refused")
    return data


def claim(table, story: dict, now: float) -> bool:
    """Record the story as "pending". True if it's new, or still pending from a handover that
    failed over RETRY_AFTER ago. The write is all-or-nothing, so two runs can't both claim it."""
    try:
        table.put_item(
            Item={"id": story["id"], "headline": story["headline"], "status": "pending",
                  "claimed_at": int(now), "expires_at": int(now) + SEEN_DAYS * 86400},
            # Review (step 4): never re-claim a story the news job has already emailed (put_item
            # replaces the whole row, so it would wipe emailed_at and allow a second email).
            ConditionExpression="attribute_not_exists(id) OR "
                                "(#s = :pending AND claimed_at < :stale AND attribute_not_exists(emailed_at))",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":pending": "pending", ":stale": int(now) - RETRY_AFTER},
        )
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def mark_sent(table, stories: list[dict]) -> None:
    """The news job accepted these: they're done, whatever happens next."""
    for story in stories:
        table.update_item(Key={"id": story["id"]}, UpdateExpression="SET #s = :sent",
                          ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":sent": "sent"})


def report_problem() -> None:
    """Count a failed handover in CloudWatch; an alarm emails the owner (step 4, cdk-stack.ts)."""
    try:
        boto3.client("cloudwatch").put_metric_data(
            Namespace="AgentCoreLab/P6News", MetricData=[{"MetricName": "Problems", "Value": 1, "Unit": "Count"}])
    except Exception as error:  # the log line still says what went wrong
        log.warning("couldn't count the problem: %s", type(error).__name__)


def hand_over(stories: list[dict]) -> int:
    """Start the background news job with these stories; returns how many it accepted.

    Only the address and headline go: the job reads the article itself, from the BBC."""
    arn = os.environ.get("NEWS_RUNTIME_ARN")
    if not arn:
        raise RuntimeError("NEWS_RUNTIME_ARN is not set")
    payload = {"stories": [{"address": s["address"], "headline": s["headline"]} for s in stories]}
    # One try only, and a reply within 45 s: a retry or a late answer could start the same job twice
    client = boto3.client("bedrock-agentcore", config=Config(
        connect_timeout=5, read_timeout=45, retries={"total_max_attempts": 1}))
    response = client.invoke_agent_runtime(
        agentRuntimeArn=arn, qualifier="DEFAULT",
        runtimeSessionId=f"news-{uuid.uuid4().hex}",  # a fresh session (a fresh microVM) per job
        payload=json.dumps(payload).encode())
    answer = json.loads(response["response"].read(10_000) or b"{}")
    return int(answer.get("accepted", 0))


def take_quota(table, now: float, n: int = 1) -> bool:
    """Use n of today's MAX_PER_DAY (a counter row in the same table). False when it's used up."""
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    values = {":n": n, ":exp": int(now) + 2 * 86400}
    try:
        table.update_item(
            Key={"id": f"quota#{day}"},
            UpdateExpression="ADD used :n SET expires_at = :exp",
            ExpressionAttributeValues=values | ({":max": MAX_PER_DAY} if n > 0 else {}),
            **({"ConditionExpression": "attribute_not_exists(used) OR used < :max"} if n > 0 else {}),
        )
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def pick_new(table, stories: list[dict], now: float) -> list[dict]:
    """The new candidates, newest first, within the caps. A story over a cap is NOT marked seen, so
    the next run (or tomorrow) can still pick it up while it's recent."""
    picked = []
    for story in sorted((s for s in stories if is_candidate(s, now)), key=lambda s: -s["published"]):
        if len(picked) >= MAX_PER_RUN or not take_quota(table, now):
            break
        if claim(table, story, now):
            picked.append(story)
        else:
            take_quota(table, now, -1)  # already seen: give the quota back
    return picked


def handler(event, context):
    now = time.time()
    table = boto3.resource("dynamodb").Table(os.environ["SEEN_TABLE"])
    stories = parse_feed(fetch_feed())
    # Only candidates are recorded: a story that isn't one now (too old, no keyword) never becomes one
    candidates = pick_new(table, stories, now)
    summary = {"stories_in_feed": len(stories), "new_candidates": len(candidates),
               "candidates": [{"headline": s["headline"], "address": s["address"]} for s in candidates]}
    if candidates:  # only now does anything cost more than a fraction of a cent
        try:
            accepted = hand_over(candidates)
        except Exception as error:  # stays "pending": a later run tries again after RETRY_AFTER
            log.error("handover failed: %s: %s", type(error).__name__, str(error)[:200])
            accepted = 0
        if accepted == len(candidates):
            mark_sent(table, candidates)
        else:  # failed, or took fewer than sent: they stay pending (retried later), and the alarm says so
            report_problem()
        summary["handed_over"] = accepted
    log.info(json.dumps(summary))
    return summary
