# P3: Travel helper with Gateway tools, charts and sign-in

**Goal:** give the P2 agent tools that live *outside* it (behind an **AgentCore Gateway**), let it answer with
**charts**, and make it safe for more than one person: users **sign in** with Amazon Cognito, and the agent
works out who they are from a signed token, never from what the page says.

P3 also replaces the Streamlit page with **our own chat page**, and shows an estimate of what each message costs.

## The ideas, in plain words

| Term | What it is | In this lab |
|---|---|---|
| **Gateway** | One web address where an agent finds and calls tools. The tools themselves run elsewhere. | `tools`, with 2 currency tools |
| **MCP** | Model Context Protocol: the standard way an agent asks "which tools exist?" (`tools/list`) and "run this one" (`tools/call`). | The agent talks MCP to the Gateway |
| **Target** | One thing behind the Gateway that provides tools. | `currency`: a Lambda function |
| **Lambda** | A function AWS runs on demand, billed per call. | `app/tools/currency/handler.py`, live rates from the ECB |
| **Local tool** | A tool inside the agent's own code, as in P1. | time, dates, units, `show_chart` |
| **Custom extraction** | Our own instructions for what Memory may save as a "fact". | no exchange rates, no "the user asked..." |
| **Cognito user pool** | A user directory: users, passwords, and a sign-in page. | `alice`, `bob`. Only an admin can add users. |
| **App client** | The chat page's identity towards Cognito. | `ChatPage`, with a secret only the page's server knows |
| **Token (JWT)** | A short text Cognito signs: "this is user X, until 18:30". Anyone can read it; nobody can change it without breaking the signature. | The page sends it with every message |
| **`sub`** | The user's permanent Cognito ID inside the token, like `a1b2c3d4-...`. Never reused, unlike a name. | Becomes the Memory `actorId` |
| **Authorizer** | The Runtime's door check. P1 and P2 used AWS sign-in (IAM); P3 uses `CUSTOM_JWT`: "only tokens from this pool, for this app". | Checked *before* the agent's code runs |
| **MFA / TOTP** | A second factor: a 6-digit code from an authenticator app that changes every 30 seconds. | Required for every user |

## How it fits together

```mermaid
flowchart LR
    subgraph Laptop["Your laptop"]
        B["Browser<br/>(our page)"] -- "cookie only" --> S["Page server<br/>ui/server.py<br/>keeps the token"]
    end
    subgraph AWS["AWS, us-east-1"]
        C["Cognito<br/>sign-in, users"]
        R["Runtime<br/>checks the token"] --> A["Agent<br/>main.py"]
        A --> M["Memory<br/>/users/&lt;sub&gt;/..."]
        A --> G["Gateway<br/>(MCP, AWS-signed)"] --> L["Lambda<br/>currency"]
        A --> BR["Bedrock<br/>Claude Sonnet 4.6"]
    end
    L --> F["Frankfurter API<br/>ECB rates"]
    S -- "sign-in" --> C
    S -- "message + token" --> R
```

- The **browser never holds the token**: the page server keeps it and gives the browser only a cookie that page
  scripts can't read. This pattern is called *backend for frontend*.
- The **Gateway** still uses AWS sign-in (IAM). Only the agent's own role can call it, not users.

## How you sign in

The page never sees your password. It sends your browser to Cognito, and gets back a one-time code that only it
can swap for a token (the OAuth **authorization code** flow, with **PKCE** and a client secret).

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as Page server
    participant C as Cognito
    participant R as Runtime + agent
    B->>S: click "Sign in"
    S-->>B: go to Cognito (with a random state + PKCE challenge)
    B->>C: username, password, 6-digit code
    C-->>B: back to localhost:8501/oauth2callback with a one-time code
    B->>S: the code
    S->>C: code + PKCE verifier + client secret
    C-->>S: ID token (who) + access token (for the agent)
    S-->>B: a session cookie (no token)
    B->>S: a message
    S->>R: message + "Authorization: Bearer <access token>"
    Note over R: Runtime checks signature, issuer, expiry, app<br/>agent checks again, then uses sub as the user ID
```

## How one message with a chart flows

```mermaid
sequenceDiagram
    participant P as Page
    participant A as Agent
    participant C as Claude
    participant G as Gateway → Lambda
    P->>A: "Chart EUR to USD over the last month"
    A->>C: prompt (+ recalled memories)
    C-->>A: call rate_history(EUR, [USD], 30)
    A->>G: tools/call (MCP)
    G-->>A: 21 daily rates
    A->>C: the rates
    C-->>A: call show_chart(line, title, series)
    Note over A: show_chart checks the data (types, sizes, plain text)
    A-->>P: {"chart": {...}} event
    C-->>A: a short summary in words
    A-->>P: streamed text
    Note over P: the page draws the chart itself, as SVG.<br/>Nothing from the model runs as code.
```

## What changed compared with P2

```
p03gateway/                         ← a copy of p02memory, renamed so it deploys separately
├── agentcore/agentcore.json        ← NEW agentCoreGateways block; the facts strategy has a name
├── agentcore/cdk/lib/
│   ├── cdk-stack.ts                ← NEW what agentcore.json can't say (see below)
│   ├── sign-in.ts                  ← NEW the Cognito user pool, app client and sign-in page
│   └── facts-extraction-instructions.md ← NEW our rules for what Memory saves as a fact
├── app/tools/currency/handler.py   ← NEW the Lambda behind the Gateway (convert_currency, rate_history)
├── app/agent/
│   ├── main.py                     ← Gateway tools, show_chart, chart events, user ID from the token
│   ├── gateway.py                  ← NEW connects to the Gateway over MCP, signing requests with the agent's role
│   ├── sign_in.py                  ← NEW checks the token again and returns the user's sub
│   └── local_tools/                ← P1's tools.py (now basics.py) and NEW charts.py
└── ui/                             ← NEW our own page, replacing Streamlit
    ├── server.py                   ← sign-in, keeps tokens, relays messages, security headers
    ├── static/                     ← the page: HTML, CSS, JS, and a small SVG chart drawer
    ├── setup_sign_in.py            ← writes ui/.env.local from your AWS account (once)
    └── costs.py                    ← the cost estimate, with AWS prices
```

- **agentcore.json.** The Gateway and its Lambda target were added with `agentcore add gateway` and
  `agentcore add gateway-target` (already done). The tool descriptions in `toolDefinitions` are what the model reads
  to decide when to call them.
- **cdk-stack.ts** is the CDK "escape hatch": code that runs on top of what the CLI generates. Each part is marked `NEW in P3`:
  - **`addFactsInstructions`** turns the built-in facts strategy into a custom one with our instructions, and lets
    Memory's role call the model that runs them.
  - **`addMemoryExpiry`** deletes long-term memories after 365 days.
  - **`ChatSignIn`** (sign-in.ts) creates Cognito.
  - **`requireSignIn`** points the Runtime's door at that same Cognito and passes the token on to the agent.
    Because it's all in one stack, a fresh account needs **one deploy**.
  - **Log retention:** 30 days for the stack's logs.
- **main.py.** The payload's `actorId` is **ignored** now. The user is whoever the verified token says.

## Steps

Set this in every new terminal. Use your own profile name, and **us-east-1**.

```bash
cd p03gateway
export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1
aws login --profile $AWS_PROFILE            # if your sign-in has expired (IAM user, not your email)
(cd app/agent && uv sync)
(cd agentcore/cdk && npm install)
(cd ui && uv sync)
```

**1. Deploy** (a few minutes). This creates the Gateway, the Lambda, the Memory, Cognito and the runtime.

```bash
agentcore deploy --region us-east-1 2>&1 | tee deploy.log
```

**2. Run checks C0 to C5 below.**

**3. Create your users.** Only an admin can, because sign-up is off. Run this in a normal terminal window, in **zsh**
(the Mac default; `read -rs "?..."` is zsh syntax). It asks for the password without showing it or saving it in your
history. Run it once per user:

```bash
POOL=$(aws cloudformation describe-stacks --stack-name AgentCore-p03gateway-default --query "Stacks[0].Outputs[?OutputKey=='SignInUserPoolId'].OutputValue" --output text)
read -rs "?Temporary password for alice: " P && echo && aws cognito-idp admin-create-user --user-pool-id $POOL --username alice --temporary-password "$P" --message-action SUPPRESS --query 'User.[Username,UserStatus]' --output text; unset P
```

Passwords need **14+ characters**, with upper and lower case, a number and a symbol. A temporary password lasts
**1 day**. To give a new one, use `admin-set-user-password --username alice --password "$P" --no-permanent`
in the same way. There's no "forgot password" link, because no email is stored.

**4. Set up the page** (once; it needs your AWS sign-in). This writes `ui/.env.local` with the page's settings,
including the app client's secret. Only you can read the file, and git ignores it.

```bash
(cd ui && uv run python setup_sign_in.py)
```

**5. Start the page** and open http://localhost:8501. Keep this terminal for the server only: anything typed into it,
or Ctrl+C, stops it.

```bash
(cd ui && uv run python server.py)
```

**6. Sign in as alice.** Cognito asks for a permanent password, then shows a **QR code**: scan it with an
authenticator app (Google Authenticator, Microsoft Authenticator, 1Password...) and type the 6-digit code.

**7. Test it:**
1. *"How much is 100 EUR in Japanese yen?"* You see a **🔧 convert_currency · Gateway** chip. The 🧠 line says
   **Nothing recalled**: alice is new.
2. *"Chart the euro against the dollar over the last month"*: a line chart, then a summary.
3. *"Remember that my birthday is on 1 January."* Wait about 2 minutes, click **New chat**, then ask
   *"When is my birthday?"*: **🧠 Recalled 1 memory**.
4. Create **bob** (step 3), open a **private window**, sign in as bob and ask the same: **Nothing recalled**.
   bob can't reach alice's memories, whatever the page sends.
5. Open **Behind the scenes** to see every event: memories, model calls, tool requests (they arrive in pieces), charts and
   the cost estimate.

**After your first message: keep the agent's logs for 30 days.** AWS creates the agent's log group on its first
message, outside the stack, and keeps it **forever** by default. Conversations are in those logs, so limit them:
```bash
G=$(aws logs describe-log-groups --log-group-name-prefix /aws/bedrock-agentcore/runtimes/p03gateway --query 'logGroups[0].logGroupName' --output text)
aws logs put-retention-policy --log-group-name $G --retention-in-days 30
aws logs describe-log-groups --log-group-name-prefix $G --query 'logGroups[].[logGroupName,retentionInDays]' --output text
```
*Expect:* the log group's name and `30`.

## The checks (run them yourself)

**C0. Find everything** (run it first, in the same terminal; nothing is hard-coded)
```bash
RUNTIME_ID=$(aws bedrock-agentcore-control list-agent-runtimes --query "agentRuntimes[?agentRuntimeName=='p03gateway_default_agent'].agentRuntimeId" --output text)
MEMORY_ID=$(aws bedrock-agentcore-control list-memories --query "memories[?starts_with(id, 'p03gateway_default_travel_memory')].id" --output text)
GATEWAY_ID=$(aws bedrock-agentcore-control list-gateways --query "items[?starts_with(name, 'p03gateway')].gatewayId" --output text)
POOL=$(aws cloudformation describe-stacks --stack-name AgentCore-p03gateway-default --query "Stacks[0].Outputs[?OutputKey=='SignInUserPoolId'].OutputValue" --output text)
echo "runtime=$RUNTIME_ID memory=$MEMORY_ID gateway=$GATEWAY_ID pool=$POOL"
```
*Expect:* four non-empty values.

**C1. Which tools does the Gateway offer?**
```bash
agentcore gateway invoke --id $GATEWAY_ID --path /mcp --method POST --payload '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | grep -o '"name":"[^"]*"' | sort -u
```
*Expect:* `currency___convert_currency` and `currency___rate_history`. The name is `<target>___<tool>`.
The CLI signs this call with your AWS login.

**C2. Is the Gateway closed to everyone else?**
```bash
GATEWAY_URL=$(aws bedrock-agentcore-control get-gateway --gateway-identifier $GATEWAY_ID --query gatewayUrl --output text)
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "$GATEWAY_URL"
```
*Expect:* `401`. An unsigned call is refused.

**C3. Is the Runtime's door set to our Cognito?**
```bash
aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id $RUNTIME_ID --query '{allowedClients: authorizerConfiguration.customJWTAuthorizer.allowedClients, discovery: authorizerConfiguration.customJWTAuthorizer.discoveryUrl, headers: requestHeaderConfiguration.requestHeaderAllowlist, env: keys(environmentVariables)}' --output json
```
*Expect:*
- one allowed client;
- a discovery URL containing your pool ID;
- `Authorization` in the headers;
- `SIGN_IN_ISSUER` and `SIGN_IN_CLIENT_ID` among the environment variables.

**C4. Does the door turn everyone else away?**
```bash
RUNTIME_ARN=$(aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id $RUNTIME_ID --query agentRuntimeArn --output text)
aws bedrock-agentcore invoke-agent-runtime --agent-runtime-arn $RUNTIME_ARN --runtime-session-id check-$(uuidgen) --payload '{"prompt":"hi"}' --cli-binary-format raw-in-base64-out /dev/null
URL="https://bedrock-agentcore.$AWS_REGION.amazonaws.com/runtimes/$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1], safe=''))" $RUNTIME_ARN)/invocations?qualifier=DEFAULT"
curl -s -w '  -> HTTP %{http_code}\n' -X POST -H 'Content-Type: application/json' -H "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id: check-$(uuidgen)" -d '{"prompt":"hi"}' "$URL"
```
*Expect:*
- **Your AWS login** is refused: `Authorization method mismatch`. That's why `agentcore invoke` no longer works for P3.
- **No token** gets `401`.

Both are stopped before the agent runs, so they cost nothing.

**C5. Is Cognito locked down?**
```bash
aws cognito-idp describe-user-pool --user-pool-id $POOL --query 'UserPool.{adminOnly: AdminCreateUserConfig.AllowAdminCreateUserOnly, mfa: MfaConfiguration, plan: UserPoolTier, threatProtection: UserPoolAddOns.AdvancedSecurityMode}' --output table
aws cognito-idp list-users --user-pool-id $POOL --query 'Users[].[Username,UserStatus]' --output text
```
*Expect:*
- `True`, `ON`, `PLUS`, `ENFORCED`.
- Each user is `FORCE_CHANGE_PASSWORD` before their first sign-in, and `CONFIRMED` after.

**C6. Does the facts strategy use our instructions?**
```bash
aws bedrock-agentcore-control get-memory --memory-id $MEMORY_ID --query 'memory.strategies[].{name: name, type: type, override: configuration.type}' --output table
```
*Expect:*
- `travel_memory_Facts` with type `CUSTOM` and `SEMANTIC_OVERRIDE`;
- `travel_memory_Userpreference` with type `USER_PREFERENCE`.

The 365-day expiry is a newer field (`recordExpiryDurationDays`): older versions of the `aws` command don't show it at all (see "Gotchas").

**C7. Is each user's memory separate?** (after step 7)
```bash
for U in alice bob; do
  SUB=$(aws cognito-idp admin-get-user --user-pool-id $POOL --username $U --query "UserAttributes[?Name=='sub'].Value" --output text)
  echo "-- $U ($SUB)"
  aws bedrock-agentcore list-memory-records --memory-id $MEMORY_ID --namespace /users/$SUB/facts --query 'memoryRecordSummaries[].content.text' --output text | tr '\t' '\n'
done
```
*Expect:* alice's birthday under alice's ID only. Memories are filed by **Cognito ID**, not by name.

**C8. What does the Lambda log, and for how long?**
```bash
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/p03gateway --query 'logGroups[].[logGroupName,retentionInDays]' --output text
aws logs tail /aws/lambda/p03gateway-default-currency --since 3h --format short | grep tool
```
*Expect:* `30` days, and lines like `{"tool": "convert_currency", "from": "EUR", "to": "JPY"}`: only the currency pair, never
amounts or anything about the user.

**C9. The real bill.** The page's cost figure is an estimate. The real one is in **Billing and Cost Management**,
a day later. Filter by service: Bedrock, Amazon Bedrock AgentCore, Cognito, Lambda.

## Gotchas we hit

1. **The CLI made a plain HTTP Gateway.** `agentcore add gateway` set `"protocolType": "None"`. Agents need `"MCP"`.
   We changed it in agentcore.json before deploying.
2. **Memory saved exchange rates as "facts".** After a few conversions, alice's facts held sentences about each
   conversion and its rate ("On 2026-12-07 the user asked to convert 100 EUR into yen, and..."), and the model could then
   reuse yesterday's rate. Two fixes:
   - a rule in the system prompt (*never take rates from <user_context>*);
   - our own extraction instructions, so rates aren't saved in the first place.

   Records saved before the fix stay until you delete them.
3. **agentcore.json can't hold custom extraction instructions, memory expiry or sign-in.** The CLI rejects
   `CUSTOM` strategies, so the file keeps a named `SEMANTIC` strategy and `cdk-stack.ts` converts it. The compiled
   CDK code runs from `dist/lib/`, so the instructions file is found with `path.resolve(__dirname, '../../lib/...')`.
4. **A setting can look missing when it isn't.** After deploying the 365-day expiry, `aws bedrock-agentcore-control get-memory`
   showed nothing. The setting was there: that version of the `aws` command (2.36) is older than the feature, and silently
   drops fields it doesn't know. *Check with a tool that knows the field* before "fixing" anything.
5. **Short-term vs long-term memory.** Right after you say your birthday, the 🧠 line says "Nothing recalled", but the agent
   still knows, from **this chat's history**. Long-term extraction takes about 2 minutes. Test recall in a **New chat**.
6. **Restarting the page server signs everyone out.** It keeps sessions in memory only. A sign-in that started before a restart
   is refused when Cognito sends you back. That's correct (the server didn't start it); just sign in again.
7. **Typed passwords need a real terminal.** `read -rs` waits for keyboard input. Tools that run commands for you (such as an
   AI assistant's shell) can't type it, so the command just stops.
8. **The model got a currency fact backwards.** Asked which currencies the euro was stronger against, it said the opposite of
   what its own tool results showed. We didn't patch it with a prompt: it's a test case for P5 (Evaluations).
9. **Newer Claude models are blocked by quota.** The account allows 0 tokens per minute for Sonnet 5.5, Haiku 5.5 and Opus 5.5.
   The quota form only accepts values above AWS's default (6 million), so ask for a bit more than that. We use Sonnet 4.6 until
   it's approved.

## What it costs

From the AWS Price List API, us-east-1, checked 2026-12-13 (the page shows the same estimate live under each reply):

| Part | Price | One typical message |
|---|---|---|
| Model: Claude Sonnet 4.6, global | $3 / $15 per million tokens in / out | ≈ $0.02 |
| Memory lookups | $0.0005 per memory recalled | ≈ $0.001 |
| Gateway | $0.000005 per tool call | ≈ $0 |
| Lambda | 128 MB, ~0.1 s per call | ≈ $0 (free tier) |
| Runtime | per second of CPU while busy | ≈ $0.0001 |
| Custom fact extraction | runs the model after a conversation | ≈ $0.01 per conversation, not on the page |
| Cognito "Plus" | about $0.02 per user who signs in that month | a few cents a month |

So about **2–3 cents per message**, nearly all of it the model. A whole evening of testing is a dollar or two.
Sonnet 5.5 would be a third cheaper ($2 / $10), and Haiku 5.5 about 30 times cheaper ($0.10 / $0.50).

## Security and personal data

**Who can call what:**
- **Agent:** only signed-in users, through the Runtime's token check, which the agent repeats. The user ID always comes
  from the token.
- **Gateway:** only AWS-signed calls (the agent's role, or you with the CLI).
- **Users:** only an admin can create them; MFA is required; threat protection blocks leaked passwords and risky sign-ins.

**The page** is reachable only from your laptop (`127.0.0.1`):
- It only answers requests from its own address (Origin and Host checks).
- It runs only its own scripts (a strict Content Security Policy).
- It shows model text as plain text, never as HTML.
- It keeps the tokens out of the browser.

**What's stored, all in us-east-1:**

| Where | What | For how long |
|---|---|---|
| Memory | conversations (events) | 30 days |
| Memory | facts and preferences | 365 days |
| Logs | the agent's logs, conversations included | 30 days |
| Logs | the Lambda's logs (currency pairs only) | 30 days |
| Cognito | a username, a password hash and an MFA secret; no email, no phone | until the user is deleted |

**Secrets:**
- The app client secret lives in Cognito and in your `ui/.env.local` (mode 600, gitignored).
- Nothing secret is in git.

**Packages:** before each deploy, run `./check-packages.sh p03gateway` from the lab folder. It checks every
package this module installs against public lists of known security problems. What to do with a finding,
and why packages need watching at all: [Keeping packages safe](../KEEPING-PACKAGES-SAFE.md).

**Still open:**
- Packages (first scan, 13 December 2026): the agent's tracing library (OpenTelemetry) and the CDK have known
  problems, both low risk here. The fixes are in [Keeping packages safe](../KEEPING-PACKAGES-SAFE.md); P4 has them.
- The agent's role may call any Bedrock model; narrow it to the one in use.
- A hosted page would keep its secret in Secrets Manager and need HTTPS and rate limits.

## Clean up

The goal: when you're done with P3, leave nothing of it in AWS, and be able to see that for yourself.

From the lab's top folder (P1's LAB.md explains the script in more detail):

```bash
./cleanup.py p03gateway --check   # lists what P3 still has in AWS; changes nothing
./cleanup.py p03gateway           # lists it, asks you to type "p03gateway", deletes exactly that, then checks again
```

It deletes the stack **AgentCore-p03gateway-default** (the Runtime, the Gateway, the Lambda, the Memory with **every
stored memory** and **Cognito with all its users**, with no undo), plus what lives outside it: the agents' log groups,
the Lambda's log group (the stack keeps it on purpose) and the workload identities.

Delete your `ui/.env.local` by hand; the script doesn't touch your laptop.

`agentcore deploy` in `p03gateway/` brings it back as a fresh copy, without the old memories or users.

## What to take away

- **A Gateway separates the agent from its tools.** Tools can change, scale or be shared without redeploying the agent,
  and the agent finds them by asking (`tools/list`).
- **Let the model describe, and draw it yourself.** The model sends chart *data*; checked code turns it into a picture.
  Nothing the model writes runs as code.
- **Memory needs rules about what to keep.** Left to the defaults, it saved yesterday's exchange rates as facts about you.
- **Identity must come from something the user can't forge.** A signed token, checked at the door and again in the agent,
  decides whose memories are used. In P2 anyone could type `alice`; now they'd need alice's password *and* her phone.
- **Check what you got, not what you expected.** Every check above caught, or ruled out, a real problem along the way.
