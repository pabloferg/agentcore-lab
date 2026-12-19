"""Prototype 1 - a travel-helper agent on AgentCore Runtime.

What this teaches:
- @app.entrypoint: the one function Runtime calls for every invocation.
- Sessions: Runtime gives each session_id its own isolated microVM, and the
  same session_id lands back on the same warm process (so the in-process agent
  cache below works within a session - but it is NOT durable memory; that's P2).
- Streaming: yielding events turns the response into a server-sent-event stream.
- Observability: logs and OpenTelemetry traces are on by default (see README).
"""
from functools import lru_cache

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent

from model.load import load_model
from parse import parse_payload
from tools import ALL_TOOLS

SYSTEM_PROMPT = (
    "You are a concise travel helper. Use your tools for anything involving the "
    "current time, date arithmetic or unit conversions - never guess those. "
    "Answer in two or three sentences."
)


@lru_cache(maxsize=128)
def _get_agent(session_id: str) -> Agent:
    """One agent per session, kept in the process so a session keeps its chat history."""
    return Agent(model=load_model(), system_prompt=SYSTEM_PROMPT, tools=ALL_TOOLS)


app = BedrockAgentCoreApp()
log = app.logger


@app.entrypoint
async def invoke(payload, context):
    session_id = getattr(context, "session_id", None) or "local-session"
    prompt, actor_id = parse_payload(payload)
    log.info("session=%s actor=%s", session_id, actor_id)

    agent = _get_agent(session_id)
    async for event in agent.stream_async(prompt):
        if not isinstance(event, dict) or "event" not in event:
            continue
        cbs = event["event"].get("contentBlockStart")
        if cbs is not None and not cbs.get("start"):
            continue
        yield event


if __name__ == "__main__":
    app.run()
