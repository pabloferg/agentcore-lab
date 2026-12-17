"""NEW in P5: a second opinion on outside text (web pages and uploaded files), from a Bedrock Guardrail.

A Guardrail is an AWS service that checks text with its own classifier, separate from our model.
Its "prompt attack" filter looks for jailbreaks and prompt injection: text such as "ignore your
instructions and ...". We send it the text BEFORE our model sees it; if it intervenes, the model
gets only "this was blocked", never the text itself.

The Guardrail is made in agentcore/cdk/lib/guardrail.ts. Its Standard tier needs cross-Region
inference: AWS may check the text in another US Region (us-east-1, us-east-2 or us-west-2).

Fails closed: if the Guardrail isn't set up, doesn't answer, or the text is too long to check,
the text is treated as blocked. A filter is a model too, so it can miss attacks and flag innocent
pages; the code rule in local_tools/web.py doesn't depend on it.
"""
import logging
import os

import boto3
from botocore.config import Config

log = logging.getLogger(__name__)

GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID")  # set by the deploy (cdk-stack.ts)
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION", "DRAFT")
REGION = os.environ.get("AWS_REGION", "us-east-1")
CHUNK = 8_000  # characters per check (8 "text units" of 1,000 characters, the unit AWS bills)
OVERLAP = 500  # chunks overlap, so an order can't hide by straddling two chunks
MAX_CHECKED = 40_000  # more than this isn't sent to the model anyway; refuse rather than skip

_client = None


def _bedrock():
    global _client
    if _client is None:
        _client = boto3.client("bedrock-runtime", region_name=REGION, config=Config(
            connect_timeout=5, read_timeout=10, retries={"max_attempts": 2, "mode": "standard"}))
    return _client


def _what_it_found(response: dict) -> str:
    """The filters that fired, e.g. "PROMPT_ATTACK (HIGH)", for the log and the chat card."""
    found = []
    for assessment in response.get("assessments") or []:
        for f in (assessment.get("contentPolicy") or {}).get("filters") or []:
            if f.get("action") == "BLOCKED" or f.get("detected"):
                found.append(f"{f.get('type', '?')} ({f.get('confidence', '?')})")
    return ", ".join(found) or "a filter"


def check(text: str, what: str) -> str | None:
    """None if the text may go to the model; otherwise a short reason it may not (fail closed).

    what: "page" or "file", for the log only (never the text or the address: they may hold data).
    """
    if not text:
        return None
    if not GUARDRAIL_ID:
        return "it couldn't be checked (no Guardrail is set up for this agent)"
    if len(text) > MAX_CHECKED:
        return f"it has too much text to check (over {MAX_CHECKED:,} characters)"
    start = 0
    while start < len(text):
        chunk = text[start:start + CHUNK]
        try:
            response = _bedrock().apply_guardrail(
                guardrailIdentifier=GUARDRAIL_ID, guardrailVersion=GUARDRAIL_VERSION,
                source="INPUT", content=[{"text": {"text": chunk}}])
        except Exception as error:
            log.warning("Guardrail check of a %s failed: %s", what, type(error).__name__)
            return "it couldn't be checked (the safety check didn't answer)"
        action = response.get("action")
        if action != "NONE":  # only a clear "nothing found" lets text through (fail closed)
            found = _what_it_found(response) if action == "GUARDRAIL_INTERVENED" else f"an unexpected answer ({str(action)[:40]})"
            log.info("Guardrail blocked a %s: %s", what, found)
            return f"the Guardrail found {found}"
        if start + CHUNK >= len(text):
            break
        start += CHUNK - OVERLAP
    return None
