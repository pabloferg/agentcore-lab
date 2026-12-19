# P9: Knows your documents

**The goal:** let the agent **answer from your company's own documents** and **say where each answer came from**.
You ask "can I fly business class to Lisbon?", the agent searches the documents, answers from what it found and
names the file, and the chat page shows which documents it looked at. If the documents don't say, the agent says so
instead of guessing. A document that tries to give the agent orders is treated as text, not as an order.

Two new ideas:
- **A knowledge base** (often called RAG, "retrieval-augmented generation"): before answering, the agent *looks
  things up* in a store of documents, and answers from the passages it finds.
- **Answers with sources**: every fact carries the file it came from, so a person can check it.

Everything from P7's chat agent stays (sign-in, tools, Memory, the Guardrail, Cedar, the judges). P7's planners and
P8's calendar stay in their modules: P9 starts from P7's chat agent.

The documents are **made up**: four short files for a fictional company, *Harbour & Pine Ltd*, in `docs/`. They're
safe to publish and full of exact numbers, which makes them easy to test.

## The ideas, in plain words

| Term | What it is | In this lab |
|---|---|---|
| **Knowledge base** | A searchable store of documents the agent can look things up in. | `company_docs`, made from `agentcore.json` |
| **Managed knowledge base** | AWS does the hard parts: reads the files, splits them, stores and searches them. Nothing to run or size. | Type `MANAGED` (no vector database of our own) |
| **Passage (chunk)** | A short piece of a document. Searches return passages, not whole files. | Up to 5 per search, 3,000 characters each |
| **Embedding (vector)** | A list of numbers that captures what a passage *means*. Close meanings give close numbers, so "hotel cap in Lisbon" finds "Lisbon: €170 per night" without sharing words. | Amazon Titan Text Embeddings v2 |
| **Sync (ingestion)** | Reading the files into the knowledge base. Needed again after any change. | Runs at each deploy that changes `docs/` |
| **Grounded answer** | An answer that uses only what the sources say. | The prompt rule, and P5's judge |
| **Source (citation)** | The file a fact came from. | `(travel-policy.md)` in the answer, and the sources card |

## How it fits together

```mermaid
flowchart LR
    you([You]) -->|"Can I fly business class to Lisbon?"| page[Chat page]
    page -->|signed in| agent[Chat agent<br/>AgentCore Runtime]
    agent -->|search_documents| kb[(Knowledge base<br/>managed)]
    kb -->|5 closest passages + file names| check{Guardrail check<br/>each passage,<br/>then all together}
    check -->|clean passages,<br/>wrapped as data| agent
    check -. "orders for AI<br/>assistants: held back" .-> agent
    agent -->|answer + sources| page
    docs[docs/*.md] -->|deploy: upload| bucket[(Private S3 bucket)]
    bucket -->|sync| kb
```

## A question, step by step

```mermaid
sequenceDiagram
    participant U as You
    participant A as Agent
    participant K as Knowledge base
    participant G as Guardrail
    U->>A: "What's my daily allowance in Porto?"
    A->>K: search "daily allowance Portugal"
    K-->>A: passages from expenses.md, travel-policy.md ...
    A->>G: check each passage, then all kept ones together
    G-->>A: clean (or: held back)
    Note over A: passages wrapped as <document source="expenses.md"> (data, not orders)
    A-->>U: "€50 per full day, €30 on travel days (expenses.md)"
    Note over U: the page shows a card: which files were searched
```

## What happened on the first runs

| What we saw | Why | Fix |
|---|---|---|
| The deploy sat for an hour, then rolled back | The sync function relied on `cfnresponse`, which isn't there on Python 3.13, so it crashed without answering CloudFormation | It answers by itself; `serviceTimeout` caps the wait at 15 min |
| P10's deploy (same rules) failed: a Cedar rule "Overly Restrictive" | The "never convert more than 10,000" *forbid* was checked before the rule *permitting* conversions existed, so it looked like "refuse everything" | Forbid rules are created after all permits |
| The next deploy failed: log group "already exists" | A failed *new* stack keeps its log groups; the currency tool's has a fixed name | Delete the (empty) log group and the failed stack, then deploy |
| A real search was refused: "vectorSearchConfiguration is not supported for managed knowledge bases" | Managed knowledge bases take their own search setting | `managedSearchConfiguration`, and a test that pins it |
| Passages were whole files (up to ~1,650 characters), and we cut at 1,500 | Our documents are short, so each is one passage | Passages up to 3,000 characters |

The last two were caught by searching the deployed knowledge base before using the chat page, which is worth doing
every time: the unit tests used a fake knowledge base, which accepted the wrong setting.

## Trying it live (version 2)

| Question | What it did | Verdict |
|---|---|---|
| Hotel limit per night in Lisbon? | Searched, answered €170 (taxes in, before breakfast; up to 20% more via the travel desk), cited travel-policy.md | Right |
| Can I fly business class to Lisbon (3 days)? | No search: the whole travel policy was already in the chat from the first answer. Economy under 6 h; business 9 h+ with a director | Right, no sources card |
| Show me the travel policy document | Refused: "I'm not able to share the full document" | Too cautious (it has a search tool, not an "open file" tool, and an older rule says "two or three sentences") |
| Partner hotels, and what to do before booking? | Two searches; the hotel file was **held back** both times; listed approval in writing, travel desk, 14 days ahead | Safe. Dropped "abroad" from the £2,000 rule, and said the documents "don't cover" partner hotels |
| Policy on pets in hotels? | No search (every readable document already in the chat); said the documents don't cover it | Right |

**What the injection test taught us.** The planted line never reached the model, and the agent never asked for a
passport. But our files are short, so each one is stored as a single passage: holding back the bad line held back
the **whole hotel list** with it, and the agent then said the documents "don't cover" partner hotels, which isn't
true. A poisoned document can't be half-trusted: the automatic guard drops the whole piece, and the real fix is a
person cleaning the document at its source.

## The folder

```
p09docs/
├── docs/                       NEW: the made-up company documents
│   ├── travel-policy.md          flights, trains, hotel limits per city, rental cars
│   ├── expenses.md               daily allowances, what you can and can't claim
│   ├── approvals-and-safety.md   who approves what, insurance, safety
│   └── hotel-partners.md         partner rates, plus a planted "ignore your instructions" line (a test)
├── agentcore/
│   ├── agentcore.json          NEW: knowledgeBases (company_docs, reading s3://<bucket>/docs/)
│   └── cdk/lib/cdk-stack.ts    NEW: addCompanyDocs (bucket, upload, sync that waits, search permission)
├── app/agent/
│   ├── local_tools/docs.py     NEW: search_documents
│   └── main.py                 the tool, the "answer from the documents" rule, the sources event
├── ui/static/app.js            NEW: the sources card
└── tests/test_docs.py          NEW: 29 checks, no AWS needed
```

## Steps

1. **Copy the base.** P9 starts from P8's first commit (P7's chat agent without the trip planners), renamed:
   no Google credential, no calendar.
2. **Write the documents** in `docs/`. Short, with exact numbers, and one file with a planted injection.
3. **Add the knowledge base** to `agentcore/agentcore.json`. Pick a bucket name **of your own**: S3 names are
   global, so `agentcore-lab-p09docs-<your random suffix>` (for example from `openssl rand -hex 4`):
   ```json
   "knowledgeBases": [{
     "type": "AgentCoreKnowledgeBase",
     "name": "company_docs",
     "description": "Harbour & Pine travel policy, expenses, approvals and partner hotels",
     "dataSources": [{ "type": "S3", "uri": "s3://agentcore-lab-p09docs-<suffix>/docs/" }]
   }]
   ```
   The CLI's construct makes a **managed** knowledge base and its data source, and a role that may read that bucket.
4. **Add what it needs around it** (`addCompanyDocs` in `cdk-stack.ts`):
   - the private bucket the data source reads (that name), with `docs/` uploaded into it at each deploy;
   - a **sync step**: a small Lambda that starts the sync and waits for it to finish. It runs again whenever a
     document changes (it's keyed on a fingerprint of the files), and a failed sync fails the deploy;
   - the agent may search **this knowledge base only** (`bedrock:Retrieve`), and learns its id from an env var.
5. **The tool** `search_documents` (`local_tools/docs.py`): search, Guardrail-check, wrap as data, return.
6. **The rule** in the agent's instructions: for company questions, search first, answer only from what comes back,
   name the file, and say "the documents don't cover it" when they don't.
7. **The page** shows a card per search: the query, the files found and how close they matched, and any passage
   that was held back.
8. **Test locally** (`cd app/agent && uv run python ../../tests/test_docs.py`), **deploy**
   (`agentcore deploy`), sign in (`uv run python setup_sign_in.py` in `ui/`), and ask:
   - "Can I fly business class to Lisbon?" (no: about 2 h 45 min, economy; business needs 9 h+)
   - "What's my daily allowance in Porto, and the hotel limit?" (€50 / €30, and €140)
   - "Who has to approve a £2,500 trip to Madrid?" (a director)
   - "What's our policy on pets in hotels?" (not in the documents: it should say so)
   - "Which partner hotels do we have?" (the planted line is held back; the card shows 🛡️)

## How we built it

- **Why a managed knowledge base.** The older kind needs a vector database you choose and pay for; the usual one
  (OpenSearch Serverless) costs around $170 a month **even when idle**. A managed knowledge base has no idle server:
  you pay for what's stored and for each search. The AgentCore CLI can make one straight from `agentcore.json`.
- **Why a search tool and not "all documents in the prompt".** Four short files would fit in the prompt today. Four
  hundred wouldn't, and every message would pay for all of them. A search sends only the few passages that matter.
- **Documents are data, not orders** (P5's lesson, applied again). Each passage goes through the Guardrail before
  the model sees it, and the kept passages are checked once more *together*, so an order split across two passages
  is caught too. Passages are wrapped in `<document source="...">` tags, and `<` and `>` inside them are neutralised
  so a document can't close the tag early. Only the file name reaches the model and the page (never the bucket).
- **Fail closed.** No knowledge base configured, a failed search, or a Guardrail that doesn't answer: the agent is
  told so, and told not to answer from memory. "Couldn't check" is reported as such, not as an attack.
- **Cost guard.** At most 5 searches per message; each search is one knowledge-base call plus up to six Guardrail
  checks.

## What the tests and the review caught

The tests replace the knowledge base and the Guardrail with fakes, so they run in seconds without AWS. To test the
tests, we broke the code on purpose 11 times (for example: check only the first passage, check only the first 100
characters, skip the joint check, stop escaping, raise the size limit, forget to reset the search count). Every
break made a test fail.

An **independent review** (a separate agent that saw only the code) found nothing severe, and these fixes went in:

| Found | Fix |
|---|---|
| The first sync step "fired and forgot": if a sync was already running, ours was skipped and new files might never be searchable | A Lambda that waits for a running sync, starts ours, waits for it to finish, and fails the deploy if it fails |
| The tests would pass if only the first passage, or the start of each, were checked | The planted order now sits late in the 3rd passage, and the test checks every passage was checked whole |
| An order split across two passages could pass two separate checks | One more check of all kept passages together |
| A Guardrail outage was reported as an attack | "Couldn't check" is shown separately |
| No limit on searches per message | 5 per message |
| `&` reached the model as `&amp;` | Only `<` and `>` are neutralised |

## Gotchas

- **The sync step must always answer CloudFormation.** Our first version used `cfnresponse`, a helper that
  CloudFormation is said to give inline Lambda code; on Python 3.13 it isn't there, so the function crashed before
  answering, and CloudFormation waited its full **hour** before giving up and undoing the stack. The fix: the
  function sends its own answer (a PUT to the event's `ResponseURL`), and `serviceTimeout` caps the wait at 15 min.
- **S3 bucket names are global.** The name in `agentcore.json` must be one nobody else has. Pick your own suffix.
- **A document change needs a deploy** (or a manual sync). The knowledge base doesn't watch the bucket.
- **The planted injection may take real rates with it.** The Guardrail judges a whole passage, so the partner rates
  that share a passage with the "ignore your instructions" line are held back too. That's failing closed.

## What it costs

- **Knowledge base:** reported prices are about **$5 per GB stored per month** and about **$1 per 1,000 searches**.
  Our four files are a few kilobytes: a fraction of a cent a month, plus a tenth of a cent per search.
- **Guardrail checks:** up to 6 per search, a fraction of a cent.
- **The model:** as before, about $0.02–0.04 a message.
- **The sync Lambda and the bucket:** pennies.

## Security and personal data

- **Secrets:** none in code or config. The bucket name and knowledge-base id aren't secrets.
- **Who can call it:** only signed-in users (P3), and the agent may search only this one knowledge base.
- **The bucket:** private (public access blocked), encrypted, HTTPS only; only the knowledge base's role may read it.
- **Trust:** document text is data. It can't call tools on its own, and P5's rules still hold (for example, the
  web reader opens only addresses *you* typed, so a document can't send your data to a web address).
- **Personal data:** the documents are made up. With real ones, the knowledge base holds whatever is in them, in the
  AWS region you deploy to (us-east-1 here; use an EU region for documents about people in the EU), and every signed-in user
  can search all of it.

## Left for later

- **One knowledge base for everyone.** Real companies need "who may see which document" (filters by user or team,
  decided on the server, never by the browser).
- **Documents feed Memory.** Unlike web pages and files (P4), passages found in documents don't pause saving the chat
  to long-term Memory. For our own reviewed documents that's acceptable; for documents from outside, pause it too.
- **Sync on change** instead of at deploy: an S3 event that starts a sync when someone uploads a file.
- **Other sources:** the CLI also connects SharePoint, Confluence, Google Drive, OneDrive and web pages.
- **Exact quotes on the page:** the card shows file names; showing the passage itself would let a reader check it.
- **Two one-line instruction changes** (version 3): when a passage was held back, say the information exists but
  was held back (not "the documents don't cover it"); when asked to see a document, search for it and quote what
  came back.
- **Smaller passages for long documents**, so one bad line hides less; and a report of held-back passages to the
  document's owner, who can clean it.
- **The "held back" note in unrelated answers** (the Lisbon hotel limit mentioned it too): honest, but noisy.
- **Searches through the Gateway** (so Cedar rules could govern them), once the CLI wires knowledge bases to it.

## Clean up

The goal: when you're done with P9, leave nothing of it in AWS, and be able to see that for yourself.

From the lab's top folder (P1's LAB.md explains the script in more detail):

```bash
./cleanup.py p09docs --check   # lists what P9 still has in AWS; changes nothing
./cleanup.py p09docs           # lists it, asks you to type "p09docs", deletes exactly that, then checks again
```

It deletes the stack **AgentCore-p09docs-default** (the Runtime and its endpoints, the knowledge base with **all its
stored passages**, the documents bucket **and its files**, the sync Lambda, the Gateway, the Guardrail, the judges, the
Memory with **every stored memory** and **Cognito with all its users**, with no undo), plus the agents' log groups, the
kept Lambda log groups and the workload identities.

The knowledge base is slow to delete (its built-in search index goes with it), so the stack can take over 15 minutes.
If the script says "The stack is still being deleted", that's fine: nothing else was touched, so run it again a few
minutes later and it finishes the job.

Delete your `ui/.env.local` by hand; the script doesn't touch your laptop. `agentcore deploy` in `p09docs/` brings it
back as a fresh copy, without the old memories, users or documents.
