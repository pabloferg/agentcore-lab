# AgentCore lab: one agent, built up one piece at a time

Each prototype adds one AgentCore piece on top of the last. By the end, you've
deployed, secured, observed and evaluated an agent with every main piece.

| # | Prototype | AgentCore pieces |
|---|-----------|------------------|
| 1 | **Travel helper**: Strands agent with four offline tools | Runtime, Observability |
| 2 | **Personal assistant that remembers you**: same agent, remembers preferences across sessions | Memory (short-term + long-term strategies) |
| 3 | **Tool-connected agent**: your own API/Lambda exposed as MCP tools, with sign-in in front of the agent | Gateway, Identity (inbound OAuth with Cognito, outbound credentials) |
| 4 | **Data-analyst agent**: uploads a CSV, writes and runs Python, reads a web page | Code Interpreter, Browser |
| 5 | **Guardrailed agent**: attack it with prompt injection, then defend it (a code rule, a Bedrock Guardrail, Cedar policies on tool calls), grade its answers, and ship changes through staging | Policy, Evaluations (online + on demand), runtime endpoints, Bedrock Guardrails |
| 6 | **Background agent**: every hour, a cheap watcher checks BBC Technology news; when a new cybersecurity story appears, a second agent (no chat, no tools) reads it and emails you a summary, what to do and whether it affects you, at most 3 a day | Runtime async tasks (a second, IAM-only Runtime), EventBridge Scheduler, plus SES, DynamoDB and CloudWatch alarms |

```mermaid
flowchart LR
    P1["P1 Travel helper<br/>Runtime, Observability"] --> P2["P2 Remembers you<br/>+ Memory"]
    P2 --> P3["P3 Tools and sign-in<br/>+ Gateway, Identity"]
    P3 --> P4["P4 Data analyst<br/>+ Code Interpreter, Browser"]
    P4 --> P5["P5 Guardrails<br/>+ Policy, Evaluations"]
    P5 --> P6["P6 Background agent<br/>everything, on a schedule"]
```

## After the six: four more modules

They cover what teams that build agents for a living do beyond the six prototypes: long jobs,
changing things in real systems, company documents and voice.

| # | Module | AgentCore pieces |
|---|--------|------------------|
| 7 | **Long tasks with helpers** (`p07helpers/`): a trip planner writes a trip pack as files on its desk, reads a skill when it needs it, hands each city to a helper, and asks a currency helper in another Runtime over A2A. Built twice: ready-made (a harness) and in our own code | Managed harness, session storage, skills, sub-agents, agent-to-agent (A2A) |
| 8 | **Acts for you, with your OK** (`p08actions/`): the agent proposes an event for your Google Calendar, the page shows it with Approve and Deny, and only your press makes our code write it, with the narrowest Google permission | Identity outbound (token vault, Google consent tied to your sign-in), an approval step enforced in code |
| 9 | **Knows your documents** (`p09docs/`): answers from a company's documents, names the file each fact came from, and treats a document that gives orders as text, not as orders | Knowledge base (managed), Bedrock Guardrails on retrieved passages, P5's judges |
| 10 | **Talk to it** (`p10voice/`): call the agent from the page, ask out loud and hear it answer from the same documents, with captions and sources; one call at a time and 30 minutes a day per user | Runtime two-way streaming (WebSocket), a speech model (Amazon Nova 2.5 Sonic), per-user limits in DynamoDB |

```mermaid
flowchart LR
    P6["P6 Background agent"] --> P7["P7 Long tasks<br/>+ harness, skills, helpers"]
    P7 --> P8["P8 Acts for you<br/>+ Identity outbound, approvals"]
    P8 --> P9["P9 Knows your documents<br/>+ Knowledge base"]
    P9 --> P10["P10 Talk to it<br/>+ two-way streaming, speech"]
```

Each folder (`p01hello/`, `p02memory/`, ...) starts as a copy of the previous one, and its `LAB.md` is the guide:
the ideas, the steps, checks to run yourself, and diagrams.

---

## AWS in five minutes (new to AWS? start here)

**The goal:** if you've never used AWS, this gets you a safe account and a laptop that can talk to it, ready
for P1. Reading it takes five minutes; doing it takes about half an hour, most of it waiting for
emails and codes.

### What AWS is, in plain words

- **AWS** rents you computers and ready-made services (databases, AI models, email...) by the minute.
  You pay only for what you use, and nothing has a monthly fee until you create it.
- **An AWS account** is one bill plus one box that holds everything you build. Every service, every agent,
  every log in this course lives inside it.
- **A region** is where in the world things run. This course uses **`us-east-1` (N. Virginia)** for
  everything. The console shows one region at a time (top right). If something seems to be missing, check
  the region first.
- **Two ways in:** the **console** (the website, aws.amazon.com, for clicking and looking) and the **CLI**
  (the `aws` command on your laptop, for typing). They see the same account.
- **IAM** (Identity and Access Management) decides who can sign in to the account and what each one may do.

### 1. Create the account

Go to [aws.amazon.com](https://aws.amazon.com) → **Create an AWS account**. You'll need an email address,
a card and a phone for a verification code. Choose the free **Basic support** plan.

If sign-up asks you to choose between a **Free plan** and a **Paid plan**, choose the **Paid plan**. Both get
starter credits (at least $100 when this was written). The Free plan blocks some features, and one of them is
the "global" kind of Claude model this course uses, so P1 would fail. You still pay nothing beyond the
credits until you use more, and the budget alert in the next step tells you when.

### 2. Two sign-ins, two jobs

The email you signed up with is the **root user**. It can do anything, including close the account and
change the card, so you lock it away and make a second sign-in for daily work.

```mermaid
flowchart TB
    Acct["Your AWS account<br/>(one bill, one box for everything)"]
    Acct --> Root["Root user<br/>signs in with your email<br/>billing and emergencies only"]
    Acct --> Admin["IAM user, e.g. lab-admin<br/>signs in with account ID + username<br/>all daily work"]
    Admin --> CLI["CLI profile, e.g. agentcore-lab<br/>aws login, no keys stored"]
```

1. **Protect the root user.** Signed in with your email: account name (top right) → **Security credentials**
   → **Assign MFA device**. An authenticator app on your phone is fine.
2. **While you're still root, two billing settings.** Billing → **Budgets** → create a monthly cost budget
   (for example £20) with email alerts, so a mistake costs a few pounds, not hundreds. Then account name →
   **Account** → **IAM user and role access to Billing information** → **Activate**. Without it, even an
   admin user can't see the bill.
3. **Create your daily sign-in.** Open **IAM** → **Users** → **Create user**:
   - User name: something like `lab-admin`.
   - Tick **Provide user access to the AWS Management Console**, choose **I want to create an IAM user**,
     and set your own password.
   - Permissions: **Attach policies directly** → **AdministratorAccess**.
   - At the end, note the **console sign-in URL**. It contains your 12-digit **account ID**.
4. **Sign out, and sign in as the new user.** On the sign-in page choose **IAM user**, then type the account
   ID and the user name (`lab-admin`), **not your email**. Typing the email here is the most common
   sign-in mistake: it fails with "Authentication failed". Then give this user MFA too (account name →
   **Security credentials** → **Assign MFA device**).

From now on you use `lab-admin` for everything, and the root user only for billing or if you're locked out.

**Security:** `AdministratorAccess` can do anything in the account. That's fine for a personal learning
account with MFA, but never share this sign-in or use it for a company account. Teams normally use
**IAM Identity Center** instead (one sign-in for many accounts), and some people also put each project in its
own AWS account with **AWS Organizations**. Both are optional here.

### 3. Connect your laptop, with no keys

Older guides tell you to create **access keys** (a long-lived ID and secret saved on your laptop). Don't:
anyone who gets them can use your account until you delete them. The AWS CLI (version 2.32 or newer,
check with `aws --version`) can sign in through the browser instead:

```bash
aws login --profile agentcore-lab
```

A browser page opens: sign in as `lab-admin` as above. If it asks for a region, type `us-east-1`. The CLI keeps
short-lived credentials that renew themselves for a while; when they run out, run the same command again.
`aws logout --profile agentcore-lab` removes them.

Check it worked. It prints your account ID and `user/lab-admin`:

```bash
aws sts get-caller-identity --profile agentcore-lab
```

The **profile** name (`agentcore-lab` here) is just a label for this sign-in on your laptop. Each `LAB.md`
starts with `export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1`: put your profile name there.

## One-time setup on your laptop

The commands in this lab are written for a Mac (the default zsh shell). On Linux or in WSL they work in bash too,
except a few: replace `pbcopy`/`pbpaste` with `xclip -selection clipboard` (or paste by hand), and replace
zsh's `read -rs "?Prompt: " VAR` with bash's `read -rsp "Prompt: " VAR`.

1. **Tools**: Node 20+, Python 3.10+, [uv](https://docs.astral.sh/uv/), AWS CLI v2.
   ```bash
   npm install -g @aws/agentcore      # the new AgentCore CLI (v1.x)
   ```
   Note: the older Python `bedrock-agentcore-starter-toolkit` CLI is deprecated. Many
   courses and blog posts still use its commands (`agentcore configure`, `agentcore launch`).
   The new CLI uses `agentcore create / dev / deploy / invoke`, as below.
2. **AWS account**:
   - **Set a budget alert first**, under Billing → Budgets (e.g. £20/month), before deploying anything
     (step 2 of AWS in five minutes, if you followed it).
   - New to AWS? Do **AWS in five minutes** above first. You need a daily sign-in with admin rights
     (not the root user) and a CLI profile: `aws login --profile <your-profile>` for an IAM user, or
     `aws configure sso` if you use IAM Identity Center.
   - Use the **region `us-east-1` (N. Virginia)**.
     The whole lab was built and tested there: every AgentCore feature is available, and the Claude model
     we use (`global.anthropic.claude-sonnet-4-6`) has quota there. Each `LAB.md` starts with
     `export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1`, and the AWS console must be switched to
     N. Virginia too, or your resources won't show up.
   - In the Bedrock console (N. Virginia), open **Model access** and make sure Anthropic Claude models are enabled.
     The first time, Anthropic models ask you to fill in a short use-case form.
     Newer Claude models can show a quota of 0 in a new account. If a model call fails with a quota or
     throttling error, use the model above.
3. **Optional, and a good way to learn: an AI coding assistant.** This lab was built step by step with
   Claude Code. Open the lab's folder in yours and ask it to teach you, starting with P1. [`AGENTS.md`](AGENTS.md)
   tells it how: one step at a time, in plain words, stopping before anything that costs money, and flagging
   security risks as they come up. Claude Code reads it through `CLAUDE.md`, and many other assistants read
   `AGENTS.md` by themselves; with any other, ask it to read `AGENTS.md` first.

## How the CLI works (read this first if you're new)

A **CLI** (command-line interface) is a program you control by typing commands instead of clicking.
In this lab, "the CLI" usually means **`agentcore`**.

Think of it as a builder working from a plan:

- **The plan** is one file per prototype: `agentcore/agentcore.json`. It lists what the project needs,
  e.g. "one agent, one Memory, one Gateway with a currency tool".
- **The builder** is the `agentcore` command. It edits the plan, prepares everything, and builds the real things in AWS.

It always works in three stages, and **only the last one touches AWS or costs money**:

```mermaid
flowchart LR
    subgraph Laptop["Your laptop: free, nothing in AWS yet"]
        A["1. agentcore add<br/>writes the plan<br/>(agentcore.json)"] --> B["2. agentcore build<br/>blueprint + code zips<br/>(agentcore/cdk/cdk.out)"]
    end
    subgraph AWS["AWS: costs money"]
        C["3. agentcore deploy<br/>creates the real resources"]
    end
    B --> C
```

| Command | In plain words | Touches AWS? |
|---|---|---|
| `agentcore add memory / gateway / gateway-target` | "Write this piece into the plan." | No, it only edits `agentcore.json` |
| `agentcore build` | "Turn the plan into a detailed blueprint and zip the code, but don't send it." Useful to check before paying for anything. | No |
| `agentcore deploy` | "Send the blueprint to AWS and build it all." | **Yes**, it creates billed resources |
| `agentcore status`, `logs`, `traces`, `invoke` | Look at what's deployed, or talk to it | Reads only (`invoke` costs the model call) |

Mistakes are free to fix on the laptop, so look at what `add` wrote before you deploy. In P3, `add gateway`
quietly set a default (`"protocolType": "None"`) that we didn't want. We spotted it in `agentcore.json`
and changed it to `"MCP"` before anything reached AWS.

**Other CLIs in this lab, each with one job:**

| Command | Its job |
|---|---|
| `agentcore` | Builds and runs AgentCore projects (plan → AWS) |
| `aws` | Looks at or changes anything in your AWS account (`aws login`, the checks in each `LAB.md`) |
| `git` | Saves versions of the lab, like "track changes" for a folder |
| `uv` | Installs the Python libraries a project needs and runs Python with them |
| `npm` | Installs Node.js tools: the `agentcore` CLI itself and the CDK it uses |

**A safe habit:** run anything that stays on your laptop or only reads from AWS freely. Pause before anything
that creates or deletes things in AWS (`deploy`, `remove`), and check what it's about to do.

## Tearing things down

Deployed resources cost money while they exist. One script removes everything a module put in AWS, from the lab's
top folder:

```bash
./cleanup.py p02memory --check   # lists what the module still has in AWS; changes nothing
./cleanup.py p02memory           # lists it, asks you to type the module name, deletes exactly that, checks again
```

It deletes the module's stack and what its agents make outside the stack (log groups, workload identities, stored
credentials, its Parameter Store settings), and leaves your laptop as it is, so `agentcore deploy` in the module
brings it back. Each module's `LAB.md` ends with a **Clean up** section saying what goes and anything outside AWS
to do by hand. (The CLI's own `agentcore remove all` + `agentcore deploy` empties `agentcore/agentcore.json`, and
fails for modules whose CDK code expects the agent to exist, which is why the script deletes the stack directly.)

When you've finished the whole course and cleaned up every module, two things shared by every module are left:
- The **CDKToolkit** stack that your first deploy created. Its encryption key costs about $1 a month, and its bucket
  holds every past deploy package. In **S3**, open the `cdk-...-assets-...` bucket and **Empty** it (it keeps old
  versions; Empty removes those too). Then delete the stack in **CloudFormation → Stacks** (it deletes the image
  repository and schedules the key for deletion), and finally delete the now-empty bucket, which the stack leaves
  behind on purpose. If you deploy again later, `agentcore deploy` sets it all up again.
- Your budget alert, which is worth keeping.

**In this repo:** all ten modules, P1 to P10 (`p01hello/` to `p10voice/`).
Nothing here is tied to an AWS account: your first `agentcore deploy` fills in `agentcore/aws-targets.json`
with your own. That file then holds your account number, so if you push your copy anywhere public, keep it out:
`git update-index --skip-worktree p0*/agentcore/aws-targets.json` (the CLI's `agentcore/.cli/` folder is git-ignored).
Before each deploy, run `./check-packages.sh <module>`: see [Keeping packages safe](KEEPING-PACKAGES-SAFE.md).

## Licence

The code is under the [MIT licence](LICENSE). The written guides (the `.md` files) are under
[CC BY 4.0](LICENSE-docs): reuse and adapt them, including for your own courses, as long as you credit the source.
