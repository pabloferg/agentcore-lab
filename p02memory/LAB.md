# P2: Travel helper with AgentCore Memory

**Goal:** give the P1 agent a memory that outlives a chat, see exactly what it stores,
and check every piece yourself.

In P1 the agent remembered things only inside one session (one microVM). A new chat
started from zero. P2 adds **AgentCore Memory** so the agent remembers *you* across chats.

## The ideas, in plain words

| Term | What it is | In this lab |
|---|---|---|
| **Memory** | One store for the whole app, like a database. | `travel_memory`, one for everyone |
| **Actor** (`actorId`) | Whose memories these are. Everything is filed under it. | `alice`, `bob` |
| **Event** (short-term memory) | Each message, tool call and tool result, saved as it happens. Deleted after 30 days. | lets a session's chat survive a restart |
| **Record** (long-term memory) | A fact or preference that Memory *extracts* from the events, in the background. | "The user's birthday is on 3 March." |
| **Strategy** | The rule that decides what to extract. | `USER_PREFERENCE` (likes, settings) and `SEMANTIC` (facts) |
| **Namespace** | The folder a record goes in. `{actorId}` is filled in per user. | `/users/alice/preferences`, `/users/alice/facts` |
| **Retrieval** | Before each answer, the agent searches the user's namespaces for records that match the new message and adds them to it. | what the 🧠 box on the chat page shows |

## How one message flows

```mermaid
sequenceDiagram
    participant U as You (chat page)
    participant A as Agent (Runtime)
    participant M as Memory
    participant C as Claude model
    U->>A: prompt + actorId "alice"
    A->>M: search /users/alice/... for matching records
    M-->>A: e.g. "birthday is 3 March"
    A->>C: <user_context>records</user_context> + prompt
    C-->>A: answer (maybe after tool calls)
    A-->>U: 🧠 recalled + streamed answer
    A->>M: save the messages as events
    Note over M: ~2 min later, in the background:<br/>strategies extract new records from the events
```

## What changed compared with P1

```
p02memory/                    ← a copy of p01hello, renamed so it deploys separately
├── agentcore/agentcore.json  ← NEW "memories" block (see below)
├── app/agent/main.py         ← NEW Memory session manager, actorId check, recalled event, date rule
├── ui/chat.py                ← NEW "Who are you?" box and 🧠 recalled box
└── LAB.md                    ← this file
```

- **agentcore.json.** The Memory was added with this command (already done, so don't run it again):
  `agentcore add memory --name travel_memory --description "..." --strategies USER_PREFERENCE,SEMANTIC`.
  It also sets `"name": "p02memory"`, so this project deploys next to P1 instead of over it.
- **main.py.** Read it top to bottom; every new part is marked `NEW`:
  - **`MEMORY_ID`** comes from the environment variable `MEMORY_TRAVEL_MEMORY_ID`, which the deploy sets.
    No variable means no memory: the agent then behaves exactly like P1.
  - **`AgentCoreMemorySessionManager`** is the Strands connector. It saves every message as an event and
    looks up records before each answer.
  - **`RETRIEVAL`** says where to search: `top_k=5` returns at most 5 records per namespace,
    and `relevance_score=0.2` drops weak matches.
  - **`ACTOR_ID_PATTERN`** refuses user IDs like `mallory/../bob`, because the ID becomes part of a storage path.
  - **The `{"recalled": [...]}` event** tells the chat page what was recalled.
  - **The system prompt** tells the model it doesn't know today's date (see "Gotchas").

## Steps

Set this in every new terminal. Use your own profile name, and **us-east-1**: check the region selector
in the AWS console too.

```bash
cd p02memory
export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1
aws login --profile $AWS_PROFILE            # if your sign-in has expired (IAM user, not your email)
(cd app/agent && uv sync)
(cd agentcore/cdk && npm install)
(cd ui && uv sync)
```

**1. Deploy** (a few minutes). This creates the Memory, a second runtime and its IAM role.

```bash
agentcore deploy --region us-east-1 2>&1 | tee deploy.log
```

**2. Run the checks below.** Don't trust the deploy message; look at what you actually got.

**3. Test it in the chat page.** Run `cd ui && uv run streamlit run chat.py` and open http://localhost:8501.

1. **As `alice`:** *"I always use Celsius and kilometres, and my birthday is 3 March."*
   The 🧠 box says **Nothing recalled**: Alice is new.
2. **Wait about 2 minutes.** Extraction runs in the background. Check C6 to see the records appear.
3. **Click New chat**, still as `alice`: *"What day of the week is my birthday next year?"*
   The 🧠 box shows **Recalled N memories**. You should see `current_time` called first, then `date_facts`,
   and the right year.
4. **Change the name to `bob`**, then ask the same question. **Nothing recalled**: Bob can't see Alice's memories.

Use made-up details. Records don't expire until you delete them.

## The checks (run them yourself)

Run **C0** first in the same terminal: it looks up the IDs the other checks use. Nothing is hard-coded,
so this works in any account.

**C0. Find the runtime, the Memory and the agent's role**
```bash
RUNTIME_ID=$(aws bedrock-agentcore-control list-agent-runtimes --query "agentRuntimes[?agentRuntimeName=='p02memory_default_agent'].agentRuntimeId" --output text)
MEMORY_ID=$(aws bedrock-agentcore-control list-memories --query "memories[?starts_with(id, 'p02memory_default_travel_memory')].id" --output text)
ROLE=$(aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id $RUNTIME_ID --query roleArn --output text | cut -d/ -f2)
echo "runtime=$RUNTIME_ID memory=$MEMORY_ID role=$ROLE"
```
*Expect:* three non-empty values. If one is empty, the deploy failed or you're in the wrong region.

**C1. Are the runtime and the Memory ready, and which code version is live?**
```bash
aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id $RUNTIME_ID --query '{status:status, version:agentRuntimeVersion, updated:lastUpdatedAt}' --output table
aws bedrock-agentcore-control get-memory --memory-id $MEMORY_ID --query '{status:memory.status, expiryDays:memory.eventExpiryDuration, strategies:memory.strategies[].type}' --output json
```
*Expect:* `READY` and `ACTIVE`, 30 expiry days, both strategies. Each deploy that changes the code adds a
**version**. If you redeploy and the version doesn't go up, your change isn't live.

**C2. Did the agent get the Memory's ID?**
```bash
aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id $RUNTIME_ID --query 'keys(environmentVariables)' --output text
```
*Expect:* `MEMORY_TRAVEL_MEMORY_ARN  MEMORY_TRAVEL_MEMORY_ID`. The name must match `os.environ.get(...)` in main.py
**exactly**. This check caught a real bug (see "Gotchas").

**C3. What may the agent's role do with Memory?**
```bash
for POLICY in $(aws iam list-role-policies --role-name $ROLE --query PolicyNames --output text); do
  aws iam get-role-policy --role-name $ROLE --policy-name $POLICY --query 'PolicyDocument.Statement[?contains(to_string(Resource), `:memory/`)].Action[]' --output text | tr '\t' '\n'
done | sort -u
```
*Expect:* about 11 `bedrock-agentcore:` actions (CreateEvent, ListEvents, RetrieveMemoryRecords...), all limited
to **this one Memory**. The deploy added them because CDK binds each Memory to each runtime.
Compare with P1's role, which has none.

**C4. Is memory actually on in the running agent?**
```bash
agentcore logs runtime --name agent --since 2h | grep -o 'session=[^"]*memory=[a-z]*' | sort -u
```
*Expect:* one line per session, like `session=... actor=alice memory=on`. `memory=off` means C2 failed.

**C5. Short-term memory: who, which sessions, which events**
```bash
aws bedrock-agentcore list-actors --memory-id $MEMORY_ID --query 'actorSummaries[].actorId' --output text
aws bedrock-agentcore list-sessions --memory-id $MEMORY_ID --actor-id alice --query 'sessionSummaries[].{session: sessionId, started: createdAt}' --output table
SESSION=$(aws bedrock-agentcore list-sessions --memory-id $MEMORY_ID --actor-id alice --query 'sessionSummaries[0].sessionId' --output text)
aws bedrock-agentcore list-events --memory-id $MEMORY_ID --actor-id alice --session-id $SESSION --query 'events[].payload[].conversational.content.text' --output text | tr '\t' '\n' | cut -c1-110
```
*Expect:* `alice bob`; one session per **New chat**; the newest session's messages, newest first, as raw
Strands JSON. Each one is a user message, a tool result or an assistant reply. Each "New chat" on the page is a new session ID,
and so a new row here.

**C6. Long-term memory: what did it extract?**
```bash
for NS in preferences facts; do
  echo "-- /users/alice/$NS"
  aws bedrock-agentcore list-memory-records --memory-id $MEMORY_ID --namespace /users/alice/$NS --query 'memoryRecordSummaries[].content.text' --output text | tr '\t' '\n'
done
```
*Expect:* after about 2 minutes, a JSON preference ("Always uses Celsius and kilometres") and plain sentences
("The user's birthday is on 3 March."). Run it again later: Memory **updates** records as it learns more.
In our run the birthday fact became "...next birthday is on 3 March 2027 (as of 2026-12-07)".

**C7. Search like the agent does before each answer**
```bash
aws bedrock-agentcore retrieve-memory-records --memory-id $MEMORY_ID --namespace /users/alice/facts --search-criteria '{"searchQuery": "when is my birthday?", "topK": 5}' --query 'memoryRecordSummaries[].{score: score, text: content.text}' --output table
```
*Expect:* the birthday fact with the highest **score**: how closely it matches the question, from 0 to 1.
This is a *meaning* search, not a word match. Try other questions, or `--namespace /users/bob/facts`
(empty).

**C8. In the console** (region **N. Virginia**): **Amazon Bedrock AgentCore → Memory** shows one Memory, the
whole store. Click it:
- **Configuration** shows the two strategies and their namespaces.
- **Observability** shows sessions, events, retrievals, error rate and **total cost**. Our whole test cost under 2 cents.

Any failed call counts in the error rate, including your own CLI typos.

## Gotchas we hit

1. **The environment variable name.** The first deploy read `AGENTCORE_MEMORY_TRAVEL_MEMORY_ID`, but the CDK library
   sets `MEMORY_TRAVEL_MEMORY_ID` (it's in `@aws/agentcore-cdk`, `AgentCoreMemory.js`). The agent ran with memory **off**
   and said nothing. C2 and C4 catch this.
2. **Extraction takes about 2 minutes.** Asking again in the same chat straight away shows "Nothing recalled". The agent still
   knows, though, because the chat's own history (short-term) is there.
3. **The model doesn't know today's date.** It answered "next year" with 2026 and "this year" with 2025 on 7 Dec 2026, without
   calling `current_time`. The tools were right; the year it gave them was a guess. The fix is one rule in the system prompt.
4. **Cold start.** The first message after a deploy takes about 15 s (a new microVM), then about 2 s.
5. **The AWS console region.** Resources in us-east-1 don't show if the console is set to another region.

## What it costs

From the pricing page, checked 2026-12-07:
- **Events:** $1 per GB saved. Each event counts as at least 12 KB, so 1,000 messages ≈ 1 cent.
- **Records:** $0.75 per 1,000 per month.
- **Lookups:** $0.50 per 1,000. Here that's 2 per message, one per namespace.
- **Extraction:** included for built-in strategies.

The model calls (about 1-2 cents per message) cost more than Memory. Keep the budget alert from P1.

## Security and personal data

- **Who can call the agent:** only IAM users in the account. There's no public endpoint.
- **`actorId` is trusted from the caller.** Anyone who can call the agent can type `alice` and read Alice's memories.
  That's fine while only you can call it. In P3 the ID must come from a verified sign-in (Cognito), never from the request.
- **What's stored:** whatever users tell the agent, in us-east-1. Events go after 30 days. Records stay until deleted.
  Logs also contain the conversations, so they're kept out of git (`*.log` in `.gitignore`).
- **The role:** its Memory access is limited to this one Memory. Its permission to call AI models is broader than
  it needs (every model). Tighten that before anything real.

## Optional: run the agent on your laptop with the same Memory

`agentcore dev` doesn't set `MEMORY_TRAVEL_MEMORY_ID`, so memory is off locally. To turn it on, add this line to
`agentcore/.env.local` (git ignores that file): `MEMORY_TRAVEL_MEMORY_ID=<the MEMORY_ID from C0>`.
The agent then uses your own AWS login for Memory.

## Clean up

The goal: when you're done with P2, leave nothing of it in AWS, and be able to see that for yourself.

From the lab's top folder (P1's LAB.md explains the script in more detail):

```bash
./cleanup.py p02memory --check   # lists what P2 still has in AWS; changes nothing
./cleanup.py p02memory           # lists it, asks you to type "p02memory", deletes exactly that, then checks again
```

It deletes the stack **AgentCore-p02memory-default** (the Runtime, its role and the Memory, **including every stored
memory, with no undo**), plus the agent's log groups and workload identity, which the Runtime makes itself.

`agentcore deploy` in `p02memory/` brings it back as a fresh copy, without the old memories.

## What to take away

- Memory is two things: a **log of conversations** (events) and **distilled knowledge** (records) that a model
  extracts in the background. You choose what to extract with strategies.
- **Isolation between users is your job.** Memory files by `actorId`, but it trusts whatever ID you pass.
- **Check what you got, not what you expected.** C2 and C4 caught a bug that no error message would have shown.
