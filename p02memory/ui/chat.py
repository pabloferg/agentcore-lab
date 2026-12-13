"""A local chat page for the deployed P2 agent (P1's travel helper plus Memory).

Runs on your laptop (http://localhost:8501) and calls the agent in AWS with your
own AWS credentials, the same way `agentcore invoke --runtime agent` does.
Nothing here is deployed, so only you can use it.

New in P2: a "who are you" box (sent to the agent as actorId, so Memory knows whose
memories to save and look up) and a 🧠 box above each reply showing what was recalled.

Run it from this folder:  uv run streamlit run chat.py
"""
import json
import os
import re
import time
import uuid

import boto3
import streamlit as st
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

PROFILE = os.environ.get("AWS_PROFILE", "ai-analyst-sandbox")
REGION = os.environ.get("AWS_REGION", "us-east-1")
RUNTIME_NAME = "p02memory_default_agent"  # the name `agentcore deploy` gave the runtime
# NEW: same rule as the agent's ACTOR_ID_PATTERN. Checking here only gives a friendlier
# message; the real check is the agent's, because a page can always be bypassed.
ACTOR_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


@st.cache_resource
def aws_clients():
    session = boto3.Session(profile_name=PROFILE, region_name=REGION)
    control = session.client("bedrock-agentcore-control")  # manages runtimes (list, create...)
    data = session.client("bedrock-agentcore", config=Config(read_timeout=300))  # talks to them
    return control, data


@st.cache_resource
def runtime_arn() -> str:
    """Look up the runtime's ARN by name, so a redeploy doesn't need a code change."""
    control, _ = aws_clients()
    kwargs = {}
    while True:
        page = control.list_agent_runtimes(**kwargs)
        for runtime in page["agentRuntimes"]:
            if runtime["agentRuntimeName"] == RUNTIME_NAME:
                return runtime["agentRuntimeArn"]
        if not page.get("nextToken"):
            raise RuntimeError(f"No runtime called {RUNTIME_NAME} in {REGION}. Is it deployed?")
        kwargs["nextToken"] = page["nextToken"]


def show_memory(box, memory: dict):
    """NEW: the 🧠 box above a reply: what Memory recalled for this message."""
    with box.container():
        if not memory.get("memory"):
            st.caption("🧠 Memory is off (the agent has no memory ID), so it behaves like P1.")
        elif not memory.get("recalled"):
            st.caption("🧠 Nothing recalled for this message.")
        else:
            with st.expander(f"🧠 Recalled {len(memory['recalled'])} memories", expanded=True):
                for item in memory["recalled"]:
                    st.text(item)  # st.text shows it as plain text, never as HTML or links


def ask_agent(prompt: str, stats: dict, memory_box):
    """Send one message and yield the reply as it streams in, plus a line per tool call."""
    _, data = aws_clients()
    response = data.invoke_agent_runtime(
        agentRuntimeArn=runtime_arn(),
        runtimeSessionId=st.session_state.session_id,
        # NEW: actorId tells the agent whose memories to use
        payload=json.dumps({"prompt": prompt, "actorId": st.session_state.actor_id}).encode(),
    )
    tool_name, tool_input = None, ""
    # The reply is the same stream of `data: {...}` lines you saw with `agentcore invoke`.
    for line in response["response"].iter_lines():
        if not line.startswith(b"data: "):
            continue
        message = json.loads(line[len(b"data: "):])
        if not isinstance(message, dict):
            continue
        if "recalled" in message:  # NEW: the extra event our agent sends before the answer
            stats["memory"] = message
            show_memory(memory_box, message)
            continue
        if "error" in message:
            yield f"\n\n⚠️ The agent hit an error: {message['error']}"
            continue
        event = message.get("event", {})
        if start := event.get("contentBlockStart", {}).get("start", {}).get("toolUse"):
            tool_name, tool_input = start["name"], ""
        elif delta := event.get("contentBlockDelta", {}).get("delta"):
            if "text" in delta:
                yield delta["text"]
            elif "toolUse" in delta:
                tool_input += delta["toolUse"].get("input", "")
        elif "contentBlockStop" in event and tool_name:
            yield f"\n\n> 🔧 `{tool_name}({tool_input})`\n\n"
            tool_name = None
        elif usage := event.get("metadata", {}).get("usage"):
            stats["model_calls"] += 1
            stats["tokens"] += usage["totalTokens"]


def new_chat():
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.messages = []


st.set_page_config(page_title="Travel helper with memory", page_icon="🧳")
st.title("🧳 Travel helper, now with memory")
st.caption(f"Chatting with the deployed agent `{RUNTIME_NAME}` in {REGION}, as AWS profile `{PROFILE}`.")

if "session_id" not in st.session_state:
    new_chat()

with st.sidebar:
    # NEW: who you are. Changing it starts a new chat, so one conversation never mixes two users.
    st.subheader("Who are you?")
    st.text_input("User ID (sent as actorId)", value="alice", key="actor_id", on_change=new_chat)
    actor_ok = bool(ACTOR_ID_PATTERN.fullmatch(st.session_state.actor_id))
    if not actor_ok:
        st.error("Use 1-64 letters, digits, '-' or '_', starting with a letter or digit.")
    st.write(
        "Memory files everything under this ID. Tell the agent something as `alice`, "
        "start a new chat and see if it remembers; then try as `bob`."
    )
    st.subheader("Session")
    st.code(st.session_state.session_id, language=None)
    st.write(
        "Same session = same conversation. A new chat starts a new session: the "
        "conversation starts empty, but long-term memories about you can still be recalled."
    )
    if st.button("New chat (new session)"):
        new_chat()
        st.rerun()

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        if "memory" in message:
            show_memory(st.empty(), message["memory"])
        st.markdown(message["content"])
        if "caption" in message:
            st.caption(message["caption"])

if prompt := st.chat_input("Ask about times, dates, unit conversions or date facts", disabled=not actor_ok):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        stats = {"model_calls": 0, "tokens": 0, "memory": None}
        started = time.monotonic()
        memory_box = st.empty()  # NEW: a placeholder above the reply, filled in by show_memory
        try:
            reply = st.write_stream(ask_agent(prompt, stats, memory_box))
        except (BotoCoreError, ClientError) as error:
            st.error(f"{error}\n\nIf your AWS sign-in has expired, run `aws login --profile {PROFILE}` and try again.")
            st.stop()
        calls = stats["model_calls"]
        caption = f"{time.monotonic() - started:.1f} s · {calls} model call{'' if calls == 1 else 's'} · {stats['tokens']:,} tokens"
        st.caption(caption)
    entry = {"role": "assistant", "content": reply, "caption": caption}
    if stats["memory"]:
        entry["memory"] = stats["memory"]
    st.session_state.messages.append(entry)
