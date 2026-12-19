#!/usr/bin/env python3
"""Removes everything one module put in your AWS account, so it stops costing anything.

    ./cleanup.py p02memory --check   only list what the module still has in AWS (changes nothing)
    ./cleanup.py p02memory           list it, ask you, then delete exactly what it listed

Sign in first, as for a deploy:  export AWS_PROFILE=<your-profile> AWS_REGION=us-east-1

What goes:
  - the module's CloudFormation stack, AgentCore-<module>-default, with everything in it (agents,
    Memory with every stored memory, Cognito with its users, Gateway, Lambdas, tables, ...);
  - what the agents make for themselves outside the stack: log groups, quality-judge result logs,
    workload identities (the names agents use to prove who they are to other services);
  - log groups the stack is set to keep when it's deleted;
  - credentials the CLI stored for the module (P8's Google Calendar one, with its secret);
  - the module's Parameter Store settings (/<module>/...) and any SES email identity they name (P6),
    unless the module also has other targets, which may use them.
What stays: everything on your laptop, so `agentcore deploy` in the module brings it back.
Shared by every module, so never touched: the CDKToolkit stack and its bucket, the account-wide trace
settings, your budget. The README's end-of-course section covers those.

Safety: it reads the account, region and names from the module's own files; stops if you're signed in
to another account; only deletes names of this module's 'default' target (never another target's, even
one called default-eu); asks you to type the module name; deletes only what it listed; and never says
"nothing left" unless every lookup worked. Standard library only; it calls the AWS CLI you already use.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TARGET = "default"
CUT = 25  # CloudFormation shortens the stack name to this many characters inside generated Lambda names


class AwsError(Exception):
    pass


def aws(region, *args):
    """Runs one AWS CLI command and returns its JSON answer (None if empty). Raises AwsError."""
    env = dict(os.environ, AWS_REGION=region, AWS_DEFAULT_REGION=region, AWS_PAGER="")
    try:
        r = subprocess.run(["aws", *args, "--output", "json"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env=env)
    except FileNotFoundError:
        sys.exit("The AWS CLI isn't installed (the README's setup step 1 installs it).")
    if r.returncode != 0:
        text = (r.stderr or r.stdout).strip()
        raise AwsError(text.splitlines()[-1] if text else f"exit {r.returncode}")
    return json.loads(r.stdout) if r.stdout.strip() else None


def stack_missing(err):
    return "ValidationError" in str(err) and "does not exist" in str(err)


def prefixes(project, target):
    """The names one target's resources start with, by kind."""
    p, t, u = project, target, target.replace("-", "_")   # names joined with _ turn the target's - into _
    return {
        "group": [f"/aws/bedrock-agentcore/runtimes/{p}_{u}_",
                  f"/aws/bedrock-agentcore/runtimes/harness_{p}_{u}_",
                  f"/aws/bedrock-agentcore/evaluations/results/{p}_{u}_",
                  f"/aws/lambda/{p}-{t}-",
                  f"AgentCore-{p}-{t}-"],
        "id": [f"{p}_{u}_", f"{p}-{t}-", f"harness_{p}_{u}_"],
        "cred": [f"{p}_{t}_"],
    }


def read_module(module):
    folder = ROOT / module
    if not re.fullmatch(r"p\d\d[a-z]+", module) or not (folder / "agentcore" / "agentcore.json").is_file():
        sys.exit(f"'{module}' isn't a module folder here. Use one of: "
                 + ", ".join(sorted(p.parent.parent.name for p in ROOT.glob("p*/agentcore/agentcore.json"))))
    try:
        project = json.loads((folder / "agentcore/agentcore.json").read_text())["name"]
        targets = json.loads((folder / "agentcore/aws-targets.json").read_text())
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"Couldn't read {module}/agentcore/: {e}")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", project):
        sys.exit(f"Unexpected project name {project!r}; stopping.")
    others = [t.get("name") for t in targets if t.get("name") and t.get("name") != TARGET]
    if others:
        print(f"Note: this only cleans the '{TARGET}' target. Other targets found, left alone: {', '.join(others)}")
    mine = [t for t in targets if t.get("name") == TARGET]
    return folder, project, (mine[0] if mine else None), others


class Inventory:
    """Everything of one module's 'default' target found in AWS. `problems` lists lookups that failed."""

    def __init__(self, project, region, other_targets):
        self.p, self.region, self.other_targets = project, region, other_targets
        self.stack = f"AgentCore-{project}-{TARGET}"
        self.mine = prefixes(project, TARGET)
        self.theirs = {t: prefixes(project, t) for t in other_targets}
        # Lambda names made by CloudFormation start with the stack name cut short, e.g. AgentCore-p07helpers-defa-.
        # If another target's stack name cuts to the same text, such a name could be either's: don't delete it.
        self.cut = self.stack[:CUT]
        self.cut_shared = any(f"AgentCore-{project}-{t}"[:CUT] == self.cut for t in other_targets)
        self.problems = []
        self.stack_checked, self.stack_status = False, None
        self.stack_resources, self.stack_groups = [], []
        self.groups, self.ids, self.creds, self.ssm, self.ses = [], [], [], [], []
        self.kept, self.others, self.other_targets_items = [], [], []
        self.look()

    def ask(self, what, *args):
        try:
            return aws(self.region, *args)
        except AwsError as e:
            self.problems.append(f"{what}: {e}")
            return None

    def owner(self, name, kind):
        """Which target a name belongs to: the one with the longest matching prefix (None if no target's)."""
        if kind == "group" and name.startswith("/aws/lambda/AgentCore-"):
            # Lambda names CloudFormation made: matched on the cut-short stack name only.
            if name.startswith(f"/aws/lambda/{self.cut}-"):
                return "ambiguous" if self.cut_shared else TARGET
            for t in self.other_targets:
                if name.startswith(f"/aws/lambda/{f'AgentCore-{self.p}-{t}'[:CUT]}-"):
                    return t
            return None
        best, best_len = None, 0
        for target, table in [(TARGET, self.mine), *self.theirs.items()]:
            for x in table[kind]:
                if name.startswith(x) and len(x) > best_len:
                    best, best_len = target, len(x)
        return best

    def look(self):
        p = self.p
        try:
            out = aws(self.region, "cloudformation", "describe-stacks", "--stack-name", self.stack)
            self.stack_status = out["Stacks"][0]["StackStatus"]
            self.stack_checked = True
        except AwsError as e:
            if stack_missing(e):
                self.stack_checked = True
            else:
                self.problems.append(f"stack: {e}")
        if self.stack_status:
            out = self.ask("stack resources", "cloudformation", "list-stack-resources", "--stack-name", self.stack)
            for r in (out or {}).get("StackResourceSummaries", []):
                kind, pid = r["ResourceType"], r.get("PhysicalResourceId", "")
                if kind == "AWS::CDK::Metadata":
                    continue
                self.stack_resources.append((kind, pid))
                # Exact names of log groups that can outlive the stack: its own, and its Lambdas' logs.
                if kind == "AWS::Logs::LogGroup" and pid:
                    self.stack_groups.append(pid)
                if kind == "AWS::Lambda::Function" and pid:
                    self.stack_groups.append(f"/aws/lambda/{pid}")
        in_stack = {pid for _, pid in self.stack_resources} | set(self.stack_groups)

        out = self.ask("log groups", "logs", "describe-log-groups")
        all_groups = [g["logGroupName"] for g in (out or {}).get("logGroups", [])]
        self.groups = [g for g in all_groups if g not in in_stack and self.owner(g, "group") == TARGET]

        out = self.ask("workload identities", "bedrock-agentcore-control", "list-workload-identities")
        all_ids = [w["name"] for w in (out or {}).get("workloadIdentities", [])]
        self.ids = [n for n in all_ids if self.owner(n, "id") == TARGET]

        for kind in ("oauth2", "api-key"):
            out = self.ask(f"{kind} credentials", "bedrock-agentcore-control", f"list-{kind}-credential-providers")
            self.creds += [(kind, c["name"]) for c in (out or {}).get("credentialProviders", [])
                           if self.owner(c["name"], "cred") == TARGET]

        # Settings under /<module>/ (plain values only: nothing is decrypted), and SES identities they name.
        out = self.ask("Parameter Store", "ssm", "get-parameters-by-path", "--path", f"/{p}/", "--recursive")
        params = (out or {}).get("Parameters", [])
        ssm = [x["Name"] for x in params]
        ses = []
        for value in sorted({x.get("Value", "") for x in params if x.get("Type") == "String"}):
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
                continue
            try:
                aws(self.region, "sesv2", "get-email-identity", "--email-identity", value)
                ses.append(value)
            except AwsError as e:
                if "NotFoundException" not in str(e):
                    self.problems.append(f"SES identity: {e}")
        if self.other_targets:   # every target of the module reads these: keep them while others exist
            self.kept = [f"setting {n}" for n in ssm] + [f"SES identity {e}" for e in ses]
        else:
            self.ssm, self.ses = ssm, ses

        # Anything else with the module's name in it: listed, never deleted by this script.
        listed = in_stack | set(self.groups) | set(self.ids) | set(ssm) | {c for _, c in self.creds}
        cred_secrets = tuple(f"bedrock-agentcore-identity!default/{k}/{c}" for k, c in self.creds)
        for what, args, key, field in [
            ("log group", None, None, None),
            ("workload identity", None, None, None),
            ("S3 bucket", ["s3api", "list-buckets"], "Buckets", "Name"),
            ("Lambda function", ["lambda", "list-functions"], "Functions", "FunctionName"),
            ("DynamoDB table", ["dynamodb", "list-tables"], "TableNames", None),
            ("secret", ["secretsmanager", "list-secrets"], "SecretList", "Name"),
            ("Cognito user pool", ["cognito-idp", "list-user-pools", "--max-results", "60"], "UserPools", "Name"),
        ]:
            if what == "log group":
                names = all_groups
            elif what == "workload identity":
                names = all_ids
            else:
                out = self.ask(f"{what}s", *args)
                names = [i[field] if field else i for i in (out or {}).get(key, [])]
            for n in names:
                if p.lower() not in n.lower() or n in listed or n.startswith(cred_secrets):
                    continue
                bare = re.sub(r"^bedrock-agentcore-identity!default/[a-z0-9-]+/", "", n)   # a credential's secret
                owners = {self.owner(n, k) for k in ("group", "id")} | {self.owner(bare, "cred")}
                owners -= {None}
                if owners and TARGET not in owners:
                    self.other_targets_items.append((what, n))
                else:
                    self.others.append((what, n))

    def count(self):
        return (len(self.stack_resources) + (1 if self.stack_status and not self.stack_resources else 0)
                + len(self.groups) + len(self.ids) + len(self.creds) + len(self.ssm) + len(self.ses)
                + len(self.others))

    def show(self):
        def block(title, items):
            print(f"  {title}:" if items else f"  {title}: none")
            for i in items:
                print(f"    {i}")
        if self.stack_status:
            print(f"  Stack {self.stack} ({self.stack_status}), {len(self.stack_resources)} resources:")
            counts = {}
            for kind, _ in self.stack_resources:
                counts[kind] = counts.get(kind, 0) + 1
            for kind in sorted(counts):
                print(f"    {counts[kind]:>3} {kind}")
            if self.stack_groups:
                print("    (log groups that can outlive the stack are deleted after it)")
        elif self.stack_checked:
            print(f"  Stack {self.stack}: gone")
        else:
            print(f"  Stack {self.stack}: couldn't check")
        block("Log groups outside the stack", self.groups)
        block("Workload identities", self.ids)
        block("Stored credentials (with their secrets)", [f"{c} ({k})" for k, c in self.creds])
        block("Parameter Store settings", self.ssm)
        block("SES email identities named in those settings", self.ses)
        if self.kept:
            print("  Kept because other targets of this module may use them (not counted):")
            for i in self.kept:
                print(f"    {i}")
        if self.other_targets_items:
            print("  Belonging to other targets of this module (left alone, not counted):")
            for what, n in self.other_targets_items:
                print(f"    {what}: {n}")
        if self.others:
            print("  Also named after this module, NOT deleted by this script (look at these yourself):")
            for what, n in self.others:
                print(f"    {what}: {n}")
        for problem in self.problems:
            print(f"  Couldn't check {problem}")


def verdict(inv, check_only):
    if inv.problems:
        print("Couldn't check everything (see above). Run the check again in a minute.")
        return 1
    n = inv.count()
    if n == 0:
        print(f"Nothing of {inv.p} ({TARGET}) is left in AWS.")
        return 0
    print(f"{n} thing(s) of {inv.p} ({TARGET}) still in AWS.")
    return 0 if check_only else 1


def forget_deployment(folder):
    """Drops the 'default' entry from the CLI's record of deployments, as the CLI's own teardown does."""
    state = folder / "agentcore/.cli/deployed-state.json"
    if not state.is_file():
        return
    try:
        data = json.loads(state.read_text())
        if TARGET in data.get("targets", {}):
            del data["targets"][TARGET]
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            tmp.replace(state)
            print(f"Removed '{TARGET}' from {state.relative_to(ROOT)}")
    except (OSError, ValueError, AttributeError) as e:
        print(f"Note: couldn't update {state.relative_to(ROOT)} ({e}); remove its '{TARGET}' entry by hand.")


def main():
    args = sys.argv[1:]
    check_only = "--check" in args
    args = [a for a in args if a != "--check"]
    if len(args) != 1:
        sys.exit(__doc__.split("\n\n")[1])
    folder, project, target, other_targets = read_module(args[0].rstrip("/"))
    if not target:
        print(f"{project} has never been deployed to '{TARGET}' ({folder.name}/agentcore/aws-targets.json). Nothing to remove.")
        return 0
    account, region = target.get("account"), target.get("region")
    try:
        signed_in = aws(region, "sts", "get-caller-identity")["Account"]
    except AwsError as e:
        print(f"Couldn't reach AWS as you. If your sign-in expired, run 'aws login'. AWS said: {e}")
        return 1
    if signed_in != account:
        print(f"You're signed in to account {signed_in}, but {project} was deployed to {account}. Stopping; nothing changed.")
        return 1

    print(f"== {project} ({TARGET}) in account {account}, {region}")
    inv = Inventory(project, region, other_targets)
    inv.show()
    if check_only:
        return verdict(inv, True)
    if inv.problems:
        print("Some lookups failed, so it's not safe to delete yet. Nothing changed.")
        return 1
    if inv.count() == 0:
        forget_deployment(folder)   # e.g. an earlier run whose stack finished deleting after it stopped
        return verdict(inv, False)
    if inv.others:
        print("Note: the 'Also named after this module' items above stay; this script doesn't know them.")

    print("\nThis deletes the things listed above, with no undo: stored memories, sign-in users, logs and")
    print("settings go for good. Your code stays, and 'agentcore deploy' makes a new deployment from it.")
    try:
        answer = input(f"Type the module name ({project}) to go ahead: ").strip()
    except EOFError:
        answer = ""
    if answer != project:
        print("Stopped; nothing changed.")
        return 1

    failed = []

    def delete(what, missing_code, *args):
        try:
            aws(region, *args)
            print(f"Deleted {what}")
        except AwsError as e:
            if missing_code in str(e):
                print(f"Already gone: {what}")
            else:
                print(f"Couldn't delete {what}: {e}")
                failed.append(what)

    # 1. The stack, deleted directly. (The CLI's own teardown first builds the emptied project, which
    #    fails for modules whose CDK code expects the agent to exist.)
    if inv.stack_status:
        print(f"Deleting stack {inv.stack} (this can take 5 to 15 minutes)...")
        try:
            aws(region, "cloudformation", "delete-stack", "--stack-name", inv.stack)
            aws(region, "cloudformation", "wait", "stack-delete-complete", "--stack-name", inv.stack)
        except AwsError as e:
            try:
                status = aws(region, "cloudformation", "describe-stacks", "--stack-name", inv.stack)["Stacks"][0]["StackStatus"]
            except AwsError:
                status = "unknown"
            if status == "DELETE_IN_PROGRESS":
                print("The stack is still being deleted. Nothing else was touched; run this again in a few minutes.")
            else:
                print(f"The stack didn't delete ({status}): {e}")
                print("Open CloudFormation -> Stacks -> Events to see which resource held it up, then run this again.")
            return 1
        try:
            aws(region, "cloudformation", "describe-stacks", "--stack-name", inv.stack)
            print("The stack still exists, so nothing else was touched. Run this again later.")
            return 1
        except AwsError as e:
            if not stack_missing(e):
                print(f"Couldn't confirm the stack is gone: {e}")
                return 1
        print(f"Deleted stack {inv.stack}")
    forget_deployment(folder)

    # 2. What lives outside the stack, exactly as listed (plus the log groups that outlived the stack).
    for kind, name in inv.creds:
        delete(f"credential {name}", "ResourceNotFoundException",
               "bedrock-agentcore-control", f"delete-{kind}-credential-provider", "--name", name)
    for name in inv.ids:
        delete(f"workload identity {name}", "ResourceNotFoundException",
               "bedrock-agentcore-control", "delete-workload-identity", "--name", name)
    for name in sorted(set(inv.groups) | set(inv.stack_groups)):
        delete(f"log group {name}", "ResourceNotFoundException", "logs", "delete-log-group", "--log-group-name", name)
    for email in inv.ses:   # before the settings that name them, so a re-run can still find them
        delete(f"SES identity {email}", "NotFoundException", "sesv2", "delete-email-identity", "--email-identity", email)
    if any(f.startswith("SES identity") for f in failed):
        print("Settings kept, so the next run can still find the SES identity they name.")
    else:
        for name in inv.ssm:
            delete(f"setting {name}", "ParameterNotFound", "ssm", "delete-parameter", "--name", name)

    print("\n== Check")
    after = Inventory(project, region, other_targets)
    after.show()
    if any(k == "oauth2" for k, _ in inv.creds):
        print("Outside AWS: also remove the app's access in that account (for Google: "
              "myaccount.google.com/permissions), and see the module's LAB.md.")
    if failed:
        after.problems.append("deletes that failed: " + ", ".join(failed))
    return verdict(after, False)


if __name__ == "__main__":
    sys.exit(main())
