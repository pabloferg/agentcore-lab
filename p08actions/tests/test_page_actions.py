"""NEW in P8: tests for the chat page server's Approve/Deny route and Google's return address (ui/server.py).

They run without AWS, Cognito or Google: the server is loaded from a copy with made-up settings, and the
agent is replaced by a fake. They check that only a signed-in press from this page reaches the agent, that
the page only gets links to Google's own sign-in, and that a Google reply is only accepted when this
browser started it, recently, and the one-time value matches.
Run from the ui folder:  cd ui && uv run python ../tests/test_page_actions.py
"""
import asyncio
import pathlib
import shutil
import sys
import tempfile
import time

import httpx

HERE = pathlib.Path(__file__).resolve().parents[1] / "ui"
copy = pathlib.Path(tempfile.mkdtemp())
for name in ("server.py", "costs.py", "attachments.py"):
    shutil.copy(HERE / name, copy / name)
shutil.copytree(HERE / "static", copy / "static")
(copy / ".env.local").write_text("AWS_REGION=us-east-1\nAGENT_RUNTIME_ARN=arn:aws:bedrock-agentcore:us-east-1:000000000000:runtime/test\n"
                                 "COGNITO_DISCOVERY_URL=https://example.invalid/.well-known\nCOGNITO_CLIENT_ID=test\n"
                                 "COGNITO_CLIENT_SECRET=test\n")
real_get = httpx.get
httpx.get = lambda *a, **k: httpx.Response(200, json={"jwks_uri": "https://example.invalid/jwks"},
                                           request=httpx.Request("GET", a[0]))
sys.path.insert(0, str(copy))
import server  # noqa: E402
httpx.get = real_get
from starlette.testclient import TestClient  # noqa: E402

bad = 0
def expect(what, ok):
    global bad
    bad += not ok
    print("PASS" if ok else "FAIL", what)

sent = []
reply = {"events": [{"actionResult": {"ok": True, "message": "Added."}}]}
async def fake_agent(session, payload):
    sent.append(payload)
    return reply["events"]
server.call_agent = fake_agent

client = TestClient(server.app, base_url="http://localhost")
ORIGIN = {"Origin": server.PAGE_URL}
server.SESSIONS["cookie-1"] = server.Session(username="me", access_token="t", refresh_token="", expires_at=time.time() + 3600)
me = server.SESSIONS["cookie-1"]

def press(body, cookie="cookie-1", headers=ORIGIN):
    client.cookies.clear()
    if cookie:
        client.cookies.set(server.COOKIE, cookie)
    return client.post("/api/action", json=body, headers=headers)

# ---------- Approve / Deny ----------
r = press({"action": "approve", "id": "abcdefghijkl"}, cookie=None)
expect("signed out: refused, the agent isn't called", r.status_code == 401 and sent == [])
r = press({"action": "approve", "id": "abcdefghijkl"}, headers={"Origin": "https://evil.example"})
expect("a press from another website is refused", r.status_code == 401 and sent == [])
r = press({"action": "google_return", "id": "abcdefghijkl", "session_uri": "urn:x"})
expect("the browser can't send the consent step through this route", r.status_code == 400 and sent == [])
r = press({"action": "approve", "id": "../../etc"})
expect("an odd proposal id is refused", r.status_code == 400 and sent == [])
r = press({"action": "approve", "id": "abcdefghijkl", "event": {"summary": "other"}, "state": "mine"})
expect("approve reaches the agent with only the action, the id and a fresh check value",
       r.json()["actionResult"]["ok"] and set(sent[-1]) == {"action", "id", "state"}
       and sent[-1]["state"] == me.google_state and len(me.google_state) >= 30 and sent[-1]["state"] != "mine")
r = press({"action": "deny", "id": "abcdefghijkl"})
expect("deny sends no check value", sent[-1] == {"action": "deny", "id": "abcdefghijkl"})

reply["events"] = [{"connect": {"id": "abcdefghijkl", "url": "https://accounts.google.com/o/oauth2/auth?x"}}]
r = press({"action": "approve", "id": "abcdefghijkl"})
expect("a Google consent link is passed to the page", r.json()["connect"]["url"].startswith("https://accounts.google.com/"))
reply["events"] = [{"connect": {"id": "abcdefghijkl", "url": "https://accounts.google.com.evil.example/x"}}]
r = press({"action": "approve", "id": "abcdefghijkl"})
expect("a look-alike link is refused", "connect" not in r.json() and not r.json()["actionResult"]["ok"])
reply["events"] = "signedOut"
r = press({"action": "approve", "id": "abcdefghijkl"})
expect("a refused token tells the page to sign in again", r.json() == {"signedOut": True})

# ---------- Google's return: the link only shows a Finish button ----------
reply["events"] = [{"actionResult": {"ok": True}}]
def come_back(query, cookie="cookie-1"):
    client.cookies.clear()
    if cookie:
        client.cookies.set(server.COOKIE, cookie)
    return client.get("/google/return", params=query)

def finish(form, cookie="cookie-1", headers=ORIGIN):
    client.cookies.clear()
    if cookie:
        client.cookies.set(server.COOKIE, cookie)
    return client.post("/google/finish", data=form, headers=headers)

def started():
    me.google_state, me.google_started = "state-1" * 5, time.time()

URI = "urn:ietf:params:oauth:request_uri:abc123"
sent.clear()
me.google_state, me.google_started = "", 0
r = come_back({"session_id": URI})
expect("a reply this browser didn't start is refused", "wasn't started here" in r.text)
me.google_state, me.google_started = "state-1" * 5, time.time() - server.GOOGLE_CONNECT_SECONDS - 1
r = come_back({"session_id": URI})
expect("a reply after 10 minutes is refused", "wasn't started here" in r.text)
started()
r = come_back({"session_id": URI}, cookie=None)
expect("a reply without a signed-in browser is refused", "Sign in" in r.text)
r = come_back({"session_id": URI, "state": "someone-else"})
expect("a reply with another one-time value is refused", "doesn't match" in r.text)
r = come_back({"session_id": "x", "state": "state-1" * 5})
expect("an incomplete reply is refused", "incomplete" in r.text)
r = come_back({"session_id": URI})
expect("RUN 1: a reply without the one-time value is refused", "doesn't match" in r.text and sent == [])
r = come_back({"session_id": URI, "state": "state-1" * 5})
expect("REVIEW: opening the link finishes nothing, it only shows a button",
       "Finish connecting" in r.text and 'action="/google/finish"' in r.text and sent == [] and me.google_state)
r = come_back({"session_id": '"><script>alert(1)</script>' + "x" * 20, "state": "state-1" * 5})
expect("the reply's text is escaped in the page", "<script>" not in r.text and "&lt;script&gt;" in r.text)

r = finish({"session_id": URI, "state": ""}, headers={"Origin": "https://evil.example"})
expect("REVIEW: Finish from another website is refused", "Refused" in r.text and sent == [])
r = finish({"session_id": URI, "state": ""}, cookie=None)
expect("Finish without a signed-in browser is refused", "Sign in" in r.text and sent == [])
r = finish({"session_id": URI, "state": "someone-else"})
expect("Finish with another one-time value is refused", "doesn't match" in r.text and sent == [])
r = finish({"session_id": "x" * 6000})
expect("an oversized Finish is refused", "too big" in r.text and sent == [])
r = finish({"session_id": URI, "state": "state-1" * 5})
expect("a good Finish asks the agent to tie the consent to you",
       "is connected" in r.text and sent == [{"action": "google_return", "session_uri": URI}])
r = finish({"session_id": URI, "state": "state-1" * 5})
expect("the same Finish can't be used twice", "wasn't started here" in r.text and len(sent) == 1)
started()
r = finish({"session_id": URI, "state": ""})
expect("RUN 1: Finish without the one-time value is refused", "doesn't match" in r.text and len(sent) == 1)
r = finish({"session_id": URI, "state": "state-1" * 5}, headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})
expect("Finish from another site (Origin null, cross-site) is refused", "Refused" in r.text and len(sent) == 1)
r = finish({"session_id": URI, "state": "state-1" * 5}, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
expect("RUN 1: your own Finish press (Origin null, same-origin) works", "is connected" in r.text and len(sent) == 2)
reply["events"] = [{"connect": {"id": "abcdefghijkl", "url": "https://bedrock-agentcore.evil.example/x"}}]
r = press({"action": "approve", "id": "abcdefghijkl"})
expect("REVIEW: a look-alike AgentCore link is refused", "connect" not in r.json())

print("FAILURES:", bad)
sys.exit(1 if bad else 0)
