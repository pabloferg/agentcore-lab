"""NEW in P8: the agent acts for you (adds events to a Google Calendar), but only with your OK.

The idea, in three parts:
1. The model can only PROPOSE. Its one calendar tool, propose_calendar_event, checks the event and puts
   it on a waiting list on this server. Nothing is written, and the model has no tool that writes.
2. YOU approve on the chat page. The page shows each proposal with Approve and Deny buttons. A press
   sends {"action": "approve", "id": ...}: a request the page makes, not a message the model writes. Our
   code (not the model) then writes the event. So text in a web page or a file can't approve anything.
3. Google's key never lives in our code. AgentCore Identity's token vault keeps it, tied to the signed-in
   user. The first time, the vault answers with a Google consent link instead of a key; the page shows
   it, you agree at Google, and Google's reply comes back to the page (/google/return), which hands it to
   us to finish (complete_sign_in), bound to the same signed-in user.

The permission we ask Google for is the narrowest one: calendar.app.created, "calendars this app made".
The agent creates one calendar, "AgentCore Lab", and can't see or change any of your other calendars.
"""
import asyncio
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from strands import tool

log = logging.getLogger(__name__)

# The credential provider made by `agentcore add credentials oauth --name google_calendar` (the deploy
# passes its name to the Runtime as CREDENTIAL_GOOGLE_CALENDAR_NAME).
PROVIDER = os.environ.get("CREDENTIAL_GOOGLE_CALENDAR_NAME")
SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
# Where Google's reply comes back: the chat page. It must also be registered on the Runtime's workload
# identity (LAB.md step 5), or AgentCore refuses it.
RETURN_URL = os.environ.get("GOOGLE_RETURN_URL", "http://localhost:8501/google/return")
REGION = os.environ.get("AWS_REGION", "us-east-1")
# Run 1: our narrow Google permission may not LIST calendars (403), so the agent can't find "AgentCore
# Lab" again by name. It remembers each user's calendar id in a small DynamoDB table instead.
CALENDAR_TABLE = os.environ.get("CALENDAR_TABLE")
CALENDAR_NAME = "AgentCore Lab"
API = "https://www.googleapis.com/calendar/v3"

PROPOSAL_MINUTES = 15  # a proposal not approved within 15 minutes is dropped
MAX_WAITING = 5  # proposals waiting at once, per chat
MAX_TITLE, MAX_PLACE, MAX_NOTES = 120, 200, 1_000
MAX_EVENT_HOURS = 24
MAX_DAYS_AHEAD = 2 * 365


# Links we pass to the page: only to Google's own sign-in and calendar pages, or AgentCore's own.
# The whole host is matched (REVIEW: a prefix like "https://bedrock-agentcore." also matched
# bedrock-agentcore.evil.example).
SAFE_CONNECT = re.compile(r"https://(accounts\.google\.com|bedrock-agentcore\.[a-z0-9-]+\.amazonaws\.com)/")
SAFE_EVENT_LINK = "https://www.google.com/calendar/"


class BadEvent(ValueError):
    """The proposed event isn't acceptable; the message says why (shown to the model)."""


@dataclass
class Proposals:
    """The waiting list of one chat (one session and user). Lives in this Runtime session's memory."""
    waiting: dict = field(default_factory=dict)  # id -> {"event": ..., "at": time}
    new: list = field(default_factory=list)  # ids proposed during the current turn, for the page

    def drop_old(self) -> None:
        now = time.time()
        for pid in [p for p, item in self.waiting.items() if now - item["at"] > PROPOSAL_MINUTES * 60]:
            self.waiting.pop(pid, None)


def check_event(title: str, start: str, end: str, time_zone: str, location: str = "", notes: str = "",
                now: datetime | None = None) -> dict:
    """The event as Google wants it, or BadEvent. Dates are local times like 2027-03-14T19:30."""
    title, location, notes = title.strip(), location.strip(), notes.strip()
    if not title or len(title) > MAX_TITLE:
        raise BadEvent(f"The title must be 1 to {MAX_TITLE} characters.")
    if len(location) > MAX_PLACE or len(notes) > MAX_NOTES:
        raise BadEvent(f"Keep the place under {MAX_PLACE} and the notes under {MAX_NOTES} characters.")
    try:
        zone = ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise BadEvent(f"Unknown time zone {time_zone!r}; use a name like Europe/London.") from None
    try:
        begins = datetime.fromisoformat(start)
        ends = datetime.fromisoformat(end)
    except ValueError:
        raise BadEvent("Give start and end as local times like 2027-03-14T19:30.") from None
    if begins.tzinfo or ends.tzinfo:
        raise BadEvent("Give local times without an offset, and the place's time zone in time_zone.")
    begins, ends = begins.replace(tzinfo=zone), ends.replace(tzinfo=zone)
    now = now or datetime.now(timezone.utc)
    if not timedelta(minutes=5) <= ends - begins <= timedelta(hours=MAX_EVENT_HOURS):
        raise BadEvent(f"An event must last between 5 minutes and {MAX_EVENT_HOURS} hours.")
    if begins < now - timedelta(days=1) or begins > now + timedelta(days=MAX_DAYS_AHEAD):
        raise BadEvent("The event must start between yesterday and two years from now.")
    # Seconds included: Google refuses "19:30+00:00" with 400 Bad Request (run 1); it wants "19:30:00+00:00"
    event = {"summary": title,
             "start": {"dateTime": begins.isoformat(timespec="seconds"), "timeZone": time_zone},
             "end": {"dateTime": ends.isoformat(timespec="seconds"), "timeZone": time_zone}}
    if location:
        event["location"] = location
    event["description"] = (notes + "\n\n" if notes else "") + "Added by the AgentCore Lab agent, with your approval."
    return event


def make_propose_tool(box: Proposals):
    """The model's only calendar tool, for one chat. It proposes; it can't write."""

    @tool
    def propose_calendar_event(title: str, start: str, end: str, time_zone: str,
                               location: str = "", notes: str = "") -> str:
        """Propose an event for the user's "AgentCore Lab" Google calendar. It is NOT added: the user sees
        it on the page with Approve and Deny buttons, and only their press adds it. Propose only events the
        user asked for. After proposing, tell the user to approve it on the page; never say it was added.

        Args:
            title: what the event is, e.g. "Dinner at Time Out Market"
            start: local start time, e.g. "2027-03-14T19:30"
            end: local end time, e.g. "2027-03-14T21:00"
            time_zone: the place's time zone, e.g. "Europe/Lisbon"
            location: where (optional)
            notes: a short note (optional)
        """
        box.drop_old()
        if len(box.waiting) >= MAX_WAITING:
            return f"Error: {MAX_WAITING} proposals are already waiting. Ask the user to approve or deny them first."
        try:
            event = check_event(title, start, end, time_zone, location, notes)
        except BadEvent as reason:
            return f"Error: {reason}"
        pid = secrets.token_urlsafe(9)
        box.waiting[pid] = {"event": event, "at": time.time()}
        box.new.append(pid)
        # The weekday comes from the date, worked out here: the model once called Saturday 26
        # December "next Friday". Seeing "Saturday" in the result lets it notice and say so.
        day = datetime.fromisoformat(event["start"]["dateTime"]).strftime("%A %d %B %Y")
        return (f"Proposed (waiting for the user's approval on the page, id {pid}): {event['summary']}, "
                f"starting {day} at {event['start']['dateTime'][11:16]}, ending {event['end']['dateTime']} "
                f"({time_zone}). It is NOT in the calendar yet. If that weekday isn't the one the user "
                "asked for, tell them and propose the right date.")

    return propose_calendar_event


# ---------- the parts the model never reaches: Google's key, and the write ----------

def _identity():
    from bedrock_agentcore.services.identity import IdentityClient
    return IdentityClient(REGION)


def google_key(workload_token: str | None, state: str) -> tuple[str, str]:
    """("key", access token) if the vault has one for this user, else ("connect", Google consent link).
    `state` is a one-time value from the page; Google's reply must bring it back (see /google/return)."""
    if not PROVIDER:
        raise RuntimeError("Google Calendar is not set up on this agent (no credential provider)")
    if not workload_token:
        raise RuntimeError("no workload access token: the request didn't come through a signed-in Runtime call")
    reply = _identity().dp_client.get_resource_oauth2_token(
        resourceCredentialProviderName=PROVIDER, scopes=[SCOPE], oauth2Flow="USER_FEDERATION",
        workloadIdentityToken=workload_token, resourceOauth2ReturnUrl=RETURN_URL, customState=state)
    if reply.get("accessToken"):
        return "key", reply["accessToken"]
    if reply.get("authorizationUrl"):
        return "connect", reply["authorizationUrl"]
    raise RuntimeError("the token vault returned neither a key nor a consent link")


def complete_sign_in(session_uri: str, user_token: str) -> None:
    """Finish a Google consent for THIS signed-in user (AgentCore checks the user's sign-in token).
    Without this step a consent link someone else started could never be tied to your account."""
    from bedrock_agentcore.services.identity import UserTokenIdentifier
    _identity().complete_resource_token_auth(session_uri, UserTokenIdentifier(user_token=user_token))


def _table():
    if not CALENDAR_TABLE:
        raise RuntimeError("no CALENDAR_TABLE: the agent can't remember which calendar is yours")
    import boto3
    return boto3.resource("dynamodb", region_name=REGION).Table(CALENDAR_TABLE)


def remembered_calendar(user: str) -> str | None:
    """The id of this user's "AgentCore Lab" calendar, if the agent made one before."""
    return _table().get_item(Key={"user": user}).get("Item", {}).get("calendar_id")


def remember_calendar(user: str, calendar_id: str) -> None:
    _table().put_item(Item={"user": user, "calendar_id": calendar_id})


async def add_event(key: str, event: dict, user: str) -> str:
    """Write the event to the user's "AgentCore Lab" calendar (made on first use, or again if the user
    deleted it). Returns the event's link."""
    headers = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(base_url=API, headers=headers, timeout=20) as google:
        calendar_id = await asyncio.to_thread(remembered_calendar, user)
        if calendar_id:
            added = await google.post(f"/calendars/{calendar_id}/events", json=event)
            if added.status_code not in (404, 410):  # 404/410: you deleted that calendar, so make a new one
                added.raise_for_status()
                return added.json().get("htmlLink", "")
        made = await google.post("/calendars", json={"summary": CALENDAR_NAME})
        made.raise_for_status()
        calendar_id = made.json()["id"]
        await asyncio.to_thread(remember_calendar, user, calendar_id)
        added = await google.post(f"/calendars/{calendar_id}/events", json=event)
        added.raise_for_status()
        return added.json().get("htmlLink", "")


async def handle_action(payload: dict, box: Proposals, workload_token: str | None, user_token: str,
                        user: str) -> dict:
    """A button press from the page: approve or deny a proposal, or finish a Google consent.
    Returns one event for the page. The model is not involved."""
    action = payload.get("action")
    if action == "google_return":
        session_uri = payload.get("session_uri")
        if not isinstance(session_uri, str) or not 10 < len(session_uri) < 2_000:
            return {"actionResult": {"ok": False, "message": "That Google reply was not valid."}}
        complete_sign_in(session_uri, user_token)
        return {"actionResult": {"ok": True, "message": "Google Calendar is connected. Press Approve again."}}

    pid = payload.get("id")
    box.drop_old()
    item = box.waiting.get(pid) if isinstance(pid, str) else None
    if action not in ("approve", "deny") or not item:
        return {"actionResult": {"ok": False, "id": pid,
                                 "message": "That proposal is no longer waiting (too old, or already handled)."}}
    if action == "deny":
        box.waiting.pop(pid, None)
        log.info("proposal denied")
        return {"actionResult": {"ok": True, "id": pid, "message": "Not added."}}
    state = payload.get("state")
    if not isinstance(state, str) or not 16 <= len(state) <= 100:
        return {"actionResult": {"ok": False, "id": pid, "message": "Missing check value; reload the page."}}
    kind, value = google_key(workload_token, state)
    if kind == "connect":
        if not SAFE_CONNECT.match(value):
            raise RuntimeError("the consent link does not lead to Google or AgentCore")
        return {"connect": {"id": pid, "url": value}}  # still waiting: approve again once connected
    # REVIEW: off the waiting list BEFORE writing, so two presses at once can't add it twice. If the
    # write fails, the page says to check the calendar (Google may have added it before the error).
    if box.waiting.pop(pid, None) is None:
        return {"actionResult": {"ok": False, "id": pid, "message": "That proposal was already handled."}}
    link = await add_event(value, item["event"], user)
    log.info("proposal approved and added")
    return {"actionResult": {"ok": True, "id": pid, "message": f"Added to \"{CALENDAR_NAME}\".",
                             "link": link if link.startswith(SAFE_EVENT_LINK) else ""}}
