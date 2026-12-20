# Keeping packages safe

Every module installs hundreds of packages written by other people. The P4 agent alone uses 556 Python
packages, and we chose only six of them: the rest come along because those six need them. Any of them
can turn out to have a security problem, and now and then a real package is hijacked and republished
with malware in it. This page is how the lab keeps that risk small. Do it in every module.

## The ideas, in plain words

| Idea | What it means |
|------|---------------|
| **Dependency** | A package our code needs. **Direct**: we asked for it (in `pyproject.toml` or `package.json`). **Indirect**: a package that one of ours needs. |
| **Lock file** | `uv.lock` (Python) and `package-lock.json` (CDK) list the *exact* version of every package, indirect ones included, with a fingerprint of each file. |
| **Fingerprint (hash)** | A checksum of the package file. If anyone changes the file, even by one byte, the fingerprint no longer matches and the install stops. |
| **CVE** | The public ID of a known security problem, like `CVE-2026-114603`. Scanners look up our exact versions in databases of CVEs. |
| **Supply chain attack** | An attack that comes in through a package we trust, for example a new release published by someone who stole the maintainer's password. |

```mermaid
flowchart LR
    A["pyproject.toml<br/>what we ask for"] --> B["uv.lock<br/>exact versions + fingerprints"]
    B --> C["./check-packages.sh<br/>known problems?"]
    C -->|all clear| D["agentcore deploy<br/>installs exactly the lock file"]
    C -->|finding| E["update one package<br/>test, scan again"]
    E --> B
    F["GitHub Dependabot<br/>emails new problems"] -.-> E
```

## The five habits

1. **Lock exact versions.** Never deploy without a lock file, and commit it with the code. The deploy then
   installs exactly what you tested, and the fingerprints catch a package that was tampered with.
2. **Scan before each deploy.** From the lab folder:
   ```bash
   ./check-packages.sh p04analyst
   ```
   Leave off the module name to check them all. ✓ means no known problems; ✗ lists them. It only sends
   package names and versions to public databases, and changes nothing.
3. **Update on purpose, not automatically.** New releases fix problems, but they're also how supply chain
   attacks arrive. So update one package at a time, prefer a version that has been out for a few days,
   test, scan again, deploy, and commit that one change on its own.
4. **Get told about new problems.** A scan only knows about problems found so far. The shared GitHub repo has
   **Dependabot alerts** turned on (Settings → Code security), which emails the owner when a new problem
   affects its lock files.
5. **Add few packages, and check each one first.** Who maintains it, how widely it's used, when it was last
   released. A package that saves ten lines of code isn't worth it. P4's only addition, Playwright, is
   Microsoft's official browser library.

AWS patches what it runs for us: the Runtime's base image, the Code Interpreter, the Browser and the
Lambda runtime. Our job is what we install on top.

## What to do with a finding

First ask **"can an attacker reach it?"**. That decides how fast to act; fix it either way.

| Where the package runs | Who could trigger it | How urgent |
|---|---|---|
| The agent (`app/agent`) | Anyone who can send it a request: with our sign-in, only signed-in users | Fix before the next deploy |
| The chat page server (`ui`) | Only your laptop (it listens on `127.0.0.1`) | Fix soon |
| The CDK (`agentcore/cdk`) | Nobody else: it runs on your laptop during deploys, on files we wrote | Fix at the next convenient time |

Then fix it at the right level:
- **Find who brings it in.** Python: `uv tree --invert --package <name>` (run in that folder). CDK: `npm ls <name>`.
- **Python:** usually update the *direct* package that brings it in, in `pyproject.toml`, then `uv lock`
  (or `uv lock --upgrade-package <name>` if the direct package already allows the fixed version).
- **CDK:** update the version in `package.json`, usually `aws-cdk-lib`, then `npm install`. Avoid
  `npm audit fix --force`: it may jump to a version with breaking changes without asking.
- **CDK only, update both halves together.** The CDK comes in two packages that must match: the library
  (`aws-cdk-lib`, which builds the template) and the command-line tool (`aws-cdk`, which reads it and deploys).
  A newer library can need a newer tool: the error says `Cloud assembly schema version mismatch` and names
  the tool version you need.
- **CDK only, check signatures:** `npm audit signatures` confirms each package was signed by the npm
  registry, and which ones have *provenance* (proof they were built from their public source code).
- **CDK only, see what the update changes in AWS:** build the template before and after
  (`npx cdk synth`) and compare. A new CDK version can change the resources it creates.
- Test, run `./check-packages.sh` again, deploy, commit. When you test a build, **look at its output and its
  exit code**: a build can write its files and still fail at the end.

## The first scan (13 December 2026)

The first run of `check-packages.sh` found the same two things in every module (P1 to P4):

| Where | Problem | Can someone reach it? | Fix |
|---|---|---|---|
| Agent | 3 CVEs in **OpenTelemetry** (the tracing library from P1): a crafted request header makes it spend a lot of CPU, which slows the agent (a "denial of service"). Nothing can be read or changed. | Only signed-in users: AWS checks the token before a request reaches our code. Low. | `aws-opentelemetry-distro` 0.21 → 0.24, which brings the fixed OpenTelemetry 1.45.2 |
| CDK | 3 problems in **minimatch** and **brace-expansion**, helpers inside `aws-cdk-lib` that match file patterns: a crafted pattern spends a lot of CPU | No: only our own patterns, on our laptop. Very low. | `aws-cdk-lib` 2.279 |

**How P4 was fixed**, as a worked example of the habits above:
- **Agent:** `aws-opentelemetry-distro ~= 0.24.0` in `app/agent/pyproject.toml`, then `uv lock`. 0.24 had been
  out for three weeks. The agent went from 556 to 568 packages, and the scan came back clear.
- **CDK, choosing a version:** 2.278 (three weeks old) fixed the high and moderate problems but left one
  *low* one; 2.279 fixed everything but was only two days old. We took 2.279 after checking it: published
  by AWS's `aws-cdk-team`, all 37 packages signed, 15 with provenance, 0 known problems.
- **CDK, comparing templates:** the only change in our AWS resources was a *stricter* trust rule on the
  Gateway's role (it no longer lets any AgentCore gateway use it). We checked our gateway's ID still
  matches the new rule before deploying.

- **CDK, the mistake we made:** we updated `aws-cdk-lib` but not the `aws-cdk` tool, and tested the build with
  its messages hidden. The template files were written, so it looked fine, but the deploy stopped with
  the schema mismatch above. Fix: `aws-cdk ~2.1149.0` (three weeks old, signed). The new library also
  prints a warning about the currency Lambda's code (`objectVersion is not defined`); it doesn't apply to us,
  because the code's file is named after its fingerprint, so changed code always gets a new name.

P1 to P3 got the same changes on 20 December 2026: `aws-cdk-lib ~2.279.0`, `aws-cdk ~2.1149.0` and
`aws-opentelemetry-distro ~= 0.24.0`. The scan also found a newer problem in `semver` inside the old CDK; the same
update fixed it. In P1 and P2 the only change in AWS resources is the CDK's version stamp; in P3 it's the same
stricter Gateway trust rule as in P4. All three scan clear.

**What Dependabot found that our scan missed.** The first push with Dependabot on reported 110 alerts, 86 of them
for **Pillow** (an image library) in P1's and P2's Streamlit page. Our scan had said ✓.
- **Why:** a `uv.lock` can hold *two* versions of a package, one per range of Python versions. P1's page allows
  Python 3.10, so its lock file has Pillow 12.3.0 for 3.10 and 13.0.0 for 3.11 and later. Our scan only checked
  the version for the Python on the laptop (13.0.0, which is fixed). Dependabot checks every version in the file.
- **Real risk:** none today, because the page runs on Python 3.13 with Pillow 13.0.0. But someone on Python 3.10
  would get the vulnerable one.
- **Fixes:**
  - `check-packages.sh` now checks **every version in each lock file**, and shows the scanner's own error if it fails.
  - For P1 and P2's pages, raising `requires-python` to `>=3.11` drops the old version from the lock file.
    Done for P1 and P2 on 20 December 2026: their lock files now hold only Pillow 13.0.0.
- **Lesson:** two independent checks are better than one. The second one found a blind spot in the first.
The lesson: **none of the lab's own code changed, yet four working modules picked up known problems in a
few weeks.** Packages age. That's why the scan is a habit, not a one-off.
