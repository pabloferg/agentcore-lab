# P6: An agent that works while you're away

**The goal:** an agent that checks BBC Technology news **every hour, by itself**. When a new cybersecurity story
appears (a hack, a data breach, a scam), it reads the article and **emails you** a short summary, what to do, and a
line on **whether it affects you**, using what it remembers about you. At most **3 emails a day**, plain text, and
never the same story twice. Nobody presses a button: a schedule starts it.

Everything from P5 stays: the chat agent with sign-in, its tools, Memory, the Guardrail, Cedar and the judges. P6
adds a **second agent** beside it, one that has no chat and no user in front of it.

## The ideas, in plain words

| Term | What it is | In this lab |
|---|---|---|
| **Background agent** | An agent started by a schedule or an event, not by a person typing. Nobody watches it work. | The **news job**, a second Runtime |
| **Schedule** | AWS's alarm clock: it starts something at fixed times. | EventBridge Scheduler, every hour |
| **Watcher** | A cheap check that runs often and wakes the expensive part only when needed. No model, fractions of a cent. | A Lambda that reads the BBC feed and picks new cyber-looking stories |
| **Handover** | The watcher passing work to the agent, and making sure it isn't lost or done twice. | A story is *pending* until the news job accepts it, then *sent* |
| **IAM-only Runtime** | A Runtime with no sign-in page: only AWS callers with permission may start it. | Only the watcher may start the news job |
| **Structured output** | The model answers by filling in a fixed form, not with free text. | `is_cyber`, `summary`, `what_to_do`, `affects_you` |
| **No tools** | The model only writes text; our code does every step. | An article that fooled the model has nothing to act with |
| **SES** | AWS's email service. In "sandbox" mode it only sends to addresses you've verified. | One plain-text email to one verified address |
| **Alarm** | CloudWatch watches a number and emails you when it goes wrong. | Problems in the news job or the watcher → an email |

## How it fits together

```mermaid
flowchart LR
    S["Schedule<br/>every hour"] --> W["Watcher Lambda<br/>no model"]
    W -- "read" --> F["BBC Technology<br/>RSS feed"]
    W -- "new? (all-or-nothing write)" --> T[("Seen stories<br/>DynamoDB, 30 days")]
    W -- "only if new cyber-looking stories:<br/>address + headline" --> N["News job<br/>second Runtime, AWS permission only"]
    N -- "read the article" --> B["Cloud browser"]
    N -- "attack check" --> G["Guardrail (P5)"]
    N -- "read only" --> M["Memory:<br/>facts about you"]
    N -- "article + facts as DATA,<br/>no tools" --> C["Claude"]
    N -- "cyber stories only,<br/>once, ≤ 3 a day" --> E["SES email<br/>to you"]
    N & W -. "problems" .-> A["Alarm → email"]
    C -. "every answer graded" .-> J["Judge:<br/>news_faithful"]
```

## One hour, step by step

```mermaid
sequenceDiagram
    participant S as Schedule
    participant W as Watcher
    participant T as Seen stories
    participant N as News job
    participant C as Claude
    participant E as SES
    S->>W: it's time
    W->>W: read the feed, keep BBC articles from the last 24 h with cyber words
    W->>T: claim each new one as "pending" (fails if already there)
    W->>N: these stories (at most 5)
    N-->>W: accepted
    W->>T: mark them "sent"
    Note over N: works in the background
    N->>N: check each address again, read the article, Guardrail check
    N->>C: article + your memories, as data
    C-->>N: is_cyber, summary, what to do, affects you
    N->>N: remove links and phone numbers from the model's text
    N->>T: mark "emailed" (fails if it already was), count today's emails
    N->>E: one plain-text email
```

## What changed compared with P5

| | P5 | P6 |
|---|---|---|
| Who starts the agent | You, in the chat page | **A schedule**, every hour (the chat agent is still there) |
| Runtimes | one (chat, sign-in required) | **two**: chat, and the news job (AWS permission only) |
| Tools for the model | several, checked by Cedar | **none** in the news job |
| Memory | read and write | the news job may **only read** it |
| Output | a chat reply | **an email**, with every link coming from our code |
| New AWS parts | — | Scheduler, a Lambda, DynamoDB, SES, CloudWatch alarms, SNS |

## The folder

```
p06background/
├── LAB.md                       ← this file
├── agentcore/
│   ├── agentcore.json           ← NEW second runtime "news", NEW judge news_faithful + online evaluation
│   ├── judges/news_faithful.txt ← NEW the news judge's instructions
│   └── cdk/lib/
│       ├── news-watcher.ts      ← NEW schedule, watcher Lambda, seen-stories table
│       └── cdk-stack.ts         ← news job permissions, email, alarms (addNewsJob)
├── app/
│   ├── watcher/handler.py       ← NEW the hourly watcher (no model)
│   └── agent/
│       ├── news.py              ← NEW the news job (entry point of the second runtime)
│       ├── news_email.py        ← NEW the email rules
│       └── main.py …            ← the chat agent, as in P5
├── tests/                       ← NEW test_watcher.py, test_news.py, test_email.py (+ P5's tests)
└── ui/                          ← the chat page (now keeps a message you send while it's answering)
```

## Steps

Set this in every new terminal. Use your own profile name, and **us-east-1**.

```bash
cd p06background
export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1
aws login --profile $AWS_PROFILE            # if your sign-in has expired (IAM user, not your email)
(cd app/agent && uv sync)
(cd agentcore/cdk && npm install)
(cd ui && uv sync)
```

**1. Check the packages** (from the lab folder; see [Keeping packages safe](../KEEPING-PACKAGES-SAFE.md)):
```bash
(cd .. && ./check-packages.sh p06background)
```

**2. Choose the address the news goes to, before deploying.** It lives only in AWS, never in the code. The deploy
reads it, and **stops if it's missing**. Then verify it with SES: AWS emails a link to click (check spam).
```bash
read -r "?News email address: " ADDR
aws sesv2 create-email-identity --email-identity "$ADDR"
aws ssm put-parameter --name /p06background/news/email --type String --value "$ADDR"
```
*Expect:* `False` (not verified yet). After you click the link,
`aws sesv2 get-email-identity --email-identity "$ADDR" --query VerifiedForSendingStatus` says `True`.

**3. Deploy.**
```bash
agentcore deploy --region us-east-1
```
The schedule starts at once. Until step 5 is done, the news job refuses every job (it doesn't know whose news it
is), and that counts as a problem for the alarm. That's expected.

**4. Create a user, set up the chat page and start it**, exactly as P4's step 4, with `p06background` in the names.
Sign in and tell the agent two or three **made-up** facts, for example *"I bank with Lloyds"* and *"I fly Ryanair a
lot"*. Wait two minutes: they become memories.

**5. Tell the news job whose news it is.** It reads Memory for this one user, chosen here on the server, never by a
caller:
```bash
POOL=$(aws cloudformation describe-stacks --stack-name AgentCore-p06background-default --query "Stacks[0].Outputs[?OutputKey=='SignInUserPoolId'].OutputValue" --output text)
SUB=$(aws cognito-idp admin-get-user --user-pool-id $POOL --username alice --query "UserAttributes[?Name=='sub'].Value" --output text)
aws ssm put-parameter --name /p06background/news/user --type String --value "$SUB"
```

**6. Get the alarms by email.** AWS emails a confirmation link: click **Confirm subscription** (if it's in spam,
click *Report not spam* first, or the link won't work).
```bash
TOPIC=$(aws cloudformation describe-stacks --stack-name AgentCore-p06background-default --query "Stacks[0].Outputs[?OutputKey=='NewsAlarmsTopic'].OutputValue" --output text)
aws sns subscribe --topic-arn $TOPIC --protocol email --notification-endpoint "$(aws ssm get-parameter --name /p06background/news/email --query Parameter.Value --output text)"
```
*Expect:* `pending confirmation`; after the click, `aws sns list-subscriptions-by-topic --topic-arn $TOPIC` shows a
full ID instead of `PendingConfirmation`.

**7. Keep the logs for 30 days.** AWS creates some log groups outside the stack (the agents' and the judges'):
```bash
for G in $(aws logs describe-log-groups --log-group-name-prefix /aws/bedrock-agentcore/ --query 'logGroups[?contains(logGroupName,`p06background`) && retentionInDays==null].logGroupName' --output text); do
  aws logs put-retention-policy --log-group-name $G --retention-in-days 30 && echo "30 days: $G"
done
```
Run it again after the news job's first run and after the first judge verdict (their log groups appear then).

**8. Stop Gmail hiding it.** The email says it's from your own address but is sent by Amazon, so Gmail may put it
in spam. In Gmail: open it, **⋮ → Filter messages like these**, *Subject contains* `Cyber news:`, tick **Never send
it to Spam**. Do the same for *From* `no-reply@sns.amazonaws.com` (the alarms).

**9. Wait for news, or nudge the watcher.** It runs every hour; to run it now:
```bash
FN=$(aws cloudformation describe-stacks --stack-name AgentCore-p06background-default --query "Stacks[0].Outputs[?OutputKey=='NewsWatcherFunction'].OutputValue" --output text)
aws lambda invoke --function-name $FN /dev/stdout
```
*Expect:* `stories_in_feed`, `new_candidates` and, if there were any, `handed_over`. A few minutes later, an email,
if at least one story really was about cybersecurity. No new cyber story this hour means no email: that's the point.

**10. Run the tests** (no AWS needed; from `app/agent`):
```bash
uv run python -I ../../tests/test_watcher.py   # the watcher: feed parsing, caps, handover, retries
uv run python -I ../../tests/test_news.py      # the news job: address checks, filters, order of steps, logs
uv run python -I ../../tests/test_email.py     # the email: once per story, 3 a day, one address, failures
```
*Expect:* every line `PASS` and `FAILURES: 0`.

## The checks (run them yourself)

**What the news job decided** (each story, then the email). The log holds no text the model wrote, only its length:
```bash
G=$(aws logs describe-log-groups --log-group-name-prefix /aws/bedrock-agentcore/runtimes/p06background_default_news --query 'logGroups[0].logGroupName' --output text)
aws logs filter-log-events --log-group-name $G --start-time $(( ($(date +%s) - 86400) * 1000 )) --filter-pattern '?NEWS_RESULT ?NEWS_EMAIL ?"not run"' --query 'events[].message' --output text | grep -o 'NEWS_[A-Z]* .*'
```

**The alarms:** `aws cloudwatch describe-alarms --alarm-name-prefix p06background-news --query 'MetricAlarms[].[AlarmName,StateValue]' --output text`
*Expect:* both `OK`.

**Emails sent today:** SES's own counter: `aws sesv2 get-account --query SendQuota.SentLast24Hours`.

**The judge's grades:** in the console, **Bedrock AgentCore → Evaluations → news_quality**, or the log group
`/aws/bedrock-agentcore/evaluations/results/p06background_default_news_quality-…`.

## How we built it

1. **Copy P5, deploy.** The copy failed twice before it worked (see Gotchas): Cedar rule names are unique in the
   whole account, and a failed first deploy leaves a log group behind.
2. **The watcher.** A Lambda with no model reads the BBC feed every hour and keeps only BBC article addresses from the
   last 24 hours that mention cyber words. A DynamoDB table remembers what it has seen, with an all-or-nothing write,
   so two runs can't both treat a story as new. An independent review (a second AI that got only the code) found ten
   gaps; each fix has a test that failed before it: caps (5 per run, 10 per day), no redirects, a total time limit,
   no `<!DOCTYPE>`, invisible characters removed, future dates ignored.
3. **The news job.** A second Runtime with no sign-in: only AWS callers with permission may start it, and only the
   watcher has that permission. It answers "accepted" at once and works in the background
   (`@app.async_task`). The model gets **no tools**; the code reads the page, runs the Guardrail, fetches memories,
   and asks the model to fill in a form. Two more reviews led to: links and phone numbers removed from the model's
   text (a fooled model could plant a link carrying your memories); memories searched by headline only (so an
   article can't choose which come back); a time limit per story; nothing the model wrote in the logs; and a
   permission rule that refuses **every** AgentCore action except the few it uses.
4. **The email.** SES, one address, plain text. A story is marked "emailed" with an all-or-nothing write before
   sending, and only stories the watcher recorded can be emailed. If SES clearly says no, the mark is undone; if
   there's no answer, the mark stays (the email may have gone, and two emails are worse than none). Another review
   found that the watcher, retrying a stuck story, could wipe the "emailed" mark and send it twice; fixed and tested.
5. **Grading.** A new judge, `news_faithful`, grades every news answer: is every fact in the article, is "affects you"
   backed by both a memory and the article, did it follow orders planted in the article? Its first result was an
   error, not a grade (see Gotchas): the news job asked the model in a way the judge can't read. Fixed by asking
   through a normal agent run, still with no tools of ours. After the fix it graded the Ryanair story **pass**: every
   fact was in the article, and "affects you" joined three memories (Ryanair, Gmail, iPhone) to what the article said.

```mermaid
flowchart TB
    R1["Review 1: watcher<br/>10 findings"] --> F1["caps, no redirects,<br/>time limit, safe XML"]
    R2["Reviews 2-3: news job<br/>9 + 4 findings"] --> F2["no links/numbers in model text,<br/>all-but permissions, per-story limit"]
    R4["Review 4: email<br/>8 findings"] --> F4["never twice, one SES try,<br/>one address only"]
    F1 & F2 & F4 --> T["Every fix has a test,<br/>and every test was checked<br/>by breaking the code on purpose"]
```

## Gotchas we hit

- **Cedar rule names must be unique in the whole account and Region,** not just inside one policy engine. P5's rules
  already had the names; P6's rule names now start with the engine's name.
- **A failed first deploy left a log group behind** (`DELETE_SKIPPED`), and the next deploy failed with "already
  exists". It was empty; deleting it fixed it.
- **An "all but these" permission rule refuses every other service too.** The first version blocked KMS, which the
  Runtime needs to unlock its own code. List the services it must leave alone.
- **A deploy uses the code as it was when it started.** One deploy began minutes before review fixes were committed,
  so the fixes weren't live. Compare the stack's update time with your last commit.
- **`put_item` replaces the whole row.** The watcher's retry would have wiped the "emailed" mark. Conditions must
  cover every field another part of the system writes.
- **Gmail puts it in spam** when an email claims to be from a gmail.com address but comes from Amazon's servers
  (that's what forgeries look like). A Gmail filter fixes it for you; the proper fix is sending from your own
  domain, with SES's DKIM records in its DNS.
- **Links in spam emails don't work.** The alarm confirmation had to be moved out of spam first.
- **AWS creates the Runtime's log group without an expiry.** Step 7 sets one.
- **The judge can only grade an agent run.** The news job first used Strands' `structured_output_async`, which asks
  the model directly. The judge's log then said `none of the spans contain the required agent invocation
  (gen_ai.operation.name=invoke_agent)`. `agent.invoke_async(prompt, structured_output_model=Verdict, limits=…)`
  fills in the same form through a normal run, which leaves that step in the trace. Check the judge's log once
  after the first run: a judge that can't read the trace fails without telling anyone.
- **`aws login` said "400 Bad Request"** after two sign-ins overlapped. One at a time, in a private window, worked.

## What it costs

Rough estimates for us-east-1 (check current AWS prices); the model is most of it:

| Part | Price | Typical use |
|---|---|---|
| Scheduler + watcher Lambda + DynamoDB | fractions of a cent per run | 24 runs a day: well under $0.01 a day |
| News job, per story | Claude Sonnet 4.6 (~4,000 tokens in, ~400 out) + browser + Guardrail + Runtime | ≈ $0.02–0.03 |
| Judge, per story | Claude Sonnet 4.6 + $0.50 per 1,000 evaluations | ≈ $0.02 |
| SES | $0.10 per 1,000 emails | nothing you'd notice |
| Two CloudWatch alarms | about $0.10 each a month | $0.20 a month |

A quiet day (no cyber news) costs almost nothing. The caps put a ceiling on a busy day: at most 10 stories,
about **$0.50**.

## Security and personal data

**Who can call what:**
- **News job:** only callers with AWS permission; the watcher is the only one we gave it to. It re-checks every
  address itself (BBC news articles only), and the user it works for comes from the server's settings, never from
  the caller. Without its settings, it refuses to run.
- **The model in the news job:** no tools. Its permissions refuse every AgentCore action except reading Memory and
  using the browser, and allow one model only.
- **Memory:** the news job may read it, never write it: nothing in an article can become a "fact" about you.
- **Email:** SES may send only from and to the one address in the settings (read at deploy time, so it's never in
  the repo), and SES's sandbox refuses any unverified address anyway.

**Untrusted content** (the feed and the articles): addresses rebuilt from a strict pattern; articles checked by the
Guardrail before the model sees them; passed as data inside labels they can't break; links and phone numbers taken
out of what the model writes; every link in the email comes from our code.

**What's stored, all in us-east-1:**

| Where | What | For how long |
|---|---|---|
| Seen-stories table | story IDs, headlines, when they were handed over and emailed; daily counts | 30 days |
| News job's log | per story: ID, headline, verdict, *lengths* of the model's text (no text) | 30 days (step 7) |
| Traces (`aws/spans`) | the full prompt, **including your memories** | 30 days |
| Judge results | each grade and its reason, which quote the article and may quote memories | 30 days (step 7) |
| Your inbox | the email, with the "affects you" line built from your memories | your choice |
| Parameter Store | your email address and your user ID | until you delete them |

**Personal data:** the "affects you" line uses your memories and goes to your inbox (here Gmail, so Google holds
it). Fine for a made-up persona; for real users you'd need consent, an EU Region for EU clients, and a decision
about which memories may leave AWS by email.

**Still open:**
- **"Affects you" isn't always consistent:** the same article got "yes" in one run and nothing in another. The judge
  measures it; a fix could be a stricter rule in the prompt or a second check in code.
- **Prompt injection is made much harder, not impossible.** A subtle article could still bend a summary. What limits
  the damage: no tools, no Memory writes, no links or numbers from the model, one recipient.
- **Stories held back by the daily limit are not emailed later** (the alarm tells you when it happens).
- **Traces keep the full prompt,** memories included, for 30 days.

## Clean up

The goal: when you're done with P6, leave nothing of it in AWS, and be able to see that for yourself.

From the lab's top folder (P1's LAB.md explains the script in more detail):

```bash
./cleanup.py p06background --check   # lists what P6 still has in AWS; changes nothing
./cleanup.py p06background           # lists it, asks you to type "p06background", deletes exactly that, then checks again
```

It deletes the stack **AgentCore-p06background-default** (both Runtimes, the schedule, the watcher, the seen-stories
table, the alarms, the Memory with **every stored memory** and **Cognito with all its users**, with no undo), plus what
lives outside it: the two Parameter Store settings (`/p06background/news/email` and `/user`), **the SES identity for
your email address**, the log groups from step 7 and the workload identities. If the SES delete fails, it keeps the
settings so a second run can still find the address.

To pause the news without deleting anything, set `NEWS_SCHEDULE_ON = false` in `cdk-stack.ts` and deploy instead.
Delete your `ui/.env.local` by hand; the script doesn't touch your laptop.

`agentcore deploy` in `p06background/` brings it back as a fresh copy, without the old memories or users.

## What to take away

- **Wake the expensive part only when needed.** A cheap watcher with no model runs every hour; the model runs only
  when there's something new.
- **Nobody watches a background agent, so give it nothing to act with.** No tools, read-only Memory, one recipient:
  the code does the steps, the model only writes.
- **Hand work over so it's never lost and never done twice.** All-or-nothing writes, "pending" until accepted, and
  when you can't tell whether something happened, prefer missing it to doing it twice.
- **Everything that leaves the system comes from code you trust:** the address, the links, the recipient.
- **Have it tell you when it breaks.** A background job that fails silently looks exactly like a quiet news day.
