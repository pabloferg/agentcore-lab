# P7: Long tasks with helpers

**The goal:** give the agent a **big job** that takes many steps, not a quick chat reply. You ask "plan 4 days in
Lisbon and Porto", and it works like a person with a big task: it has a **desk** (a folder where it saves files
while it works), **manuals on a shelf** (skills it reads only when it needs them), and **helpers** (other agents it
hands parts of the job to). At the end you get a folder of files: a day-by-day plan, a page per city and a costs
table with real exchange rates.

We build it twice, so you see both ways AWS offers:
- **Part A, ready-made:** an AWS *harness*. You write settings, not code, and AWS runs the agent.
- **Part B, our own code:** the same job in Strands, plus one helper that lives in **its own Runtime** and is
  called over **A2A** (agent to agent). The ready-made way can't do that.

Everything from P6's chat agent stays (sign-in, tools, Memory, the Guardrail, Cedar, the judges). P6's hourly news
job stays in P6: P7 starts from P6 without it.

## The ideas, in plain words

| Term | What it is | In this lab |
|---|---|---|
| **Harness** | An agent made from settings only. AWS runs the agent loop (ask the model, run tools, repeat). | The trip **planner** (`app/planner/harness.yaml`) |
| **Workspace** (the desk) | A folder that keeps the agent's files for one session. | `/mnt/workspace`, 1 GB, wiped after 14 days unused **and on every redeploy** |
| **Skill** (a manual) | Instructions in a `SKILL.md` file. The agent sees only its name and one line until it decides to read it. | `trip-pack`: the steps, the file layout, the task for each helper |
| **Sub-agent** (a helper) | A fresh agent the main agent starts for one part of the job. It sees only the task it's given. | One helper per city |
| **To-do list** | The agent's own checklist, which it updates as it goes. | `todo_write` |
| **A2A** | A standard way for agents to call each other across services, each with its own address and "agent card". | Part B: the currency helper in its own Runtime |

## How Part A fits together

```mermaid
flowchart LR
    You["You<br/>agentcore invoke --harness planner"] -- "AWS login (IAM)" --> P
    subgraph RT["AgentCore: one session = one small VM"]
        P["Planner (harness)<br/>Sonnet 4.6, 40 steps max"]
        H1["Helper: Lisbon"]
        H2["Helper: Porto"]
        D[("Desk<br/>/mnt/workspace")]
        P -- "subagent" --> H1 & H2
        P & H1 & H2 -- "read / write / edit" --> D
    end
    S3[("Private bucket<br/>skills/trip-pack/SKILL.md")] -. "read when needed" .-> P
    P -- "@currency tools" --> G["Gateway<br/>+ P5's Cedar rules"] --> L["Currency Lambda<br/>ECB rates"]
```

## What happened on the first run

We asked: *"Plan 4 days in Lisbon and Porto for two adults who like food, history and walking. We pay in British
pounds."* It took under 2 minutes. The files it wrote are in [samples/trip-pack-run1/](samples/trip-pack-run1/).

```mermaid
sequenceDiagram
    participant P as Planner
    participant S as Skill
    participant C as Currency tool
    participant L as Helper: Lisbon
    participant O as Helper: Porto
    participant D as Desk
    P->>S: read "trip-pack"
    P->>C: 1 EUR in GBP? (0.83848, ECB, today)
    P->>P: to-do: Lisbon, Porto, costs, plan
    P->>L: research Lisbon, write lisbon.md
    L->>D: lisbon.md
    P->>O: research Porto, write porto.md
    O--xP: Bedrock busy (an error)
    P->>O: same task again
    O->>D: porto.md
    P->>C: 9 more conversions
    P->>D: costs.md, then plan.md
    P-->>P: to-do: all done
```

Things to notice:
- **It read its manual first**, and followed it: the folder name, one helper per place, the labels.
- **A helper failed and the planner simply tried again.** Long jobs need that: one failure shouldn't end the job.
- **The helpers ran one after the other**, not at the same time. The planner decides; nothing forced it.
- **Every price says "general knowledge, check before booking"**: the planner has no web access (our choice, see
  Security), and the skill tells it to say so.
- **The exchange rate came from the tool**, and the sums in `costs.md` are right.

## The folder

```
p07helpers/
├── LAB.md                       ← this file
├── agentcore/
│   ├── agentcore.json           ← NEW the planner (harness), the currency helper and the code planner (Runtimes)
│   └── cdk/lib/cdk-stack.ts     ← NEW addPlanner(), addCurrencyHelper(), addTripPlanner(): who may do what
├── app/
│   ├── planner/                 ← NEW Part A: the ready-made planner
│   │   ├── harness.yaml         ←   its settings: model, tools, limits, desk, no Memory
│   │   ├── system-prompt.md     ←   its instructions
│   │   └── skills/trip-pack/SKILL.md  ← its manual
│   ├── currency_helper/         ← NEW Part B: an agent in its own Runtime, spoken to over A2A
│   │   └── main.py              ←   its agent card, its limits, serve_a2a
│   ├── trip_planner/            ← NEW Part B: the planner in our own code
│   │   ├── main.py              ←   instructions, limits, city helpers, the entry point
│   │   ├── desk.py              ←   file tools locked to /mnt/workspace, the to-do list
│   │   ├── currency.py          ←   ask_currency_helper: A2A, signed with AWS
│   │   └── skills/trip-pack/    ←   the same manual, asking the helper for prices
│   └── agent/ …                 ← the chat agent, as in P6
├── samples/trip-pack-run1/      ← NEW what the first run wrote
├── tests/test_trip_planner.py   ← NEW 56 checks for Part B's safety parts
├── tests/  ui/                  ← as in P6
```

## Steps (Part A)

Set this in every new terminal (your own profile, and **us-east-1**):

```bash
cd p07helpers
export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1
(cd app/agent && uv sync) && (cd agentcore/cdk && npm install) && (cd ui && uv sync)
```

**1. Check the packages:** `(cd .. && ./check-packages.sh p07helpers)`

**2. Deploy.** One stack: P6's chat agent and its pieces, plus the planner and its skills bucket.
```bash
agentcore deploy --region us-east-1
```

**3. Keep the logs 30 days** (AWS makes the agents' log groups without an expiry):
```bash
for G in $(aws logs describe-log-groups --query 'logGroups[?contains(logGroupName,`p07helpers`) && retentionInDays==null].logGroupName' --output text); do
  aws logs put-retention-policy --log-group-name $G --retention-in-days 30 && echo "30 days: $G"
done
```

**4. Give it a job.** A session ID keeps the desk for later calls (33 characters or more):
```bash
SID="trip-$(uuidgen | tr A-Z a-z)"
agentcore invoke --harness planner --session-id $SID --prompt "Plan 4 days in Lisbon and Porto for two adults who like food, history and walking. We pay in British pounds."
```
*Expect:* after a minute or two, a short summary and the folder `/mnt/workspace/trips/lisbon-porto/`. Run step 3
again afterwards: the planner's log group appears on its first run.

**5. Look at the desk.** This runs a command inside the session as **root**, so only admins should have the
permission it needs (`InvokeAgentRuntimeCommand`). The planner itself has no shell.
```bash
HID=$(aws bedrock-agentcore-control list-harnesses --query "harnesses[?harnessName=='p07helpers_default_planner'].harnessId" --output text)
agentcore harness exec --id $HID --session-id $SID --command "ls -l /mnt/workspace/trips/*"
agentcore harness exec --id $HID --session-id $SID --command "cat /mnt/workspace/trips/lisbon-porto/plan.md"
```

**6. Try it: ask for a change in the same session.** The desk is still there, so it can build on its files (not tried yet in this lab):
```bash
agentcore invoke --harness planner --session-id $SID --prompt "Add a day trip to Sintra and update the plan and the costs."
```

## How we built Part A

1. **Copied P6 without the news job**, renamed it, checked the template locally (one Runtime, nothing from P6's news
   job), deployed.
2. **`agentcore add harness --name planner`** wrote `harness.yaml`, `system-prompt.md` and an entry in
   `agentcore.json`. We changed three defaults: the model (the default is a newer one we have no quota for), the
   tools (an explicit list, not `"*"`), and Memory (the template made a new Memory that saves every chat).
3. **The skill** is a Markdown file. The harness can load skills only from S3, git or files baked into a container,
   not from our folder, so the stack copies `app/planner/skills/` to a private bucket.
4. **The currency tools** come from our Gateway. Its address differs in every account, so the stack adds it (and
   the skill's address) to the planner, instead of `harness.yaml`.

## Gotchas we hit

- **`--model` wants `{"provider":"bedrock","modelId":"…"}`** on the command line, but `harness.yaml` writes it as
  `bedrockModelConfig: { modelId: … }`.
- **The harness template turns Memory on** (a new managed Memory). Set `memory: { disabled: {} }` unless you mean it.
- **A "path" skill means a path inside the harness's machine**, not your project folder. Use S3 or git.
- **`allowedTools` names Gateway tools as `@<tool name>`** (here `@currency`, the name we gave the Gateway tool).
- **The invoke reply's `usage` is the last model call only.** The real total is in the traces (see Costs).
- **The desk is wiped on every redeploy.** Copy out what you want to keep (step 5).
- **The harness machine has no `find`**; `ls -R` works.

## What it costs

The model is almost all of it. The first run made **33 model calls** (planner and helpers): about 154,000 tokens
in (115,000 of them read from the cache, which is cheaper) and 27,000 out. With Sonnet 4.6 that's roughly
**$0.60–1.05 per trip pack**; the helpers' writing is most of it. Check current prices for your Region.
The limits in `harness.yaml` cap one request: 40 steps, 60,000 output tokens, 15 minutes. The harness itself has
no separate charge; the bucket and its two small Lambdas cost next to nothing.

To total a run yourself (CloudWatch Logs Insights on `aws/spans`, filter by your session ID, sum
`attributes.gen_ai.usage.input_tokens` and `output_tokens`).

## Security and personal data (Part A)

**Who can call it:** only callers with AWS permission in your account (IAM). Anyone who can call it can use every
tool it has, and can change some settings per request (its skills, extra model settings): another reason to keep
the permission to admins, and the tool list short.

**What it can do, on purpose short:**
- read, write and edit files on its own desk, keep a to-do list, start helpers (who get the same tools);
- convert currencies through the Gateway, where P5's Cedar rules still apply (at most 10,000, 92 days of history);
- call **one model**: the stack refuses every other model (the CLI allowed any).

**Left out on purpose:** the **shell** (commands would run as root inside the session), **web fetching** (pages can
carry hidden instructions, as P5 showed; Part B may add a guarded reader), and **Memory**.

**Skills are trusted instructions**: AWS doesn't scan them. Ours live in a private, encrypted, versioned bucket that
only this stack writes to; a change to a skill is a change to the agent, so review it like code.

**What's stored:** the desk (per session, until 14 days unused or the next deploy), traces with the full prompts
(30 days), logs (30 days). No personal data in Part A, unless you type some into the request.

**Still open:** `harness exec` runs as root, so the permission behind it must stay with admins; no encryption key
of our own for the desk (AWS's default applies; we found no setting for it).

## Part B: our own code, and a helper in its own Runtime

**The goal:** the same trip pack, but built from parts we write and can read, plus one thing the ready-made
planner can't do: ask **another agent that lives somewhere else**. Prices now come from a *currency helper*, a
small agent in its own Runtime. The planner sends it a question in plain words over **A2A** and gets an answer
back, the way two colleagues in different offices would.

### Ready-made or our own code?

| | Part A: harness | Part B: our code |
|---|---|---|
| You write | settings (`harness.yaml`) | Python (`app/trip_planner/`) |
| Desk, to-do list, helpers | given by AWS | ours, each a few lines (`desk.py`, `make_subagent`) |
| What the file tools can reach | the session's whole machine (we left out the shell) | only `/mnt/workspace`: every path is checked |
| Asking an agent in another Runtime | not possible (no A2A tool type) | `ask_currency_helper` over A2A |
| Caching repeated text (cheaper) | on | not yet (Left for later) |
| Good for | a standard job, quickly | your own rules, other agents, tests of your own |

### How Part B fits together

```mermaid
flowchart LR
    You["You<br/>agentcore invoke --runtime trip_planner"] -- "AWS login (IAM)" --> P
    subgraph R1["Runtime: trip_planner (one session = one small VM)"]
        P["Planner (our Strands code)<br/>40 steps, 1.5M tokens, 15 min"]
        H1["Helper: Lisbon"]
        H2["Helper: Porto"]
        D[("Desk<br/>/mnt/workspace")]
        P -- "subagent (desk tools only)" --> H1 & H2
        P & H1 & H2 -- "read / write / edit / list<br/>(inside the desk only)" --> D
    end
    P -- "A2A: 1. read the card<br/>2. send a message<br/>(signed with AWS)" --> C
    subgraph R2["Runtime: currency_helper"]
        C["Currency helper<br/>8 steps, 100k tokens"]
    end
    C -- "currency tools" --> G["Gateway<br/>+ P5's Cedar rules"] --> L["Currency Lambda<br/>ECB rates"]
```

### A2A in one picture

```mermaid
sequenceDiagram
    participant P as Planner
    participant A as AgentCore
    participant C as Currency helper
    P->>A: GET .../invocations/.well-known/agent-card.json (signed)
    A->>C: (AWS checks GetAgentCard)
    C-->>P: card: "Currency helper: converts amounts... skills: Convert currencies"
    P->>A: POST message/send "Convert to GBP: 1.50 EUR, 30 EUR, 15 EUR" (signed)
    A->>C: (AWS checks InvokeAgentRuntime)
    C->>C: one rate lookup, then the sums
    C-->>P: "1 EUR = 0.83848 GBP (2026-12-17): ... = 1.26, 25.15, 12.58 GBP"
```

The **agent card** is the helper's public description: its name, what it does, an example request, and the
address to send messages to. Any A2A client reads it first.

### What happened

- **On the laptop** (the planner local, the helper already on AWS): 4 files in 3 min 21 s, one A2A question with
  every price in it. Bedrock was busy three times; each time the helper was simply started again.
- **First run on AWS:** the trip pack was written, but all 6 questions to the helper got **403 Forbidden**. Reading
  an agent card is its own AWS permission (`GetAgentCard`), separate from sending messages
  (`InvokeAgentRuntime`), and we had only allowed the second. The laptop test passed because it ran as an admin.
  Worse, with no answer the planner wrote a guessed rate ("~0.86, check the live rate").
- **After the fix:** 1 min 39 s, both questions to the helper answered, the ECB rate in `costs.md`, about
  £377–611 for two. The "no answer" message now says: keep prices in euros and never estimate a rate.

### Steps (Part B)

Do Part A's set-up and steps 1–3 first (the same stack holds both parts).

**7. Try the currency helper alone.** It only accepts AWS callers, so the simplest test is the planner itself; to
call it by hand, `aws bedrock-agentcore get-agent-card --agent-runtime-arn <helper ARN>` reads its card.

**8. Check the planner's permissions** before you run it (AWS's policy checker, nothing is called):
```bash
ROLE=$(aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id $(aws bedrock-agentcore-control list-agent-runtimes --query "agentRuntimes[?agentRuntimeName=='p07helpers_default_trip_planner'].agentRuntimeId" --output text) --query roleArn --output text)
HELPER=$(aws bedrock-agentcore-control list-agent-runtimes --query "agentRuntimes[?agentRuntimeName=='p07helpers_default_currency_helper'].agentRuntimeArn" --output text)
aws iam simulate-principal-policy --policy-source-arn $ROLE --resource-arns $HELPER \
  --action-names bedrock-agentcore:GetAgentCard bedrock-agentcore:InvokeAgentRuntime \
  --query 'EvaluationResults[].[EvalActionName,EvalDecision]' --output text
```
*Expect:* both `allowed`. Try the chat agent's ARN instead: both `implicitDeny`.

**9. Give the code planner the job:**
```bash
SID="trip-code-$(uuidgen | tr A-Z a-z)"
agentcore invoke --runtime trip_planner --session-id $SID --payload '{"prompt":"Plan 4 days in Lisbon and Porto for two adults who like food, history and walking. We pay in British pounds."}'
```
*Expect:* after 2–4 minutes, a summary and `/mnt/workspace/trips/lisbon-porto/`, with the ECB rate in it.

**10. Run the tests** (no AWS, no model):
```bash
cd app/trip_planner && uv run python ../../tests/test_trip_planner.py
```

### How we built Part B

1. **`agentcore add runtime --name currency_helper --protocol A2A --authorizer-type AWS_IAM`**, then a small
   Strands agent with the Gateway's tools, served by `serve_a2a` with an agent card. Tried on the laptop with
   `curl` (a JSON-RPC `message/send`), deployed, then called over A2A from here.
2. **`agentcore add runtime --name trip_planner --filesystem-configurations '[{"sessionStorage":...}]'`**, then:
   our own desk tools (every path checked with `realpath`, so `..` and links can't get out), the skill through
   Strands' `AgentSkills`, city helpers through `make_subagent` with a fixed role, and `ask_currency_helper`
   through Strands' `A2AAgent` with our own AWS signer.
3. **The stack** (`addCurrencyHelper`, `addTripPlanner`) takes away what the CLI gives every Runtime and these
   two don't need, and gives the planner the helper alone.
4. **Tests, then a review.** 56 checks; each safety part broken on purpose (20 times) to see a test fail. Then an
   independent review: a second agent that got only the code (see below).

### What the tests and the review caught

- **A test caught:** the planner could write its own instructions for a helper, replacing the helper's rules (no
  web, don't invent websites). Now the role's rules always apply (`instructions=Fixed(None)`).
- **The review found** (no serious problems; the desk lock and the permission refusals held):
  - the currency helper ran with **no step limit** (the A2A server passes none), so "convert these 150 prices one
    by one" could run long and keep going after the planner stopped waiting. Now 8 steps, 100,000 tokens, and
    sessions end after 5 minutes;
  - the planner had **no cap on all tokens**; each step re-sends the conversation. Now 1.5 million, and file reads
    are cut at 50,000 characters;
  - A2A sends messages to the address **in the card**, not the one we configured. Our signer now signs only
    requests to the helper's own address, so a wrong card gets an error, not our signature and the trip's text;
  - a test passed for the wrong reason (it checked a helper's settings, not a real helper);
  - the CLI lets every Runtime change AgentCore configuration and log policies; ours may not.
- **The real run caught** the missing `GetAgentCard` permission, which no test on the laptop could see.

### Gotchas (Part B)

- **Reading an A2A card is its own permission:** `bedrock-agentcore:GetAgentCard`, next to `InvokeAgentRuntime`.
- **Test with the agent's permissions, not yours.** `aws iam simulate-principal-policy` (step 8) shows them.
- **A signer must sign only what it sends.** P3's Gateway signer always signed a JSON `Content-Type`; a `GET` (the
  card) sends none, so AWS refused it.
- **`serve_a2a` builds a vague card** ("A Bedrock AgentCore agent") unless you pass your own `AgentCard`.
- **The A2A server runs the agent without limits.** We pass them in a small `Agent` subclass.
- **With `aws login`, local runs need** `eval "$(aws configure export-credentials --format env)"`: Python's AWS
  library needs an extra package for that sign-in.
- **The CLI gives every new Runtime** the project's Memory, the Gateway and any model. Take away what it doesn't
  need.

### Costs (Part B)

The AWS run made 33 model calls: about 271,000 tokens in and 29,000 out, so roughly **$1.25 per trip pack** with
Sonnet 4.6, more than Part A because our code doesn't cache yet. The currency helper adds a few cents per question.
Two Runtimes that sit idle cost nothing; the session storage is included.

### Security and personal data (Part B)

**Who can call what:** only AWS callers with permission can call the planner or the helper. The planner may call
the helper (read its card, send messages) and nothing else; the chat agent and the harness may not call it.

**What each can do:** the planner has its desk (checked paths, 200,000-character files), a to-do list, city
helpers (desk tools and their role's rules only, no helpers of their own), and the helper. No shell, no web, no
Gateway, no Memory, one model. The helper has the currency tools and one model; no Memory.

**Limits:** planner 40 steps, 60,000 written and 1.5 million total tokens, 15 minutes, 2,000-character requests
(they cover its helpers too); helper 8 steps and 100,000 tokens per request, 5-minute sessions. Replies from the
helper are cut at 4,000 characters and handed to the planner as data, not instructions.

**What's stored:** the desk (per session, 14 days unused or the next deploy), traces with full prompts and logs
(30 days), all in us-east-1. Trip requests can hold personal details (who travels, dates): our log line keeps
only counts. Nothing goes to Memory.

**Still open:** no limit on how often a caller with AWS permission can call either agent; no encryption key of our
own for the desk.

### Left for later

- Cache the repeated part of each request (cheaper), as the harness does.
- A step limit per city helper of its own (today the planner's limits cover them).
- A judge that checks the trip pack (prices from the helper, labels present), as P6 did for the news.
- Show the plan in the chat page.

## Clean up

The goal: when you're done with P7, leave nothing of it in AWS, and be able to see that for yourself.

From the lab's top folder (P1's LAB.md explains the script in more detail):

```bash
./cleanup.py p07helpers --check   # lists what P7 still has in AWS; changes nothing
./cleanup.py p07helpers           # lists it, asks you to type "p07helpers", deletes exactly that, then checks again
```

It deletes the stack **AgentCore-p07helpers-default** (both planners, the currency helper, the skills bucket, the chat
agent, the Memory with **every stored memory** and **Cognito with its users**, with no undo), plus the agents' and
harness log groups from step 3 and the workload identities.

Delete your `ui/.env.local` by hand; the script doesn't touch your laptop.

`agentcore deploy` in `p07helpers/` brings it back as a fresh copy, without the old memories or users.
