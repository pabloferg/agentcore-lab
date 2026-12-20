# P1: Travel helper on AgentCore Runtime

**Goal:** understand what Runtime does for you and what it doesn't.

```
p01hello/
├── agentcore/agentcore.json   ← the project: what gets deployed (1 runtime, nothing else yet)
├── agentcore/cdk/             ← generated CDK that turns agentcore.json into AWS resources
├── app/agent/
│   ├── main.py                ← @app.entrypoint: the function Runtime calls
│   ├── tools.py               ← four @tool functions the model can call (time, days, units, date facts)
│   ├── model/load.py          ← which Bedrock model (Claude Sonnet via global inference profile)
│   └── parse.py               ← validates the JSON payload
└── ui/chat.py                 ← a local chat page for the deployed agent (not deployed itself)
```

## How it fits together

```mermaid
flowchart LR
    subgraph RT["AgentCore Runtime (AWS)"]
        VM["one microVM per session<br/>runs main.py"]
    end
    You["You<br/>agentcore invoke or chat page"] -- "signed with your IAM login" --> VM
    VM -- "each model call" --> Claude["Claude model<br/>(Bedrock)"]
    VM -- "logs and traces" --> CW["CloudWatch"]
```

Only callers with IAM permissions in your account can reach the runtime. There's no public URL.
Each session gets its own microVM. That's why a new session starts with no memory of the chat (P2 fixes this).

## The agent loop: what happens inside one request

```mermaid
sequenceDiagram
    participant U as You
    participant A as Agent (main.py)
    participant C as Claude model
    participant T as Tools (tools.py)
    U->>A: "Convert 26 C to F and tell me the time in Madrid"
    A->>C: prompt + tool descriptions (from the docstrings)
    C-->>A: call convert_units AND current_time
    A->>T: run both
    T-->>A: results
    A->>C: whole conversation so far + results
    C-->>A: final answer (end_turn)
    A-->>U: streamed answer
```

Every model call resends the whole conversation. That's why tokens grow with each turn.
In the traces, each trip to the model is a span (see step 4).

## Steps

```bash
cd p01hello
export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1
(cd app/agent && uv sync)            # Python venv for the agent
(cd agentcore/cdk && npm install)    # CDK dependencies (left out of the zip)

# 1. Run locally. The agent runs on your laptop but calls Bedrock in your account.
agentcore dev                       # starts http://localhost:8080 (leave running)
# in a second terminal:
agentcore invoke --local --runtime agent --payload '{"prompt":"What time is it in Tokyo, and how many days until 1 Jan 2027?"}'

# Optional: the Agent Inspector web UI shows each tool call and trace
agentcore dev --mode browser

# 2. Deploy to AgentCore Runtime (first run also bootstraps CDK in the account; takes a few minutes)
agentcore deploy
agentcore status

# 3. Invoke the deployed agent
agentcore invoke --runtime agent --payload '{"prompt":"Convert 26 C to F and tell me the time in Madrid"}'

# 4. Look at what happened
agentcore logs runtime --name agent --since 15m
agentcore traces runtime list
```

## Experiments (this is where the learning happens)

1. **Sessions.** Invoke twice with the same session ID (it must be at least 33 characters),
   e.g. `--session-id trip-planning-session-000000000001`.
   First: "I'm flying to Tokyo on 2026-12-20". Second: "How many days away is my flight?"
   It remembers. Now use a different session ID: it forgets.
   *Why:* each session gets its own isolated microVM, and the conversation only lives in
   that process's memory. When the session ends or times out, it's gone. That's the problem P2 fixes.
2. **Tool docstrings are the interface.** Remove the `Args:` section from `convert_units` and ask
   for "5 stone in kg". Watch how the model's behaviour changes. Then add stone support yourself.
3. **Traces.** In the CloudWatch console, open **GenAI Observability** (or use `agentcore traces runtime get`).
   Find the model call, the tool calls and the token counts for one request.
4. **Failure.** Ask for the time in "Atlantis". The tool returns a polite error and the model recovers.
   Then make `current_time` raise an exception instead and see what Runtime and the logs show.

## What it costs

- **The model:** Claude Sonnet 4.6 at $3 / $15 per million tokens in / out, about 1–2 cents per message. A long chat
  costs more per message, because every call resends the whole conversation.
- **Runtime:** billed per second while the agent works. An idle agent costs close to nothing.
- **Logs and traces:** CloudWatch, pennies for a lab.

Set the budget alert (see the README) before you deploy.

## Security and personal data

- **Who can call it:** only IAM users and roles in your account that have permission. There's no public URL and no
  sign-in of its own yet: P3 adds one.
- **The role:** the agent's role may call any Bedrock model. Narrow it to the one in use before anything real.
- **What's stored:** the chat lives only in the session's microVM and is gone when the session ends. The traces keep
  your prompts and replies, in us-east-1, and AWS creates the agent's log group with no expiry (P3 shows how to set
  one). Use made-up details.

## What to take away

- Runtime = serverless hosting built for agents: session isolation, long-running requests, streaming, scaling.
- The agent code is plain Strands. The AgentCore-specific code is about 5 lines (`BedrockAgentCoreApp`,
  `@app.entrypoint`). Little lock-in at the code level. The lock-in comes later, with Memory, Gateway and Identity.
- Observability comes for free, through OpenTelemetry into CloudWatch.

## Clean up

The goal: when you're done with P1, leave nothing of it in AWS, and be able to see that for yourself.

An idle P1 agent costs close to nothing (Runtime bills per second of use), so there's no rush. But removing what you're
not using is a good habit. It also means fewer things in your account that someone could misuse. From the lab's top
folder:

```bash
./cleanup.py p01hello --check   # lists what P1 still has in AWS; changes nothing
./cleanup.py p01hello           # lists it, asks you to type "p01hello", deletes exactly that, then checks again
```

What it removes:
- **The stack AgentCore-p01hello-default**: the Runtime and its IAM role.
- **The agent's log group** `/aws/bedrock-agentcore/runtimes/p01hello_...` and its **workload identity** (the name
  the agent uses to prove who it is to other services). The Runtime creates both itself, not the stack, so they're
  handled separately (in practice the identity goes with the Runtime).

What it leaves:
- Everything on your laptop: `agentcore deploy` in `p01hello/` brings the agent back.
- The **CDKToolkit** stack and its bucket, made by your first deploy's bootstrap. Every module uses them, so they
  go in the course's final clean-up (see the README).

It only works on the account P1 was deployed to (from `agentcore/aws-targets.json`), and stops if you're signed in
to a different one. It never says "nothing left" unless every check worked. The same script works for every module.
