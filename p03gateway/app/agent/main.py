"""Prototype 3 - the P2 travel helper (Memory) plus tools served by an AgentCore Gateway.

What's new compared with P2:
- A Gateway (agentcore.json, "tools") exposes tools over MCP, the standard protocol for
  agents to discover and call tools. The first tool, convert_currency, is a Lambda function
  (app/tools/currency) that fetches live exchange rates. The agent doesn't contain that code:
  it asks the Gateway which tools exist and calls them through it (see gateway.py).
- The local tools from P1 (time, days, units, date facts) stay as they are, so the model
  sees both kinds side by side.
- Charts: the Gateway's rate_history tool fetches numbers, and the local show_chart tool
  (local_tools/charts.py) puts a chart on the chat page. The model only describes the chart as data;
  this file sends the checked description to the page as a {"chart": ...} event.

- Sign-in: callers must send a Cognito token, and the user ID (actor_id, which decides whose
  memories are used) is taken from that token (sign_in.py). The payload can't choose it.
"""
import os
import re
from functools import lru_cache

from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig, RetrievalConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent

from model.load import load_model
from parse import parse_payload
from sign_in import NotSignedIn, user_id  # NEW
from gateway import GATEWAY_URL, gateway_tools  # NEW
from local_tools.basics import ALL_TOOLS  # P1's tools.py, moved in P3
from local_tools.charts import check_chart, show_chart  # NEW

# NEW: set by the deploy as MEMORY_<memory name in agentcore.json, upper case>_ID
# (see AgentCoreMemory.js in @aws/agentcore-cdk; we checked it on the deployed runtime)
MEMORY_ID = os.environ.get("MEMORY_TRAVEL_MEMORY_ID")
REGION = os.environ.get("AWS_REGION", "us-east-1")
CONTEXT_TAG = "user_context"  # recalled memories arrive as <user_context>...</user_context>

# NEW: actor_id becomes part of a storage path (/users/{actorId}/...), so only allow plain
# names. A value like "mallory/../alice" must never reach Memory. (Since sign-in, actor_id is
# Cognito's user ID, which always passes; the check stays as a second safety net.)
ACTOR_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")

SYSTEM_PROMPT = (
    "You are a concise travel helper. Use your tools for anything involving the "
    "current time, date arithmetic, unit conversions or exchange rates - never guess those. "
    # NEW: the model doesn't know today's date (it guessed 2025 and 2026 on 7 Dec 2026),
    # so make it look the date up before any question relative to today.
    "You don't know today's date. Before answering anything relative to today "
    "('this year', 'next birthday', 'in 3 weeks', 'how long until'), call current_time "
    "first (use UTC if you don't know the user's time zone) and never assume the year. "
    # NEW: tell the model what the recalled memories are and how to use them
    f"A message may start with <{CONTEXT_TAG}>: things you remember about this user "
    "from earlier conversations. Use them naturally (for example their preferred units "
    "or their birthday), but don't list them unless asked. "
    # NEW in P3: Memory also saves old conversions, and a rate is only true for one day
    "Never take exchange rates or converted amounts from <user_context>: they are out of "
    "date. Always get them from your tools. "
    # NEW: charts
    "When the user asks how something changed over time or wants numbers compared, get the "
    "numbers with a tool and call show_chart, then summarise in words. "
    "Answer in two or three sentences."
)

# NEW: where to look for long-term memories before each answer. The keys must match the
# namespaceTemplates in agentcore.json. top_k = at most 5 memories per namespace;
# relevance_score = ignore memories that match the new message too weakly (0 to 1).
RETRIEVAL = {
    "/users/{actorId}/preferences": RetrievalConfig(top_k=5, relevance_score=0.2),
    "/users/{actorId}/facts": RetrievalConfig(top_k=5, relevance_score=0.2),
}


@lru_cache(maxsize=128)
def _get_agent(session_id: str, actor_id: str) -> Agent:
    """One agent per session and user. With Memory, it also saves and reloads the chat."""
    session_manager = None
    if MEMORY_ID:
        config = AgentCoreMemoryConfig(
            memory_id=MEMORY_ID,
            session_id=session_id,
            actor_id=actor_id,
            retrieval_config=RETRIEVAL,
            context_tag=CONTEXT_TAG,
        )
        session_manager = AgentCoreMemorySessionManager(config, region_name=REGION)
    # NEW: local tools plus whatever the Gateway offers (fetched over MCP when the agent starts)
    return Agent(model=load_model(), system_prompt=SYSTEM_PROMPT,
                 tools=[*ALL_TOOLS, show_chart, *gateway_tools()], session_manager=session_manager)


def _recalled(agent: Agent, since: int) -> list[str]:
    """NEW: the memories that were added to the newest user message, for the chat page."""
    for message in agent.messages[since:]:
        if message.get("role") != "user":
            continue
        for block in message.get("content", []):
            text = block.get("text", "")
            if text.startswith(f"<{CONTEXT_TAG}>"):
                inner = text.removeprefix(f"<{CONTEXT_TAG}>").removesuffix(f"</{CONTEXT_TAG}>")
                return [line.strip() for line in inner.splitlines() if line.strip()]
    return []


def _charts(message: dict, pending: dict) -> list[dict]:
    """NEW: charts to send to the page, from one finished message of the conversation.

    The model's message holds the show_chart call (toolUse, with its input); the next message
    holds the result (toolResult). Only calls that succeeded are sent, after checking again.
    """
    charts = []
    for block in message.get("content", []):
        if (use := block.get("toolUse")) and use.get("name") == "show_chart":
            pending[use["toolUseId"]] = use.get("input") or {}
        elif (result := block.get("toolResult")) and result.get("toolUseId") in pending:
            args = pending.pop(result["toolUseId"])
            if result.get("status") == "success":
                try:
                    charts.append(check_chart(args.get("chart_type"), args.get("title"), args.get("series"),
                                              args.get("x_label", ""), args.get("y_label", "")))
                except ValueError:
                    pass  # can't happen after a successful call, but never send an unchecked chart
    return charts


app = BedrockAgentCoreApp()
log = app.logger


@app.entrypoint
async def invoke(payload, context):
    session_id = getattr(context, "session_id", None) or "local-session"
    # NEW: the user is whoever the verified sign-in token says, never what the payload claims
    try:
        actor_id = user_id(getattr(context, "request_headers", None))
    except NotSignedIn as reason:
        log.warning("refused: %s", reason)
        raise PermissionError("Sign in to use this agent") from None
    if not ACTOR_ID_PATTERN.fullmatch(actor_id):  # fail closed on odd user IDs
        raise ValueError("unexpected user ID")
    prompt = parse_payload(payload)
    log.info("session=%s actor=%s memory=%s gateway=%s", session_id, actor_id,
             "on" if MEMORY_ID else "off", "on" if GATEWAY_URL else "off")

    agent = _get_agent(session_id, actor_id)
    first_new = len(agent.messages)  # NEW: remember where this turn's messages start
    sent_recalled = False
    pending_charts = {}  # NEW: show_chart calls waiting for their result
    async for event in agent.stream_async(prompt):
        if isinstance(event, dict) and "message" in event:  # NEW: a finished message
            for chart in _charts(event["message"], pending_charts):
                yield {"chart": chart}
            continue
        if not isinstance(event, dict) or "event" not in event:
            continue
        cbs = event["event"].get("contentBlockStart")
        if cbs is not None and not cbs.get("start"):
            continue
        if not sent_recalled:
            # NEW: by the time the model starts answering, the memories have been looked
            # up, so tell the caller what was recalled (an extra event the chat page shows).
            sent_recalled = True
            yield {"recalled": _recalled(agent, first_new), "memory": bool(MEMORY_ID)}
        yield event


if __name__ == "__main__":
    app.run()
