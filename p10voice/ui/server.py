"""The chat page's local server (NEW in P3, replaces the Streamlit page).

Runs on your laptop only (http://localhost:8501) and does three jobs:
1. Sign-in with Cognito (the OAuth "authorization code" flow with PKCE and a client secret):
   /login sends the browser to Cognito's sign-in page; Cognito sends it back to /oauth2callback
   with a one-time code, which this server swaps for tokens.
2. Keeps the tokens here, in memory. The browser only gets a random session cookie that its
   scripts can't read ("backend for frontend"), so even a bad script in the page can't steal them.
3. Passes your messages to the agent in AWS with the access token, and streams the reply back.

The page itself (static/) is plain HTML, CSS and JavaScript. Run setup_sign_in.py once first, then:

    uv run python server.py

Restarting the server forgets every session: just sign in again.
"""
import base64
import contextlib
import math
import hashlib
import json
import logging
import os
import secrets
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlencode

import asyncio
import binascii

import httpx
import jwt
import uvicorn
import websockets  # NEW in P10: the voice call's connection to the agent
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.websockets import WebSocket
from starlette.staticfiles import StaticFiles

from costs import ReplyMeter  # NEW: live cost estimate
from attachments import MAX_BODY_BYTES, BadFile, check_csv  # NEW in P4: CSV upload

HERE = Path(__file__).parent
# Must match CHAT_PAGE_URL in agentcore/cdk/lib/cdk-stack.ts: Cognito only returns users to that address.
PAGE_URL = "http://localhost:8501"
PORT = 8501
COOKIE = "travel_session"
MAX_PROMPT = 4000  # characters per message
PENDING_LOGIN_SECONDS = 300  # a sign-in must finish within 5 minutes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("chat")
logging.getLogger("httpx").setLevel(logging.WARNING)  # no line per request to Cognito or the agent


def load_settings() -> dict:
    """Settings from .env.local (written by setup_sign_in.py). Refuse to start without them."""
    path = HERE / ".env.local"
    if not path.exists():
        sys.exit("No .env.local. Run:  AWS_PROFILE=<your-profile> uv run python setup_sign_in.py")
    settings = {}
    for line in path.read_text().splitlines():
        if line.strip() and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            settings[key.strip()] = value.strip()
    needed = ["AWS_REGION", "AGENT_RUNTIME_ARN", "COGNITO_DISCOVERY_URL", "COGNITO_CLIENT_ID", "COGNITO_CLIENT_SECRET"]
    if missing := [k for k in needed if not settings.get(k)]:
        sys.exit(f".env.local is missing {missing}. Run setup_sign_in.py again.")
    return settings


SETTINGS = load_settings()
CLIENT_ID = SETTINGS["COGNITO_CLIENT_ID"]
CLIENT_AUTH = (CLIENT_ID, SETTINGS["COGNITO_CLIENT_SECRET"])
# Cognito publishes its addresses (sign-in page, token exchange, public keys...) in one document
COGNITO = httpx.get(SETTINGS["COGNITO_DISCOVERY_URL"], timeout=10).raise_for_status().json()
COGNITO_KEYS = jwt.PyJWKClient(COGNITO["jwks_uri"], cache_keys=True)
AGENT_URL = (
    f"https://bedrock-agentcore.{SETTINGS['AWS_REGION']}.amazonaws.com/runtimes/"
    f"{quote(SETTINGS['AGENT_RUNTIME_ARN'], safe='')}/invocations"
)
# NEW in P5 step 7: the agent's named endpoints (agentcore.json). "prod" is pinned to a tested
# version; "staging" gets a new version first. DEFAULT is never used: it follows every deploy.
# The browser may only pick a name from this list, never type its own.
ENDPOINTS = ("prod", "staging")


@dataclass
class Session:
    """One signed-in browser. Lives only in this server's memory."""
    username: str
    access_token: str
    refresh_token: str
    expires_at: float
    chat_id: str = field(default_factory=lambda: new_chat_id())
    endpoint: str = ENDPOINTS[0]  # NEW in P5 step 7: which version of the agent this browser talks to
    voice_open: bool = False  # NEW in P10: one voice call at a time per browser
    chat_cost: float = 0.0  # estimated $ for this chat, and since sign-in (see costs.py)
    total_cost: float = 0.0

    def expired(self) -> bool:
        return time.time() > self.expires_at - 30  # 30 s early, so a request never arrives expired


SESSIONS: dict[str, Session] = {}  # cookie value -> session
PENDING: dict[str, dict] = {}  # sign-ins in progress: state -> PKCE verifier, nonce, start time


def new_chat_id() -> str:
    # The agent's session ID: chosen here, never by the browser. AgentCore needs 33+ characters.
    return f"chat-{secrets.token_hex(16)}"


def current(request: Request) -> Session | None:
    session = SESSIONS.get(request.cookies.get(COOKIE, ""))
    if session and session.expired():
        SESSIONS.pop(request.cookies.get(COOKIE, ""), None)
        return None
    return session


def same_origin(request: Request) -> bool:
    """Blocks other websites from making your browser post here (cross-site request forgery)."""
    return request.headers.get("origin") == PAGE_URL


# ---------- sign-in ----------

async def login(request: Request) -> Response:
    now = time.time()
    for state in [s for s, p in PENDING.items() if now - p["started"] > PENDING_LOGIN_SECONDS]:
        PENDING.pop(state, None)
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    PENDING[state] = {"verifier": verifier, "nonce": nonce, "started": now}
    # PKCE: send a hash of a random secret now; show the secret itself when swapping the code
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": f"{PAGE_URL}/oauth2callback",
        "scope": "openid profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return RedirectResponse(f"{COGNITO['authorization_endpoint']}?{query}", status_code=303)


async def callback(request: Request) -> Response:
    params = request.query_params
    pending = PENDING.pop(params.get("state", ""), None)  # one use only
    if params.get("error"):
        log.warning("sign-in failed at Cognito: %s", params.get("error"))
        return RedirectResponse("/?signin=failed", status_code=303)
    if not pending or time.time() - pending["started"] > PENDING_LOGIN_SECONDS or not params.get("code"):
        # Unknown or old sign-in: started before this server restarted, took too long, or not started here
        log.warning("sign-in refused: this server didn't start it, or it took over %d minutes", PENDING_LOGIN_SECONDS // 60)
        return RedirectResponse("/?signin=retry", status_code=303)
    async with httpx.AsyncClient(timeout=10) as http:
        response = await http.post(COGNITO["token_endpoint"], auth=CLIENT_AUTH, data={
            "grant_type": "authorization_code", "code": params["code"],
            "redirect_uri": f"{PAGE_URL}/oauth2callback", "code_verifier": pending["verifier"],
        })
    if response.status_code != 200:
        log.warning("code exchange refused: HTTP %s", response.status_code)
        return RedirectResponse("/?signin=failed", status_code=303)
    tokens = response.json()
    try:  # the ID token says who signed in; check it was really made by Cognito for us
        claims = jwt.decode(
            tokens["id_token"], COGNITO_KEYS.get_signing_key_from_jwt(tokens["id_token"]).key,
            algorithms=["RS256"], audience=CLIENT_ID, issuer=COGNITO["issuer"],
            options={"require": ["exp", "iat", "sub", "nonce"]},
        )
    except (jwt.PyJWTError, KeyError) as error:
        log.warning("ID token rejected: %s", type(error).__name__)
        return RedirectResponse("/?signin=failed", status_code=303)
    if claims.get("token_use") != "id" or not secrets.compare_digest(claims["nonce"], pending["nonce"]):
        return RedirectResponse("/?signin=failed", status_code=303)

    session_id = secrets.token_urlsafe(32)
    SESSIONS[session_id] = Session(
        username=claims.get("cognito:username", "you"), access_token=tokens["access_token"],
        refresh_token=tokens.get("refresh_token", ""), expires_at=time.time() + int(tokens.get("expires_in", 3600)),
    )
    log.info("signed in: %s", SESSIONS[session_id].username)
    page = RedirectResponse("/", status_code=303)
    # httponly: page scripts can't read it; samesite=lax: other sites can't post with it.
    # (No "secure" flag: the page is plain http on localhost, which never leaves your laptop.)
    page.set_cookie(COOKIE, session_id, httponly=True, samesite="lax", path="/", max_age=3600)
    return page


async def logout(request: Request) -> Response:
    if not same_origin(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    session = SESSIONS.pop(request.cookies.get(COOKIE, ""), None)
    if session and session.refresh_token:
        try:  # revoke the tokens at Cognito, so they stop working right away
            async with httpx.AsyncClient(timeout=10) as http:
                await http.post(COGNITO["revocation_endpoint"], auth=CLIENT_AUTH, data={"token": session.refresh_token})
        except httpx.HTTPError:
            log.warning("could not revoke the token (it still expires within the hour)")
    # Also end the sign-in at Cognito itself, or its page would sign you straight back in
    end = f"{COGNITO['end_session_endpoint']}?{urlencode({'client_id': CLIENT_ID, 'logout_uri': PAGE_URL})}"
    response = JSONResponse({"redirect": end})
    response.delete_cookie(COOKIE, path="/")
    return response


# ---------- the page's API ----------

async def me(request: Request) -> Response:
    session = current(request)
    if not session:
        return JSONResponse({"signedIn": False})
    return JSONResponse({"signedIn": True, "username": session.username,
                         "expiresAt": int(session.expires_at), "chatId": session.chat_id,
                         "endpoint": session.endpoint, "endpoints": ENDPOINTS,
                         "chatCost": session.chat_cost, "totalCost": session.total_cost})


async def new_chat(request: Request) -> Response:
    session = current(request)
    if not same_origin(request) or not session:
        return JSONResponse({"error": "signed out"}, status_code=401)
    session.chat_id = new_chat_id()
    session.chat_cost = 0.0
    return JSONResponse({"chatId": session.chat_id, "chatCost": 0.0, "totalCost": session.total_cost})


async def use_endpoint(request: Request) -> Response:
    """NEW in P5 step 7: switch this browser between prod and staging. Starts a new chat, so one
    chat never mixes two versions of the agent."""
    session = current(request)
    if not same_origin(request) or not session:
        return JSONResponse({"error": "signed out"}, status_code=401)
    try:
        name = (await read_json(request, 200)).get("endpoint")
    except Exception:
        name = None
    if name not in ENDPOINTS:
        return JSONResponse({"error": "unknown endpoint"}, status_code=400)
    session.endpoint = name
    session.chat_id = new_chat_id()
    session.chat_cost = 0.0
    log.info("%s now talks to %s", session.username, name)
    return JSONResponse({"endpoint": name, "chatId": session.chat_id, "chatCost": 0.0,
                         "totalCost": session.total_cost})


class TooBig(Exception):
    pass


async def read_json(request: Request, limit: int):
    """NEW in P4: read a JSON body, but stop as soon as it's bigger than `limit` bytes.

    Starlette's request.json() would read any size into memory first. Here a 1 GB upload is
    refused after its first 2.2 MB, whatever its Content-Length header claims.
    """
    declared = request.headers.get("content-length", "")
    if declared and (not declared.isdigit() or int(declared) > limit):
        raise TooBig
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise TooBig
    return json.loads(body)


async def chat(request: Request) -> Response:
    session = current(request)
    if not same_origin(request) or not session:
        return JSONResponse({"error": "signed out"}, status_code=401)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"error": "send JSON"}, status_code=415)
    try:
        body = await read_json(request, MAX_BODY_BYTES)
        prompt, file = body.get("prompt", ""), body.get("file")
    except TooBig:
        return JSONResponse({"error": "That's too big: files can be up to 1 MB."}, status_code=413)
    except (ValueError, AttributeError):
        prompt, file = None, None
    # NEW in P4: an optional CSV file, checked here before anything is sent to the agent
    attachment = None
    if file is not None:
        try:
            attachment = check_csv(file)
        except BadFile as reason:
            return JSONResponse({"error": str(reason)}, status_code=400)
        if isinstance(prompt, str) and not prompt.strip():
            prompt = "Have a look at the file I attached."
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT:
        return JSONResponse({"error": f"Send a message of 1 to {MAX_PROMPT} characters."}, status_code=400)
    payload = {"prompt": prompt}
    if attachment:
        payload["file"] = {"name": attachment["name"], "content": attachment["content"]}
        log.info("%s attached %s (%s rows)", session.username, attachment["name"], attachment["rows"])

    async def relay():
        """The agent's reply arrives as `data: {...}` lines (server-sent events). Pass each
        event on to the page as one JSON line, unchanged, so the page can show everything."""
        def line(event) -> bytes:
            return (json.dumps(event) + "\n").encode()

        meter, started = ReplyMeter(), time.monotonic()

        def cost_event() -> bytes:
            """NEW: one extra event at the end, added by this server (not the agent): the estimate."""
            cost = meter.estimate(time.monotonic() - started)
            session.chat_cost += cost["total"]
            session.total_cost += cost["total"]
            return line({"cost": {**cost, "chat": session.chat_cost, "session": session.total_cost}})

        headers = {
            "Authorization": f"Bearer {session.access_token}",
            "Content-Type": "application/json",
            "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": session.chat_id,
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=300)) as http:
                async with http.stream("POST", AGENT_URL, params={"qualifier": session.endpoint},
                                       headers=headers, json=payload) as reply:
                    if reply.status_code in (401, 403):
                        await reply.aread()
                        log.warning("agent refused the token: HTTP %s", reply.status_code)
                        yield line({"signedOut": True})
                        return
                    if reply.status_code != 200:
                        body = (await reply.aread())[:300].decode(errors="replace")
                        log.warning("agent error HTTP %s: %s", reply.status_code, body)
                        yield line({"error": f"The agent returned HTTP {reply.status_code}."})
                        return
                    async for raw in reply.aiter_lines():
                        if raw.startswith("data: "):
                            try:
                                event = json.loads(raw[len("data: "):])
                            except ValueError:
                                continue
                            meter.see(event)
                            yield line(event)
            yield cost_event()
        except httpx.HTTPError as error:
            log.warning("could not reach the agent: %s", type(error).__name__)
            yield line({"error": "Could not reach the agent. Check your connection and try again."})
            if meter.model_calls:  # it may have spent something before the connection dropped
                yield cost_event()

    return StreamingResponse(relay(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


async def index(request: Request) -> Response:
    return FileResponse(HERE / "static" / "index.html")


# ---------- NEW in P10: voice calls ----------
# The page opens a WebSocket here; this server opens one to the agent's /ws address with the user's token
# (kept here, never given to the page) and passes messages both ways, checking each one.
AGENT_WS_URL = (
    f"wss://bedrock-agentcore.{SETTINGS['AWS_REGION']}.amazonaws.com/runtimes/"
    f"{quote(SETTINGS['AGENT_RUNTIME_ARN'], safe='')}/ws"
)
VOICE_SECONDS = 330  # the agent ends a call at 5 minutes; this is the backstop
MAX_PAGE_MESSAGE = 50_000  # characters: 1 s of 16 kHz audio in base64 is about 43,000 (the page sends 50 ms)
MAX_AGENT_MESSAGE = 200_000
MAX_AUDIO_BYTES = 32_000


class BadVoiceMessage(ValueError):
    pass


class SignedOutDuringCall(Exception):
    pass


def page_audio(message) -> str:
    """The page may only send {"audio": "<base64 of 16-bit PCM>"}. Returns it re-encoded, or BadVoiceMessage."""
    if not isinstance(message, str) or len(message) > MAX_PAGE_MESSAGE:
        raise BadVoiceMessage("too big, or not text")
    try:
        data = json.loads(message)
        pcm = base64.b64decode(data["audio"], validate=True) if isinstance(data, dict) and set(data) == {"audio"} \
            and isinstance(data["audio"], str) else b""
    except (ValueError, binascii.Error):
        pcm = b""
    if not pcm or len(pcm) > MAX_AUDIO_BYTES or len(pcm) % 2:
        raise BadVoiceMessage("not a piece of audio")
    return json.dumps({"audio": base64.b64encode(pcm).decode()})


def agent_event(message) -> dict | None:
    """Only these events from the agent reach the page, rebuilt here with their sizes capped."""
    try:
        data = json.loads(message) if isinstance(message, str) and len(message) <= MAX_AGENT_MESSAGE else None
    except ValueError:
        return None
    if not isinstance(data, dict) or len(data) != 1:
        return None
    (key, value), = data.items()
    if key == "audio" and isinstance(value, str):
        return {"audio": value}
    if key == "said" and isinstance(value, dict) and value.get("role") in ("user", "assistant") \
            and isinstance(value.get("text"), str):
        return {"said": {"role": value["role"], "text": value["text"][:2_000]}}
    if key == "interrupted" and value is True:
        return {"interrupted": True}
    if key == "ready" and value is True:  # NEW in v4: the voice model is connected
        return {"ready": True}
    if key == "tool" and isinstance(value, list):
        return {"tool": [str(name)[:64] for name in value[:10]]}
    if key == "docs" and isinstance(value, dict) and isinstance(value.get("sources"), list):
        sources = [{"source": str(s.get("source", ""))[:100], "score": finite(s.get("score")),
                    "held": s.get("held") if s.get("held") in ("instructions", "unchecked") else None}
                   for s in value["sources"][:10] if isinstance(s, dict)]
        return {"docs": {"query": str(value.get("query", ""))[:200], "sources": sources}}
    if key == "ended" and isinstance(value, str):
        return {"ended": value[:200]}
    return None


def finite(value) -> float:
    """A score as a plain number (0 if it isn't one, or is NaN/infinite, which JSON can't carry)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def open_agent_socket(session: Session):
    """The connection to the agent, signed in as this user. A fresh agent session id for each call."""
    headers = {"Authorization": f"Bearer {session.access_token}",
               "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"voice-{secrets.token_hex(16)}"}
    return websockets.connect(f"{AGENT_WS_URL}?{urlencode({'qualifier': session.endpoint})}",
                              additional_headers=headers, max_size=MAX_AGENT_MESSAGE, open_timeout=20)


async def voice(page: WebSocket) -> None:
    session = SESSIONS.get(page.cookies.get(COOKIE, ""))
    # Only this page (another website could otherwise open a call with your cookie), only signed in.
    # Closing before accepting refuses the connection (the browser sees HTTP 403).
    if page.headers.get("origin") != PAGE_URL or not session or session.expired():
        await page.close()
        return
    await page.accept()
    if session.voice_open:  # one call at a time
        await page.send_text(json.dumps({"ended": "A call is already open in this browser."}))
        await page.close()
        return
    session.voice_open = True
    ended = "The call ended."
    agent_ended = False  # NEW in v4: the agent already told the page why the call ended (no second note)
    try:
        async with open_agent_socket(session) as agent:
            cookie = page.cookies.get(COOKIE, "")

            async def page_to_agent():
                while True:
                    message = await page.receive_text()
                    if SESSIONS.get(cookie) is not session or session.expired():  # signed out during the call
                        raise SignedOutDuringCall()
                    await agent.send(page_audio(message))

            async def agent_to_page():
                nonlocal agent_ended
                async for message in agent:
                    if event := agent_event(message):
                        await page.send_text(json.dumps(event))
                        agent_ended = agent_ended or "ended" in event

            tasks = [asyncio.create_task(page_to_agent(), name="page_to_agent"),
                     asyncio.create_task(agent_to_page(), name="agent_to_page")]
            done, _ = await asyncio.wait(tasks, timeout=VOICE_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            for task in done:  # NEW in v3: which side ended the call, and how (sizes only, no content)
                error = None if task.cancelled() else task.exception()
                log.info("%s: voice call: %s ended first (%s)", session.username, task.get_name(),
                         type(error).__name__ if error else "no error")
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if not done:
                ended = "The call reached its time limit."
            elif any(isinstance(t.exception(), BadVoiceMessage) for t in done if not t.cancelled()):
                log.warning("%s: voice call ended, the page sent something that isn't audio", session.username)
                ended = "The call ended: only sound can be sent."
            elif any(isinstance(t.exception(), SignedOutDuringCall) for t in done if not t.cancelled()):
                ended = "The call ended: you signed out."
    except websockets.InvalidStatus as error:
        status = error.response.status_code
        log.warning("voice: the agent refused the call: HTTP %s", status)
        if status in (401, 403):
            with contextlib.suppress(Exception):
                await page.send_text(json.dumps({"signedOut": True}))
        ended = "The agent didn't take the call."
    except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as error:
        log.warning("voice: connection problem: %s", type(error).__name__)
        ended = "The call ended: the connection to the agent failed."
    finally:
        session.voice_open = False
        with contextlib.suppress(Exception):
            if not (agent_ended and ended == "The call ended."):  # our own reason only if it adds something
                await page.send_text(json.dumps({"ended": ended}))
            await page.close()


# ---------- security headers for every response ----------

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class SecurityHeaders:
    """Only our own files may run or load on the page (no inline scripts, nothing from other sites)."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] += [
                    (b"content-security-policy", CSP.encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                ]
            await send(message)
        await self.app(scope, receive, send_with_headers)


app = Starlette(
    routes=[
        Route("/", index),
        Route("/login", login),
        Route("/oauth2callback", callback),
        Route("/logout", logout, methods=["POST"]),
        Route("/api/me", me),
        Route("/api/new-chat", new_chat, methods=["POST"]),
        Route("/api/endpoint", use_endpoint, methods=["POST"]),
        Route("/api/chat", chat, methods=["POST"]),
        WebSocketRoute("/api/voice", voice),  # NEW in P10
        Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
    ],
    middleware=[
        # Only answer to "localhost": stops other websites reaching this server through DNS tricks
        Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"]),
        Middleware(SecurityHeaders),
    ],
)

if __name__ == "__main__":
    print(f"Chat page: {PAGE_URL}  (Ctrl+C to stop)")
    # 127.0.0.1: reachable from this laptop only. No access log: sign-in URLs carry one-time codes.
    uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False, log_level="warning")
