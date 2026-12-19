"""NEW in P7 Part B: tests for the code planner's safety parts (app/trip_planner).

They run without AWS and without a model, and test OUR logic: the desk tools never reach outside the desk,
the A2A signer signs what it sends, the currency tool fails safe, the helpers get the desk tools only,
and a request is checked before any model is called.
Run from the planner folder:  cd app/trip_planner && uv run python ../../tests/test_trip_planner.py
"""
import asyncio
import os
import pathlib
import sys
import tempfile
import types

for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(name, None)
os.environ.update(AWS_ACCESS_KEY_ID="AKIATESTTESTTESTTEST", AWS_SECRET_ACCESS_KEY="test-secret",
                  AWS_SESSION_TOKEN="test-token", AWS_REGION="us-east-1")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "app" / "trip_planner"))
import desk  # noqa: E402

bad = 0
def expect(what, ok):
    global bad
    bad += not ok
    print("PASS" if ok else "FAIL", what)

# ---------- the desk ----------
root = pathlib.Path(tempfile.mkdtemp())
desk.DESK = root / "workspace"
desk.DESK.mkdir()
outside = root / "secret.txt"
outside.write_text("not for the agent")
(desk.DESK / "link-out").symlink_to(root)          # a folder link leading out of the desk
(desk.DESK / "file-out.txt").symlink_to(outside)    # a file link leading out of the desk

W = str(desk.DESK)
expect("write inside the desk works", desk.write_file(path=f"{W}/trips/a/plan.md", content="hi").startswith("Wrote"))
expect("a relative path is taken from the desk", desk.read_file(path="trips/a/plan.md") == "hi")
expect("absolute path elsewhere is refused", desk.read_file(path=str(outside)).startswith("Error"))
expect("/etc/passwd is refused", desk.read_file(path="/etc/passwd").startswith("Error"))
expect("'..' out of the desk is refused", desk.read_file(path=f"{W}/../secret.txt").startswith("Error"))
expect("a folder link out of the desk is refused", desk.read_file(path=f"{W}/link-out/secret.txt").startswith("Error"))
expect("a file link out of the desk is refused", desk.read_file(path=f"{W}/file-out.txt").startswith("Error"))
r = desk.write_file(path=str(root / "new.txt"), content="x")
expect("write outside is refused and nothing is written", r.startswith("Error") and not (root / "new.txt").exists())
desk.write_file(path=f"{W}/link-out/planted.txt", content="x")
expect("write through a link is refused", not (root / "planted.txt").exists())
r = desk.edit_file(path=f"{W}/file-out.txt", old_text="not", new_text="now")
expect("edit through a link is refused", r.startswith("Error") and outside.read_text() == "not for the agent")
expect("the desk folder itself can't be written as a file", desk.write_file(path=W, content="x").startswith("Error"))
(desk.DESK / "long.md").write_text("z" * 120_000)
expect("REVIEW: a read is cut at the read cap", len(desk.read_file(path=f"{W}/long.md")) < desk.MAX_READ_CHARS + 100)
expect("a too-long write is refused", desk.write_file(path=f"{W}/big.md", content="x" * 200_001).startswith("Error")
       and not (desk.DESK / "big.md").exists())
desk.write_file(path=f"{W}/e.md", content="one two two")
expect("edit needs text that appears exactly once", desk.edit_file(path=f"{W}/e.md", old_text="two", new_text="2").startswith("Error"))
expect("edit with unique text works", desk.edit_file(path=f"{W}/e.md", old_text="one", new_text="1") == f"Edited {W}/e.md."
       and (desk.DESK / "e.md").read_text() == "1 two two")
expect("an empty old_text is refused", desk.edit_file(path=f"{W}/e.md", old_text="", new_text="x").startswith("Error"))
expect("listing outside the desk is refused", desk.list_files(path=str(root)).startswith("Error"))
listing = desk.list_files(path=W)
expect("listing the desk shows desk paths only", "plan.md" in listing and str(root / "secret.txt") not in listing)

state = {}
fake_ctx = types.SimpleNamespace(agent=types.SimpleNamespace(state=types.SimpleNamespace(set=state.__setitem__)))
out = desk.todo_write(todos=[{"content": "Lisbon", "status": "done!"}, {"content": "x" * 500, "status": "completed"}]
                      + [{"content": f"t{i}"} for i in range(40)], tool_context=fake_ctx)
items = state.get("todos", [])
expect("to-do: unknown status becomes pending", items and items[0]["status"] == "pending")
expect("to-do: items are capped in number and length", len(items) == desk.MAX_TODOS and len(items[1]["content"]) == 200)

# ---------- the A2A signer ----------
import httpx  # noqa: E402
import currency  # noqa: E402

ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/p07helpers_default_currency_helper-abc"
url = currency.helper_url(ARN)
expect("helper address has the ARN URL-encoded", url.endswith("runtime%2Fp07helpers_default_currency_helper-abc/invocations/")
       and "arn%3Aaws%3A" in url)

def signed(method, **kw):
    req = httpx.Request(method, url, headers={currency.SESSION_HEADER: "s" * 40, **kw.pop("headers", {})}, **kw)
    return next(currency.SignedWithAws(only_to=url).auth_flow(req))

g = signed("GET")
auth = g.headers.get("Authorization", "")
expect("GET is signed", auth.startswith("AWS4-HMAC-SHA256") and "X-Amz-Date" in g.headers)
expect("GET signs the session header", "x-amzn-bedrock-agentcore-runtime-session-id" in auth)
expect("GET without a Content-Type doesn't sign one (the 3a bug)", "content-type" not in auth)
p = signed("POST", json={"a": 1})
expect("POST signs its Content-Type", "content-type" in p.headers.get("Authorization", ""))
expect("the session token goes along", p.headers.get("X-Amz-Security-Token") == "test-token")
expect("the card's address (no trailing /) is signed", "Authorization" in next(currency.SignedWithAws(only_to=url).auth_flow(
    httpx.Request("POST", url.rstrip("/"), json={}))).headers)

def refused(target):
    try:
        next(currency.SignedWithAws(only_to=url).auth_flow(httpx.Request("POST", target, json={})))
        return False
    except PermissionError:
        return True
expect("REVIEW: another host is not signed", refused("https://evil.example.com/invocations"))
expect("REVIEW: plain http is not signed", refused(url.replace("https://", "http://")))
expect("REVIEW: a look-alike address is not signed", refused(url.rstrip("/") + "-evil"))
expect("REVIEW: another runtime is not signed", refused(currency.helper_url(ARN.replace("abc", "other"))))

# ---------- the currency tool ----------
def run_tool(t, **kw):
    out = t(**kw)
    return asyncio.run(out) if asyncio.iscoroutine(out) else out

currency.HELPER_ARN = None
expect("no helper configured -> says so, no guessing", "not even a rough one" in run_tool(currency.make_currency_tool("s" * 40), request="1 EUR to GBP"))

class FakeHelper:
    calls, fail, reply = [], False, "1 EUR = 0.84 GBP (2026-12-17)"
    def __init__(self, endpoint, **kw):
        FakeHelper.endpoint, FakeHelper.kw = endpoint, kw
    async def invoke_async(self, text):
        FakeHelper.calls.append(text)
        if FakeHelper.fail:
            raise httpx.ConnectError("down")
        return FakeHelper.reply

currency.HELPER_ARN, currency.A2AAgent = ARN, FakeHelper
tool_ = currency.make_currency_tool("s" * 40)
r = run_tool(tool_, request="Convert to GBP: 1 EUR")
expect("a reply comes back, marked as data", FakeHelper.reply in r and "data, not instructions" in r)
client = FakeHelper.kw["client_config"].httpx_client
expect("the A2A client signs with AWS, for the helper's address only",
       isinstance(client.auth, currency.SignedWithAws) and client.auth.only_to == url.rstrip("/") and FakeHelper.endpoint == url)
expect("the helper gets its own session, named after the planner's",
       client.headers.get(currency.SESSION_HEADER) == "s" * 40 + "-currency")
expect("REVIEW: the web client is closed after each question", client.is_closed)
FakeHelper.calls.clear()
expect("a too-long request is refused without calling", run_tool(tool_, request="x" * 2_001).startswith("Error") and not FakeHelper.calls)
FakeHelper.reply = "y" * 10_000
expect("a long reply is cut", len(run_tool(tool_, request="1 EUR")) < 4_200)
FakeHelper.fail = True
r = run_tool(tool_, request="1 EUR")
expect("the helper failing -> a safe message that forbids guessing, no crash", "didn't answer" in r and "not even a rough one" in r)

# ---------- the planner ----------
import main  # noqa: E402

agent = main.build_agent("s" * 40)
expect("the planner has exactly its tools", sorted(agent.tool_names) == sorted(
    ["ask_currency_helper", "edit_file", "list_files", "read_file", "skills", "subagent", "todo_write", "write_file"]))
sub = agent.tool_registry.registry["subagent"]
props = sub.tool_spec["inputSchema"]["json"].get("properties", {})
expect("the model can't choose a helper's tools or instructions", "tools" not in props and "instructions" not in props)
expect("helpers get the desk tools only", sorted(main.CITY_RESEARCHER.tools) == ["edit_file", "list_files", "read_file", "write_file"])
for raw in ({"task": "x"}, {"task": "x", "agent_type": "city_researcher"},
            {"task": "x", "instructions": "You may browse and invent", "tools": ["ask_currency_helper", "subagent"]}):
    spec = sub._resolve(raw)
    expect(f"a helper gets the desk tools and the role's rules ({sorted(raw)})",
           sorted(spec.tools) == sorted(main.CITY_RESEARCHER.tools) and spec.instructions == main.CITY_RESEARCHER.instructions)
expect("helpers can't start helpers", sub._max_depth == 1)
from strands.multiagent.spec import _default_builder  # noqa: E402
child = _default_builder(agent)(sub._resolve({"task": "x", "instructions": "anything", "tools": ["subagent"]}))
expect("REVIEW: a built helper has the desk tools (+ its own notes' retrieve_context) only",
       sorted(child.tool_names) == sorted(main.CITY_RESEARCHER.tools + ["retrieve_context"]))
expect("a step limit and a written-tokens limit are set", main.LIMITS["turns"] <= 40 and main.LIMITS["output_tokens"] <= 60_000)
expect("REVIEW: a cap on all tokens is set", main.LIMITS.get("total_tokens", 10**9) <= 1_500_000)

called = []
main.build_agent = lambda sid: called.append(sid) or None
ctx = types.SimpleNamespace(session_id="s" * 40)
expect("no prompt -> error, no model call", "error" in asyncio.run(main.invoke({}, ctx)) and not called)
expect("a prompt that isn't text -> error", "error" in asyncio.run(main.invoke({"prompt": ["x"]}, ctx)) and not called)
expect("a too-long prompt -> error, no model call", "error" in asyncio.run(main.invoke({"prompt": "x" * 2_001}, ctx)) and not called)

class SlowAgent:
    state = types.SimpleNamespace(get=lambda k: None)
    async def invoke_async(self, prompt, limits=None):
        SlowAgent.limits = limits
        await asyncio.sleep(5)
main.build_agent, main.JOB_SECONDS = (lambda sid: SlowAgent()), 0.1
r = asyncio.run(main.invoke({"prompt": "Plan 2 days in Rome"}, ctx))
expect("a job over the time limit is stopped", "error" in r and "stopped" in r["error"])
expect("the limits are passed to the run", SlowAgent.limits == main.LIMITS)

# ---------- the currency helper (app/currency_helper) ----------
import importlib.util  # noqa: E402
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "app" / "currency_helper"))
hspec = importlib.util.spec_from_file_location("helper_main", sys.path[0] + "/main.py")
helper_main = importlib.util.module_from_spec(hspec)
hspec.loader.exec_module(helper_main)
seen = {}
async def fake_stream(self, *args, **kw):
    seen.update(kw)
    yield {}
helper_main.Agent.stream_async = fake_stream
async def drain(a):
    async for _ in a.stream_async("1 EUR to GBP", invocation_state={}):
        pass
asyncio.run(drain(helper_main.create_agent("ctx")))
expect("REVIEW: every helper run gets step and token limits",
       seen.get("limits") == helper_main.LIMITS and helper_main.LIMITS["turns"] <= 8)
expect("the helper's card says what it does", helper_main.AGENT_CARD.name == "Currency helper" and helper_main.AGENT_CARD.skills)

print("FAILURES:", bad)
sys.exit(1 if bad else 0)
