"""Prototype 2 - the P1 travel helper plus AgentCore Memory.

What's new compared with P1:
- Short-term memory: every message is saved to AgentCore Memory as an "event", filed
  under the user (actor_id) and the session. If the microVM restarts, the session's
  conversation is loaded back from Memory instead of being lost.
- Long-term memory: in the background, AgentCore Memory reads those events and extracts
  preferences and facts about each user (the strategies in agentcore.json). Before each
  answer, the ones relevant to the new message are looked up and added to it.
- The deploy creates the Memory, gives this runtime permission to use it and passes its
  ID in the environment variable below. Without that variable (e.g. `agentcore dev`
  before the first deploy) the agent runs without memory, exactly like P1.

SECURITY: actor_id comes from the caller's payload. That's acceptable only while the
caller is trusted (today: IAM, i.e. you). Once other people can call the agent (P3),
actor_id must come from their verified sign-in, never from the payload - otherwise anyone
could claim to be "alice" and read alice's memories.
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
from tools import ALL_TOOLS

# NEW: set by the deploy as MEMORY_<memory name in agentcore.json, upper case>_ID
# (see AgentCoreMemory.js in @aws/agentcore-cdk; we checked it on the deployed runtime)
MEMORY_ID = os.environ.get("MEMORY_TRAVEL_MEMORY_ID")
REGION = os.environ.get("AWS_REGION", "us-east-1")
CONTEXT_TAG = "user_context"  # recalled memories arrive as <user_context>...</user_context>

# NEW: actor_id becomes part of a storage path (/users/{actorId}/...), so only allow plain
# names. A value like "mallory/../alice" must never reach Memory.
ACTOR_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")

SYSTEM_PROMPT = (
    "You are a concise travel helper. Use your tools for anything involving the "
    "current time, date arithmetic or unit conversions - never guess those. "
    # NEW: the model doesn't know today's date (it guessed 2025 and 2026 on 7 Dec 2026),
    # so make it look the date up before any question relative to today.
    "You don't know today's date. Before answering anything relative to today "
    "('this year', 'next birthday', 'in 3 weeks', 'how long until'), call current_time "
    "first (use UTC if you don't know the user's time zone) and never assume the year. "
    # NEW: tell the model what the recalled memories are and how to use them
    f"A message may start with <{CONTEXT_TAG}>: things you remember about this user "
    "from earlier conversations. Use them naturally (for example their preferred units "
    "or their birthday), but don't list them unless asked. "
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
    return Agent(model=load_model(), system_prompt=SYSTEM_PROMPT, tools=ALL_TOOLS,
                 session_manager=session_manager)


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


app = BedrockAgentCoreApp()
log = app.logger


@app.entrypoint
async def invoke(payload, context):
    session_id = getattr(context, "session_id", None) or "local-session"
    prompt, actor_id = parse_payload(payload)
    if not ACTOR_ID_PATTERN.fullmatch(actor_id):  # NEW: fail closed on odd user IDs
        raise ValueError("actorId must be 1-64 letters, digits, '-' or '_'")
    log.info("session=%s actor=%s memory=%s", session_id, actor_id, "on" if MEMORY_ID else "off")

    agent = _get_agent(session_id, actor_id)
    first_new = len(agent.messages)  # NEW: remember where this turn's messages start
    sent_recalled = False
    async for event in agent.stream_async(prompt):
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
