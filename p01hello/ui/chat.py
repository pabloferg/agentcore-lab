"""A local chat page for the deployed P1 agent.

Runs on your laptop (http://localhost:8501) and calls the agent in AWS with your
own AWS credentials, the same way `agentcore invoke --runtime agent` does.
Nothing here is deployed, so only you can use it.

Run it from this folder:  uv run streamlit run chat.py
"""
import json
import os
import time
import uuid

import boto3
import streamlit as st
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

PROFILE = os.environ.get("AWS_PROFILE", "ai-analyst-sandbox")
REGION = os.environ.get("AWS_REGION", "us-east-1")
RUNTIME_NAME = "p01hello_default_agent"  # the name `agentcore deploy` gave the runtime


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


def ask_agent(prompt: str, stats: dict):
    """Send one message and yield the reply as it streams in, plus a line per tool call."""
    _, data = aws_clients()
    response = data.invoke_agent_runtime(
        agentRuntimeArn=runtime_arn(),
        runtimeSessionId=st.session_state.session_id,
        payload=json.dumps({"prompt": prompt}).encode(),
    )
    tool_name, tool_input = None, ""
    # The reply is the same stream of `data: {...}` lines you saw with `agentcore invoke`.
    for line in response["response"].iter_lines():
        if not line.startswith(b"data: "):
            continue
        message = json.loads(line[len(b"data: "):])
        if not isinstance(message, dict):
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


st.set_page_config(page_title="Travel helper", page_icon="🧳")
st.title("🧳 Travel helper")
st.caption(f"Chatting with the deployed agent `{RUNTIME_NAME}` in {REGION}, as AWS profile `{PROFILE}`.")

if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.messages = []

with st.sidebar:
    st.subheader("Session")
    st.code(st.session_state.session_id, language=None)
    st.write(
        "Same session = same microVM, so the agent remembers this chat. "
        "A new session gets a fresh microVM that knows nothing (experiment 1)."
    )
    if st.button("New chat (new session)"):
        st.session_state.session_id = str(uuid.uuid4())
        st.session_state.messages = []
        st.rerun()

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        if "caption" in message:
            st.caption(message["caption"])

if prompt := st.chat_input("Ask about times, dates, unit conversions or date facts"):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        stats = {"model_calls": 0, "tokens": 0}
        started = time.monotonic()
        try:
            reply = st.write_stream(ask_agent(prompt, stats))
        except (BotoCoreError, ClientError) as error:
            st.error(f"{error}\n\nIf your AWS sign-in has expired, run `aws login --profile {PROFILE}` and try again.")
            st.stop()
        calls = stats["model_calls"]
        caption = f"{time.monotonic() - started:.1f} s · {calls} model call{'' if calls == 1 else 's'} · {stats['tokens']:,} tokens"
        st.caption(caption)
    st.session_state.messages.append({"role": "assistant", "content": reply, "caption": caption})
