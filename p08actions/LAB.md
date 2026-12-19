# P8: Acts for you, with your OK

**The goal:** let the agent **do something in the real world for you** (put an event in your Google Calendar), but
**never without your OK**. You ask "put a dinner in my calendar on Friday", the agent *proposes* the event, the chat
page shows it as a card with **Approve** and **Deny**, and only your press makes it happen. The model can't press the
button, and neither can a web page or a file that tries to trick it.

Two new ideas:
- **Acting with your account somewhere else** (outbound identity): the agent needs a key to *your* Google Calendar.
  AWS keeps that key in a **token vault**, tied to your sign-in, after you agree once on Google's own page.
- **An approval step that code enforces**: the model only proposes. Our code writes, and only after your press.

Everything from P7's chat agent stays (sign-in, tools, Memory, the Guardrail, Cedar, the judges). P7's trip planners
stay in P7: P8 starts from P7's chat agent without them.

## The ideas, in plain words

| Term | What it is | In this lab |
|---|---|---|
| **Outbound identity** | The agent acting *as you* on another service. P3 was the opposite (inbound: who may call the agent). | Your Google Calendar |
| **OAuth consent** | Google's own page asking "let AgentCore Lab manage calendars it creates?". You agree once. | The "Connect Google Calendar" link |
| **Scope** | How much the key allows. We ask for the narrowest calendar scope. | `calendar.app.created`: only calendars this app made, never your others |
| **Token vault** | AWS's safe for those keys, one per (agent, user). Our code asks for "this user's Google key" and never stores it. | AgentCore Identity, credential `google_calendar` |
| **Session binding** | After you agree, AWS checks that the person finishing the consent is the same signed-in user who started it. | `CompleteResourceTokenAuth` with your Cognito token |
| **Human in the loop** | A person approves each action. Here it's enforced by code, not by asking the model nicely. | The card's Approve button |

## How it fits together

```mermaid
flowchart LR
    You["You on the chat page<br/>(localhost:8501)"] -- "1 'put a dinner in my calendar'" --> A
    subgraph AWS["AWS"]
        A["Chat agent (Runtime)<br/>tool: propose_calendar_event"] -- "2 proposal (waits 15 min max)" --> W[("Waiting list<br/>per chat and user")]
        V[("Token vault<br/>your Google key")]
        T[("Table: your calendar's id")]
    end
    W -- "3 card: Approve / Deny" --> You
    You -- "4 Approve (a button, not a message)" --> A
    A -- "5 our code asks for your key" --> V
    A -- "6 writes the event you saw" --> G["Google Calendar<br/>'AgentCore Lab' calendar"]
    A -. "which calendar?" .-> T
```

The **model** only does step 2. Steps 4 to 6 are **our code**: the model has no tool that writes, and the event written
is the copy stored at step 2, so nothing can change it between what you saw and what gets written.

## The first time: connecting Google

```mermaid
sequenceDiagram
    participant You
    participant Page as Chat page (server.py)
    participant Agent as Agent (Runtime)
    participant Vault as AgentCore token vault
    participant Google
    You->>Page: Approve
    Page->>Agent: approve + a one-time value (state)
    Agent->>Vault: your Google key, please
    Vault-->>Agent: none yet: here's a consent link
    Agent-->>Page: "Connect Google Calendar" link
    You->>Google: agree (only calendars this app makes)
    Google->>Vault: the key (to AWS's callback address)
    Vault->>Page: /google/return?session_id=...&state=...
    Page-->>You: "Finish connecting" button (checks state, 10 minutes)
    You->>Page: Finish
    Page->>Agent: tie this consent to me
    Agent->>Vault: CompleteResourceTokenAuth (with your sign-in token)
    You->>Page: Approve again
    Agent->>Vault: your Google key
    Vault-->>Agent: key
    Agent->>Google: create the event
```

After that, Approve goes straight through, until Google's key expires (one hour, see "Left for later").

## What happened on the first run

We asked: *"Put a dinner at Time Out Market in Lisbon in my calendar next Friday from 19:30 to 21:00."*

| What we saw | Why | Fix |
|---|---|---|
| The agent proposed **Saturday 26 December** as "next Friday" | The model did date maths in its head | The card shows the weekday, **worked out by the page's code** ("Sat 26/12"), so you spot it; the tool also tells the model the real weekday |
| After a Deny, the model said a new event "has already been proposed", but there was no card | The model claimed something it hadn't done | A prompt rule: only say an event waits if the tool ran in this reply. **No card means nothing is waiting**, whatever the model says |
| "Finish connecting" was refused: "this must come from the chat page" | Our page tells browsers to hide where requests come from; for a form button that hides the page's own address too (`Origin: null`) | Accept the browser's own `Sec-Fetch-Site: same-origin` signal, and **require** the one-time value, which AWS does send back |
| Approve failed: Google said **400 Bad Request** | We sent `19:30+00:00`; Google wants seconds, `19:30:00+00:00` | Seconds in the times |
| Google said **403** to "list my calendars" | Our narrow scope may create calendars but not list them, so the agent couldn't find "AgentCore Lab" again | A tiny DynamoDB table remembers each user's calendar id |
| The second try went to the old version | Signing in again puts the page back on **prod**, which was still version 1 | Switch to staging; then move prod to version 2 once staging passed (the P5 routine) |

Then: dinner proposed for **Fri 25/12/2026**, Approve, and it was in the calendar.

## The folder

```
p08actions/
├── LAB.md                       this guide
├── agentcore/
│   ├── agentcore.json           NEW: credential "google_calendar" (GoogleOauth2, client id only); endpoints prod/staging -> v2
│   ├── .env.local               the Google client secret (git-ignored; the deploy moves it to AWS Secrets Manager)
│   └── cdk/lib/cdk-stack.ts     NEW: addGoogleCalendar(): consent permission, return address, calendar table
├── app/agent/
│   ├── calendar_actions.py      NEW: propose tool, checks, waiting list, token vault, Google writes
│   └── main.py                  NEW: the tool, button presses handled without the model, one prompt rule
├── ui/
│   ├── server.py                NEW: /api/action, /google/return, /google/finish
│   └── static/app.js, app.css   NEW: the proposal card
└── tests/
    ├── test_calendar_actions.py NEW: 54 checks (agent side)
    └── test_page_actions.py     NEW: 27 checks (page side)
```

## Steps

Signed in to AWS first: `export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1`.

**1. Google Cloud (about 10 minutes, in [console.cloud.google.com](https://console.cloud.google.com)).**
- New project `agentcore-lab`; APIs & Services → Library → **Google Calendar API** → Enable.
- **Google Auth Platform** → Get started: app name `AgentCore Lab`, audience **External**. Leave it in **Testing**,
  and under **Audience → Test users** add your own Gmail. Only test users can connect.
- **Data access** → Add or remove scopes → *Manually add scopes*:
  `https://www.googleapis.com/auth/calendar.app.created` → Add to table → Update → Save.
- **Clients** → Create client → **Web application**, name `agentcore-lab-p8`. Leave both address lists empty for now.
  Keep the window with the Client ID and secret open.

**2. Give the client to AgentCore.** Copy the **Client secret** (Google's copy icon), then run this with your Client
ID. `pbpaste |` hands the secret over from the clipboard, so it never shows on screen or in your shell history:
```bash
cd p08actions && pbpaste | agentcore add credentials oauth --name google_calendar --vendor GoogleOauth2 --provider-configuration '{"googleOauth2ProviderConfig":{"clientId":"<your client id>.apps.googleusercontent.com"}}' --client-secret -
```
Check: `agentcore/agentcore.json` has your client ID (not secret), and `agentcore/.env.local` (git-ignored) has a value
starting `GOCSPX-`.

**3. Deploy:** `agentcore deploy`. About 10 minutes for a new stack.

**4. Link the addresses** (once):
- Google needs AWS's callback address. Read it:
  ```bash
  aws bedrock-agentcore-control get-oauth2-credential-provider --name p08actions_default_google_calendar --query callbackUrl --output text
  ```
  and add it in Google → Clients → `agentcore-lab-p8` → **Authorized redirect URIs** (not *JavaScript origins*,
  which only takes a bare address). Save.
- AWS needs to know where to send you afterwards: the chat page, nowhere else. Use your agent's id from
  `aws bedrock-agentcore-control list-agent-runtimes`:
  ```bash
  aws bedrock-agentcore-control update-workload-identity --name <p08actions_default_agent-xxxx> --allowed-resource-oauth2-return-urls http://localhost:8501/google/return
  ```

**5. Your sign-in user and the page's settings** (as in P3; P8 has its own user pool):
```bash
POOL=$(aws cloudformation describe-stacks --stack-name AgentCore-p08actions-default --query "Stacks[0].Outputs[?OutputKey=='SignInUserPoolId'].OutputValue" --output text)
read -rs "?Temporary password: " P && echo && aws cognito-idp admin-create-user --user-pool-id $POOL --username <you> --temporary-password "$P" --message-action SUPPRESS --query 'User.[Username,UserStatus]' --output text; unset P
cd ui && uv run python setup_sign_in.py && uv run python server.py
```

**6. Try it** on http://localhost:8501: sign in, ask for a dinner in your calendar, check the **weekday on the card**,
press **Approve**, connect Google (it warns "Google hasn't verified this app": that's testing mode, press Continue),
press **Finish connecting**, then **Approve** again. The event appears in a new calendar called **AgentCore Lab**.

**7. New versions go to staging first** (from P5): a deploy makes a new version, but the page's *prod* and *staging*
stay pinned. Set `staging` to the new version in `agentcore.json`, deploy, test with the page's version switch, then
set `prod` and deploy again. Check which version each serves:
```bash
aws bedrock-agentcore-control list-agent-runtime-endpoints --agent-runtime-id <p08actions_default_agent-xxxx> --query "runtimeEndpoints[].[name,liveVersion]" --output text
```

**Checks you can run yourself:**
- Tests: `cd app/agent && uv run python ../../tests/test_calendar_actions.py` and
  `cd ui && uv run python ../tests/test_page_actions.py`.
- The consent permission covers this agent only: `aws iam simulate-principal-policy` with the agent's role, action
  `bedrock-agentcore:CompleteResourceTokenAuth`, on its own workload identity (allowed) and P7's (implicitDeny).

## How we built it

1. **Copied P7's chat agent** into `p08actions/` without the trip planners, and renamed everything.
2. **The propose tool** (`calendar_actions.py`): checks the event (title, local times with a real time zone, 5 minutes
   to 24 hours, from yesterday to two years ahead, short notes) and puts it on a waiting list: at most 5, each for
   15 minutes, per chat and signed-in user. It never touches the network.
3. **Button presses skip the model.** `main.py` sees `{"action": "approve", "id": ...}` and hands it to our code. The
   model never sees it. Only the signed-in user's own list can be pressed.
4. **The key comes from the vault**, asked for with your Runtime's *workload access token* (AgentCore makes it from your
   sign-in for every call). No key ever reaches our code's storage, the page, the logs or the model.
5. **The page**: a card with everything that will be written (notes too), `/api/action` for the buttons, and Google's
   return as a page with a **Finish** button that posts back with the one-time value.
6. **The stack**: the CLI already allowed the vault lookup; we added `CompleteResourceTokenAuth` (this agent only), the
   return address, and the calendar table.

## What the tests and the review caught

- **Tests:** 54 checks on the agent side, 27 on the page. Then **35 deliberate breaks** of the safety code (for example
  "write what the button press sends instead of what was proposed", "skip the one-time value", "accept a look-alike
  address"), and the tests caught every one.
- **The independent review** (a reviewer given only the code) found no way to write without your press, and asked for:
  - Google's return link alone must not finish anything (now a Finish button with the one-time value).
  - Show the notes on the card, so you approve everything that gets written.
  - Match link hosts exactly: `bedrock-agentcore.evil.example` used to pass a prefix check.
  - Take a proposal off the list *before* writing, so two presses add it once.
  - The consent permission only on this agent (not the whole account).
  - One waiting list shared by the tool and the buttons.
  - Stronger tests (exact tool list; the consent tied to the caller's own token, tested end to end).
  - It also warned that our scope might not list calendars, which is what happened.

## Gotchas we hit

- **A dependency loop** on the first deploy: pointing the permission at the agent's own identity made the agent wait
  for its permission and the permission wait for the agent. We name the identity by its pattern
  (`p08actions_default_agent-*`) instead.
- **`Origin: null`** on the Finish button (see the first run). Checks that rely on the browser's headers need testing
  in a real browser.
- **The narrow scope can't list calendars**, so the agent has to remember the calendar's id itself.
- **Prod is pinned**: a deploy alone doesn't change what the page uses.
- Google's **redirect URI** goes under *Authorized redirect URIs*; *JavaScript origins* rejects any path.
- **`(END)`** after an AWS command is a page viewer: press `q`.

## What it costs

- About **$0.02–0.04 per message** (the model), as in P7. Approve and Deny presses cost no model calls.
- The table: on demand, a fraction of a cent. The client secret in Secrets Manager: about **$0.40 a month**.
- Token vault and consent: no extra charge seen.

## Security and personal data

- **Who can write to your calendar:** only your press. The model has no writing tool; the event written is the stored
  copy; presses need your session cookie and must come from the page.
- **Keys:** the Google client secret lives only in `.env.local` (git-ignored) and then in AWS Secrets Manager. Google
  keys live in AWS's token vault. Neither is in the code, the repo, the page, the logs or the model's context.
- **Narrowest scope:** `calendar.app.created`: the agent can't see or change your other calendars.
- **Fail closed:** no credential, workload token, table or one-time value, and nothing is written.
- **Personal data:** event titles, times and places pass through the model (Bedrock, us-east-1) and may be saved by
  Memory with the chat. The table stores your Cognito id and the calendar's id. Google keeps the events. Logs keep no
  event details or keys.

## Left for later

- **Google's key lasts one hour.** Ask Google for offline access (a refresh token) so you connect once, not every hour.
- **The page forgets the version switch** when you sign in again, and doesn't show it prominently. Remember it and show it.
- **Cards don't survive a reload** (proposals wait 15 minutes in the agent's memory). Show the waiting ones again.
- **Check again at approval time**: a proposal approved 14 minutes later could start in the past.
- The CLI's default permission lets the agent fetch keys for **any** workload identity in the account; narrow it.
- To let other people use it, Google needs the app **verified**, and the page needs a real https address.
- The first tries left **two empty "AgentCore Lab" calendars** (delete them in Google Calendar).

## Clean up

The goal: when you're done with P8, leave nothing of it in AWS, and be able to see that for yourself.

From the lab's top folder (P1's LAB.md explains the script in more detail):

```bash
./cleanup.py p08actions --check   # lists what P8 still has in AWS; changes nothing
./cleanup.py p08actions           # lists it, asks you to type "p08actions", deletes exactly that, then checks again
```

It deletes the stack **AgentCore-p08actions-default** (the agent, the Gateway, the calendar table, the Memory with
**every stored memory** and **Cognito with its users**, with no undo), plus the **stored Google Calendar credential**
(`p08actions_default_google_calendar` and its secret), the log groups and the workload identities.

Google's side isn't in AWS, so do it by hand: remove AgentCore Lab's access at
[myaccount.google.com/permissions](https://myaccount.google.com/permissions), delete the "AgentCore Lab" calendars, and
delete the `agentcore-lab` Google Cloud project if you're done with it.
Delete your `ui/.env.local` by hand; the script doesn't touch your laptop.

`agentcore deploy` in `p08actions/` brings it back as a fresh copy, without the old memories or users.
