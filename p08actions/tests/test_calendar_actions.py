"""NEW in P8: tests for "the agent acts for you, but only with your OK" (app/agent/calendar_actions.py).

They run without AWS, Google or a model, and test OUR logic: the model can only propose, a proposal
is checked, only a button press (not the model) adds an event, the event added is the one you saw,
links shown on the page lead only to Google, and the Google consent is tied to the signed-in user.
Run from the agent folder:  cd app/agent && uv run python ../../tests/test_calendar_actions.py
"""
import asyncio
import os
import pathlib
import sys
import time
import types
from datetime import datetime, timezone

for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(name, None)
os.environ.update(AWS_ACCESS_KEY_ID="AKIATESTTESTTESTTEST", AWS_SECRET_ACCESS_KEY="test-secret",
                  AWS_SESSION_TOKEN="test-token", AWS_REGION="us-east-1",
                  CREDENTIAL_GOOGLE_CALENDAR_NAME="google_calendar")
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "app" / "agent"))
import calendar_actions as ca  # noqa: E402

bad = 0
def expect(what, ok):
    global bad
    bad += not ok
    print("PASS" if ok else "FAIL", what)

def refused(**kw):
    args = dict(title="Dinner", start="2027-03-14T19:30", end="2027-03-14T21:00", time_zone="Europe/Lisbon",
                now=datetime(2027, 3, 1, tzinfo=timezone.utc))
    args.update(kw)
    try:
        ca.check_event(**args)
        return False
    except ca.BadEvent:
        return True

# ---------- checking a proposal ----------
NOW = datetime(2027, 3, 1, tzinfo=timezone.utc)
ev = ca.check_event("Dinner", "2027-03-14T19:30", "2027-03-14T21:00", "Europe/Lisbon", "Time Out Market", "", now=NOW)
expect("RUN 1: a good event is accepted, with its time zone and seconds (Google refused 19:30+00:00)",
       ev["start"] == {"dateTime": "2027-03-14T19:30:00+00:00", "timeZone": "Europe/Lisbon"} and ev["location"] == "Time Out Market")
expect("the event says the agent added it with your approval", "with your approval" in ev["description"])
expect("an empty title is refused", refused(title="  "))
expect("a very long title is refused", refused(title="x" * 121))
expect("long notes are refused", refused(notes="x" * 1001))
expect("an unknown time zone is refused", refused(time_zone="Mars/Olympus"))
expect("a time with an offset is refused (time zone goes in time_zone)", refused(start="2027-03-14T19:30+02:00"))
expect("a date that isn't a date is refused", refused(start="next Friday"))
expect("an end before the start is refused", refused(end="2027-03-14T18:00"))
expect("an event over 24 hours is refused", refused(end="2027-03-16T19:30"))
expect("an event in the past is refused", refused(start="2027-01-01T10:00", end="2027-01-01T11:00"))
expect("an event over two years away is refused", refused(start="2030-01-01T10:00", end="2030-01-01T11:00"))

# ---------- the model's tool only proposes ----------
box = ca.Proposals()
propose = ca.make_propose_tool(box)
calls = []
real_post = ca.httpx.AsyncClient.post
async def no_network(*a, **k):
    calls.append(a)
    raise AssertionError("network used")
ca.httpx.AsyncClient.post = no_network
r = propose(title="Dinner", start="2027-12-24T19:30", end="2027-12-24T21:00", time_zone="Europe/Lisbon")
expect("proposing puts the event on the waiting list", len(box.waiting) == 1 and len(box.new) == 1)
expect("proposing never touches the network", calls == [])
expect("the tool tells the model it is NOT added yet", "NOT in the calendar" in r)
expect("the tool tells the model the real weekday (24 Dec 2027 is a Friday)", "Friday 24 December 2027" in r)
pid = box.new[0]
expect("proposal ids are long random values", len(pid) >= 12)
r = propose(title="", start="2027-12-24T19:30", end="2027-12-24T21:00", time_zone="Europe/Lisbon")
expect("a bad proposal is refused with a reason", r.startswith("Error") and len(box.waiting) == 1)
for i in range(ca.MAX_WAITING - 1):
    propose(title=f"E{i}", start="2027-12-24T10:00", end="2027-12-24T11:00", time_zone="UTC")
r = propose(title="One too many", start="2027-12-24T10:00", end="2027-12-24T11:00", time_zone="UTC")
expect("at most 5 proposals wait at once", r.startswith("Error") and len(box.waiting) == ca.MAX_WAITING)
box.waiting[pid]["at"] -= ca.PROPOSAL_MINUTES * 60 + 1
box.drop_old()
expect("a proposal older than 15 minutes is dropped", pid not in box.waiting)
ca.httpx.AsyncClient.post = real_post

# ---------- a button press: only our code adds the event ----------
box = ca.Proposals()
propose = ca.make_propose_tool(box)
propose(title="Museum", start="2027-12-27T10:00", end="2027-12-27T12:00", time_zone="Europe/Madrid")
pid = box.new.pop()
seen = {}
def fake_key(workload_token, state):
    seen["key_call"] = (workload_token, state)
    return seen.get("kind", "key"), seen.get("value", "ya29.test-key")
async def fake_add(key, event, user):
    seen["added"] = (key, event)
    seen["user"] = user
    return seen.get("link", "https://www.google.com/calendar/event?eid=abc")
ca.google_key, ca.add_event = fake_key, fake_add
STATE = "s" * 32
act = lambda payload, b=box, wt="workload-token": asyncio.run(ca.handle_action(payload, b, wt, "user-jwt", "user-a"))

r = act({"action": "approve", "id": "not-a-real-id", "state": STATE})
expect("approving an unknown id does nothing", not r["actionResult"]["ok"] and "added" not in seen)
r = act({"action": "approve", "id": pid})
expect("approving without the page's check value does nothing", not r["actionResult"]["ok"] and "added" not in seen)
r = act({"action": "launch", "id": pid, "state": STATE})
expect("an unknown action does nothing", not r["actionResult"]["ok"] and "added" not in seen)

seen.update(kind="connect", value="https://accounts.google.com/o/oauth2/auth?x=1")
r = act({"action": "approve", "id": pid, "state": STATE})
expect("first time: a Google consent link comes back and the event still waits",
       r.get("connect", {}).get("url", "").startswith("https://accounts.google.com/") and pid in box.waiting)
expect("the page's check value goes to the token vault", seen["key_call"] == ("workload-token", STATE))
seen.update(value="https://evil.example/phish")
try:
    act({"action": "approve", "id": pid, "state": STATE})
    expect("a consent link to another site is refused", False)
except RuntimeError:
    expect("a consent link to another site is refused", pid in box.waiting)

seen.update(value="https://bedrock-agentcore.evil.example/x")
try:
    act({"action": "approve", "id": pid, "state": STATE})
    expect("REVIEW: a look-alike AgentCore address is refused", False)
except RuntimeError:
    expect("REVIEW: a look-alike AgentCore address is refused", pid in box.waiting)
seen.update(value="https://bedrock-agentcore.us-east-1.amazonaws.com/identities/oauth2/authorize?x")
r = act({"action": "approve", "id": pid, "state": STATE})
expect("AgentCore's own consent address is allowed", r.get("connect", {}).get("url", "").startswith("https://bedrock-agentcore.us-east-1"))

seen.update(kind="key", value="ya29.test-key")
stored = dict(box.waiting[pid]["event"])
r = act({"action": "approve", "id": pid, "state": STATE,
         "event": {"summary": "Something else", "start": {}, "end": {}}})
expect("approve adds the event", r["actionResult"]["ok"] and seen["added"][0] == "ya29.test-key")
expect("the event added is exactly the one you saw (the press can't change it)", seen["added"][1] == stored)
expect("an added event leaves the waiting list", pid not in box.waiting)
expect("the event is written for the signed-in user", seen["user"] == "user-a")
expect("a Google link is passed on", r["actionResult"]["link"].startswith("https://www.google.com/calendar/"))
seen.pop("added")
r = act({"action": "approve", "id": pid, "state": STATE})
expect("pressing Approve twice adds it once", not r["actionResult"]["ok"] and "added" not in seen)

propose(title="Twice", start="2027-12-28T09:00", end="2027-12-28T10:00", time_zone="UTC")
pid_t = box.new.pop()
writes = []
async def slow_add(key, event, user):
    writes.append(event["summary"])
    await asyncio.sleep(0.05)
    return ""
ca.add_event = slow_add
async def two_presses():
    return await asyncio.gather(ca.handle_action({"action": "approve", "id": pid_t, "state": STATE}, box, "wt", "u", "user-a"),
                                ca.handle_action({"action": "approve", "id": pid_t, "state": STATE}, box, "wt", "u", "user-a"))
both = asyncio.run(two_presses())
expect("REVIEW: two presses at once add it only once", writes == ["Twice"] and sum(x["actionResult"]["ok"] for x in both) == 1)
ca.add_event = fake_add

propose(title="Bad link", start="2027-12-28T10:00", end="2027-12-28T11:00", time_zone="UTC")
pid2 = box.new.pop()
seen["link"] = "javascript:alert(1)"
r = act({"action": "approve", "id": pid2, "state": STATE})
expect("a link that isn't Google Calendar's is dropped", r["actionResult"]["ok"] and r["actionResult"]["link"] == "")

propose(title="Deny me", start="2027-12-29T10:00", end="2027-12-29T11:00", time_zone="UTC")
pid3 = box.new.pop()
seen.pop("added", None)
r = act({"action": "deny", "id": pid3})
expect("deny removes it and adds nothing", r["actionResult"]["ok"] and pid3 not in box.waiting and "added" not in seen)

other = ca.Proposals()
propose(title="Mine", start="2027-12-30T10:00", end="2027-12-30T11:00", time_zone="UTC")
pid4 = box.new.pop()
r = act({"action": "approve", "id": pid4, "state": STATE}, b=other)
expect("another chat's list can't approve my proposal", not r["actionResult"]["ok"] and pid4 in box.waiting)

# ---------- finishing a Google consent ----------
done = {}
ca.complete_sign_in = lambda uri, token: done.update(uri=uri, token=token)
r = act({"action": "google_return", "session_uri": "short"})
expect("a bad consent reply is refused", not r["actionResult"]["ok"] and not done)
r = act({"action": "google_return", "session_uri": "urn:ietf:params:oauth:request_uri:abc123"})
expect("a consent is tied to the signed-in user's own token",
       r["actionResult"]["ok"] and done == {"uri": "urn:ietf:params:oauth:request_uri:abc123", "token": "user-jwt"})

# ---------- writing: the user's calendar is remembered (run 1: Google may not LIST calendars) ----------
import importlib  # noqa: E402
w = importlib.reload(ca)
table = {}
w.remembered_calendar = lambda user: table.get(user)
w.remember_calendar = lambda user, cid: table.__setitem__(user, cid)
google = {"calendars": set(), "log": [], "made": 0}
def google_api(request):
    path = request.url.path.removeprefix("/calendar/v3")
    google["log"].append((request.method, path))
    if request.headers.get("authorization") != "Bearer ya29.key":
        return httpx.Response(401)
    if request.method == "POST" and path == "/calendars":
        google["made"] += 1
        cid = f"cal{google['made']}@group.calendar.google.com"
        google["calendars"].add(cid)
        return httpx.Response(200, json={"id": cid})
    if request.method == "POST" and path.endswith("/events"):
        cid = path.split("/")[2]
        if cid not in google["calendars"]:
            return httpx.Response(404)
        return httpx.Response(200, json={"htmlLink": f"https://www.google.com/calendar/event?eid={cid}"})
    return httpx.Response(403)  # like Google: listing calendars is not allowed with our permission
import httpx  # noqa: E402
RealClient = httpx.AsyncClient
class FakeGoogle(RealClient):
    def __init__(self, **kw):
        super().__init__(transport=httpx.MockTransport(google_api), **kw)
w.httpx.AsyncClient = FakeGoogle
first = asyncio.run(w.add_event("ya29.key", ev, "user-a"))
expect("first event: one calendar is made, remembered, and the event added",
       table == {"user-a": "cal1@group.calendar.google.com"} and "cal1" in first
       and [m for m, _ in google["log"]] == ["POST", "POST"])
google["log"].clear()
asyncio.run(w.add_event("ya29.key", ev, "user-a"))
expect("RUN 1: later events go to the same calendar (no new calendar, no listing)",
       google["log"] == [("POST", "/calendars/cal1@group.calendar.google.com/events")])
google["calendars"].clear()  # the user deleted it
google["log"].clear()
try:
    again = asyncio.run(w.add_event("ya29.key", ev, "user-a"))
except Exception:
    again = ""
expect("if you deleted the calendar, a new one is made and remembered",
       table["user-a"] == "cal2@group.calendar.google.com" and "cal2" in again)
asyncio.run(w.add_event("ya29.key", ev, "user-b"))
expect("each user gets their own calendar", table["user-b"] == "cal3@group.calendar.google.com")
w.httpx.AsyncClient = RealClient
w2 = importlib.reload(ca)
w2.CALENDAR_TABLE = None
try:
    w2.remembered_calendar("user-a")
    expect("no table configured: refuses", False)
except RuntimeError as error:
    expect("no table configured: refuses", "CALENDAR_TABLE" in str(error))
except Exception:  # it went on and called AWS
    expect("no table configured: refuses", False)

# ---------- fails closed without its settings ----------
import importlib  # noqa: E402
fresh = importlib.reload(ca)
fresh.PROVIDER = None
try:
    fresh.google_key("wt", STATE)
    expect("no credential provider: refuses", False)
except RuntimeError:
    expect("no credential provider: refuses", True)
fresh.PROVIDER = "google_calendar"
try:
    fresh.google_key(None, STATE)
    expect("no workload token (not a signed-in call): refuses", False)
except RuntimeError as error:
    expect("no workload token (not a signed-in call): refuses", "workload" in str(error))
except Exception:  # it went on and called AWS
    expect("no workload token (not a signed-in call): refuses", False)
expect("the Google permission asked for is the narrowest one",
       fresh.SCOPE == "https://www.googleapis.com/auth/calendar.app.created")

# ---------- the agent: proposes only, and button presses skip the model ----------
import main  # noqa: E402
main.calendar_actions = fresh
agent = main._get_agent("session-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "user-a")[0]
names = set(agent.tool_names)
expect("REVIEW: the agent's tools are exactly these (propose only; nothing that writes to the calendar)",
       names == {"convert_units", "current_time", "date_facts", "days_between", "propose_calendar_event",
                 "read_web_page", "run_python", "show_chart"})
expect("the propose tool and the buttons share one waiting list",
       main._proposals("session-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "user-a") is main._get_agent("session-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "user-a")[4])

main.user_id = lambda headers: "user-a"
model_calls = []
async def no_model(*a, **k):
    model_calls.append(1)
    yield {}
main.Agent.stream_async = no_model
ctx = types.SimpleNamespace(session_id="session-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            request_headers={"Authorization": "Bearer user-jwt"})
async def run(payload):
    return [e async for e in main.invoke(payload, ctx)]
mine = main._proposals(ctx.session_id, "user-a")
mine.waiting["abcdefghijkl"] = {"event": {"summary": "x"}, "at": time.time()}
r = asyncio.run(run({"action": "deny", "id": "abcdefghijkl"}))
expect("a button press is handled without calling the model",
       model_calls == [] and r[0]["actionResult"]["ok"] and "abcdefghijkl" not in mine.waiting)
main.user_id = lambda headers: "user-b"
mine.waiting["abcdefghijkl"] = {"event": {"summary": "x"}, "at": time.time()}
r = asyncio.run(run({"action": "deny", "id": "abcdefghijkl"}))
expect("another user in the same session can't press my buttons",
       not r[0]["actionResult"]["ok"] and "abcdefghijkl" in mine.waiting)
bound = {}
fresh.complete_sign_in = lambda uri, token: bound.update(uri=uri, token=token)
main.user_id = lambda headers: "user-a"
r = asyncio.run(run({"action": "google_return", "session_uri": "urn:ietf:params:oauth:request_uri:zzz"}))
expect("REVIEW: through invoke, the consent is tied to the caller's own sign-in token",
       r[0]["actionResult"]["ok"] and bound == {"uri": "urn:ietf:params:oauth:request_uri:zzz", "token": "user-jwt"})
async def boom(*a, **k):
    raise RuntimeError("vault down")
fresh.handle_action = boom
r = asyncio.run(run({"action": "approve", "id": "abcdefghijkl", "state": STATE}))
expect("an error says nothing was added (no details leak)",
       not r[0]["actionResult"]["ok"] and "may or may not have been added" in r[0]["actionResult"]["message"] and "vault" not in str(r))

print("FAILURES:", bad)
sys.exit(1 if bad else 0)
