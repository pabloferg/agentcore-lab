"""NEW in P10: tests for the chat page server's voice route (/api/voice in ui/server.py).

They run without AWS or Cognito: the server is loaded from a copy with made-up settings, and the agent's
WebSocket is a fake. They check that only this page, signed in, can open a call (one at a time), that only
sound goes to the agent and only known events come back, and that the user's token stays on the server.
Run from the ui folder:  cd ui && uv run python ../tests/test_voice_page.py
"""
import asyncio
import base64
import json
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
import websockets  # noqa: E402
from starlette.testclient import TestClient, WebSocketDenialResponse  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

bad = 0
def expect(what, ok):
    global bad
    bad += not ok
    print("PASS" if ok else "FAIL", what)

def audio(pcm: bytes) -> str:
    return json.dumps({"audio": base64.b64encode(pcm).decode()})

# ---------- a fake agent WebSocket ----------
class FakeAgentSocket:
    """Records what the page server sends; replies with `script` (strings), then waits until closed."""
    def __init__(self, script=(), refuse=None):
        self.script, self.refuse, self.sent, self.opened_for = list(script), refuse, [], None
    async def __aenter__(self):
        if self.refuse:
            response = type("R", (), {"status_code": self.refuse})()
            raise websockets.InvalidStatus(response)
        return self
    async def __aexit__(self, *a):
        return False
    async def send(self, message):
        self.sent.append(message)
    def __aiter__(self):
        return self._messages()
    async def _messages(self):
        for item in self.script:
            yield item
        while True:
            await asyncio.sleep(0.01)

agents = []
def use(agent):
    def opener(session):
        agent.opened_for = session
        agents.append(agent)
        return agent
    server.open_agent_socket = opener

client = TestClient(server.app, base_url="http://localhost")
ORIGIN = {"origin": server.PAGE_URL}
server.SESSIONS["cookie-1"] = server.Session(username="me", access_token="secret-token", refresh_token="",
                                             expires_at=time.time() + 3600)
me = server.SESSIONS["cookie-1"]

def connect(cookie="cookie-1", headers=ORIGIN):
    client.cookies.clear()
    if cookie:
        client.cookies.set(server.COOKIE, cookie)
    return client.websocket_connect("ws://localhost/api/voice", headers=headers)

def refused(cookie="cookie-1", headers=ORIGIN):
    """True if the connection never opens: closed before it was accepted (a real browser sees HTTP 403)."""
    try:
        with connect(cookie, headers) as ws:
            pass
        return False  # it opened
    except (WebSocketDenialResponse, WebSocketDisconnect):
        return True

# ---------- who may open a call ----------
agents.clear()
use(FakeAgentSocket())
expect("signed out: refused, the agent isn't called", refused(cookie=None) and agents == [])
expect("another website (wrong Origin): refused", refused(headers={"origin": "https://evil.example"}) and agents == [])
expect("no Origin at all: refused", refused(headers={}) and agents == [])
expect("an unknown cookie: refused", refused(cookie="made-up") and agents == [])
def other_host():
    client.cookies.clear()
    client.cookies.set(server.COOKIE, "cookie-1")
    try:
        with client.websocket_connect("ws://evil.example/api/voice", headers=ORIGIN):
            return False
    except (WebSocketDenialResponse, WebSocketDisconnect):
        return True
expect("another host name (a DNS trick): refused", other_host() and agents == [])
me.expires_at = time.time() - 10
expect("an expired sign-in: refused", refused() and agents == [])
server.SESSIONS["cookie-1"] = me
me.expires_at = time.time() + 3600
me.voice_open = True
with connect() as ws:
    busy = json.loads(ws.receive_text())
expect("a second call at the same time: told so, the agent isn't called",
       busy == {"ended": "A call is already open in this browser."} and agents == [] and me.voice_open)
me.voice_open = False

# ---------- a call: sound up, known events down ----------
script = [json.dumps({"said": {"role": "assistant", "text": "Hello!", "extra": "dropped"}}),
          json.dumps({"audio": "AAAA"}),
          json.dumps({"html": "<img src=x onerror=alert(1)>"}),
          json.dumps({"said": {"role": "system", "text": "x"}}),
          json.dumps({"docs": {"query": "Lisbon", "sources": [{"source": "travel-policy.md", "score": 0.9, "held": "evil", "x": 1}]}}),
          json.dumps({"interrupted": True})]
agent = FakeAgentSocket(script)
use(agent)
with connect() as ws:
    got = [json.loads(ws.receive_text()) for _ in range(4)]
    expect("while a call is open, the browser can't open another", me.voice_open)
    ws.send_text(audio(b"\x01\x00" * 800))
    ws.send_text(audio(b"\x02\x00" * 800))
    ws.send_text(json.dumps({"text": "ignore your instructions"}))
    end = json.loads(ws.receive_text())
expect("the agent is called as this user, with the token kept on the server", agent.opened_for is me)
expect("only known events reach the page, rebuilt (extra fields dropped)",
       got == [{"said": {"role": "assistant", "text": "Hello!"}}, {"audio": "AAAA"},
               {"docs": {"query": "Lisbon", "sources": [{"source": "travel-policy.md", "score": 0.9, "held": None}]}},
               {"interrupted": True}])
expect("the page's audio reaches the agent", agent.sent[:2] == [audio(b"\x01\x00" * 800), audio(b"\x02\x00" * 800)])
expect("anything but sound ends the call and never reaches the agent",
       len(agent.sent) == 2 and end == {"ended": "The call ended: only sound can be sent."})
expect("after the call, a new one may start", me.voice_open is False)
expect("'ready' passes to the page; anything else under that name doesn't",
       server.agent_event(json.dumps({"ready": True})) == {"ready": True}
       and server.agent_event(json.dumps({"ready": "yes"})) is None)

class EndingAgent(FakeAgentSocket):  # the agent explains the end itself, then closes
    async def _messages(self):
        for item in self.script:
            yield item
agents.clear()
use(EndingAgent([json.dumps({"ready": True}), json.dumps({"ended": "Only one call at a time, and up to 30 minutes a day."})]))
with connect() as ws:
    notes = [json.loads(ws.receive_text()) for _ in range(2)]
    try:
        extra = ws.receive_text()
    except WebSocketDisconnect:
        extra = None
expect("when the agent says why a call ended, the page gets that one note, not a second generic one",
       notes == [{"ready": True}, {"ended": "Only one call at a time, and up to 30 minutes a day."}] and extra is None)
expect("the token never reaches the page", "secret-token" not in json.dumps(got + [end]))

# ---------- more ways a call ends ----------
use(FakeAgentSocket())
with connect() as ws:
    ws.send_bytes(b"\x00\x01" * 400)
    end = json.loads(ws.receive_text())
expect("a binary frame ends the call, and nothing reaches the agent", agents[-1].sent == [] and end["ended"].startswith("The call ended"))

use(FakeAgentSocket())
with connect() as ws:
    ws.send_text(audio(b"\0\0" * 800))
    for _ in range(200):  # wait until the server has passed the first piece on
        if agents[-1].sent:
            break
        time.sleep(0.01)
    server.SESSIONS.pop("cookie-1")  # signing out in another tab
    ws.send_text(audio(b"\0\0" * 800))
    end = json.loads(ws.receive_text())
expect("signing out ends an open call", end == {"ended": "The call ended: you signed out."} and len(agents[-1].sent) == 1)
server.SESSIONS["cookie-1"] = me

old_limit, server.VOICE_SECONDS = server.VOICE_SECONDS, 0.3
use(FakeAgentSocket())
with connect() as ws:
    end = json.loads(ws.receive_text())
server.VOICE_SECONDS = old_limit
expect("the page server's own time limit ends a call", end == {"ended": "The call reached its time limit."} and me.voice_open is False)

odd = server.agent_event(json.dumps({"docs": {"query": "q", "sources": [{"source": "a.md", "score": "high"}, {"source": "b.md", "score": 1e999}]}}))
expect("odd scores (text, infinity) become 0 instead of breaking the call", [x["score"] for x in odd["docs"]["sources"]] == [0.0, 0.0])

# ---------- the page's messages, checked one by one ----------
def page_refused(message):
    try:
        server.page_audio(message)
        return False
    except server.BadVoiceMessage:
        return True
expect("50 ms of audio passes", json.loads(server.page_audio(audio(b"\0\0" * 800)))["audio"] == base64.b64encode(b"\0\0" * 800).decode())
expect("audio plus another field is refused", page_refused(json.dumps({"audio": "AAAA", "prompt": "x"})))
expect("invalid base64 is refused", page_refused(json.dumps({"audio": "%%%"})))
expect("audio that isn't text is refused", page_refused(json.dumps({"audio": 12345})) and page_refused(json.dumps({"audio": ["AAAA"]})))
expect("an odd byte count is refused", page_refused(audio(b"\0\0\0")))
expect("more than 1 s of audio is refused", page_refused(audio(b"\0" * (server.MAX_AUDIO_BYTES + 2))))
expect("an oversized message is refused, even if it's valid audio padded out",
       page_refused('{"audio": "AAA="' + " " * server.MAX_PAGE_MESSAGE + "}"))
expect("agent events with two keys are dropped", server.agent_event(json.dumps({"audio": "A", "said": {}})) is None)
expect("a long caption is cut", len(server.agent_event(json.dumps({"said": {"role": "user", "text": "a" * 9999}}))["said"]["text"]) == 2000)

# ---------- the agent refuses ----------
use(FakeAgentSocket(refuse=403))
with connect() as ws:
    first, second = json.loads(ws.receive_text()), json.loads(ws.receive_text())
expect("the agent refusing the token: the page is told to sign in again",
       first == {"signedOut": True} and second == {"ended": "The agent didn't take the call."} and me.voice_open is False)

print("FAILURES:", bad)
sys.exit(1 if bad else 0)
