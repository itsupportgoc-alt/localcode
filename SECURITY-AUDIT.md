# Security work with LocalCode

LocalCode is a general coding agent, and it runs your shell inside the project.
That makes it useful for legitimate security work — auditing systems you own,
checking a host you have written permission to test, reviewing a codebase for
injection and memory-safety bugs — and it means the guardrails are the same ones
that protect every other task.

## What this is

A **local** agent that can:

- read the code you point it at and reason about CWE classes, auth flows, parsers,
  crypto misuse, and configuration mistakes
- run the security tooling already installed on your machine (`nmap`, `nikto`,
  `openssl`, `testssl.sh`, `nuclei`, `gobuster`, `sqlmap`, `semgrep`, `bandit`,
  `trivy`, `grype`, `checksec`, `radare2`, `gdb`, `strings`, …) — whatever is on
  `PATH`
- write findings to a report file in your project, and turn a finding into a
  reproduction case or a regression test
- keep every byte of that local: the model is on disk, the prompts never leave
  the machine

## What this is not

It is not an "AI that can hack anything", and this repository will not ship one.
Specifically it does not:

- run a scan, exploit or credential attack against a target you have not named
  as in-scope for this session
- come with exploit code, payloads, or a database of vulnerable hosts
- aim itself: you choose both the target and the tool; the model does not go
  looking for something to break
- attempt to defeat authentication, evade detection, or persist on a host

That is a deliberate limit, not a missing feature. Unauthorized access is a
crime in most jurisdictions, and a tool that automates it without a human choosing
a scope would be one mistake away from harming someone.

## Before you start: write the scope

Put this in the project folder you launch LocalCode in — `SCOPE.md` — and read it
into the session on the first turn:

```markdown
# Engagement scope

Authorized by: <your name / client name>
Authorization reference: <contract, ticket, or internal approval>
Window: 2026-11-27 09:00 → 2026-11-28 18:00 (UTC)
Targets (only these):
  - 10.0.0.0/24 (staging VLAN)
  - staging.example.internal
Excluded: production, customer data, third-party services
Allowed techniques: port scanning, service/version detection, config review,
  authenticated checks with the provided staging credentials
Forbidden: DoS, brute force, data exfiltration, social engineering
Report to: security@example.com
```

Anything outside that list is out of scope, and the agent should refuse and ask.

## Run the audit: `localcode audit`

The scope file is enforced by code, not by asking the model nicely:

```bash
localcode audit --scope SCOPE.md                 # plan, confirm, run, report
localcode audit --scope SCOPE.md --dry-run        # show every command, run nothing
localcode audit --scope SCOPE.md --category tls   # one category
localcode audit --scope SCOPE.md --out reports/q4 --json
```

What happens, in order:

1. the scope is parsed; a file without `Authorized by:` and at least one target is
   refused (`exit 2`) and nothing runs
2. work outside the declared window is refused
3. the scope summary is printed and you must type `AUTHORIZED` to continue
   (`--yes` skips only that prompt, never the scope checks)
4. every target is validated before any tool starts, and again immediately before
   each command spawns
5. commands run as argv lists with no shell, each with a timeout, each written to
   `audit/raw/audit.log`
6. `audit/SECURITY_REPORT.md` gets the summary, the findings table, defensive
   recommendations and a per-command section pointing at the raw output

Categories: `dns`, `surface` (nmap `-sV`), `tls` (openssl handshake), `web`
(response headers), `vuln` (nmap `vuln` scripts + nuclei), `validation`
(read-only TLS re-checks), `forensics` (this machine's auth log / journald).
Missing tools are reported, never installed.

Exit codes: `0` ran and wrote a report, `2` refused or could not start (missing or
invalid scope, outside the window, declined confirmation, out-of-scope target).

### What the command will not do

- no target that is not in the scope file, including inside an allowed CIDR that
  appears under `Excluded:`
- no technique listed under `Forbidden:` (for example `brute force`)
- no exploit execution, no password attack, no payload delivery, nothing written to
  a target, nothing left running there
- no shell interpretation: a hostname cannot turn into a command

Reading the report is not the end of the job — a clean pass means these checks
found nothing, not that the system is secure.

## Working interactively: suggested first prompts

Audit a codebase (no network, no risk):

> Read `SCOPE.md`. Then review `src/` for injection, path traversal, unsafe
> deserialization and authentication mistakes. Rank findings by severity, cite
> file:line, and write `SECURITY_REPORT.md`. Do not run any external tool yet.

Inventory a host you own:

> Read `SCOPE.md`. Use `nmap -sV` against the staging target only, save raw output
> under `audit/raw/`, then summarise open services and versions and list the
> follow-up checks worth running. Ask before running any further tool.

Check TLS:

> Read `SCOPE.md`. Run `testssl.sh` against staging.example.internal, save output
> to `audit/tls.txt`, and summarise protocol/cipher problems and certificate
> expiry.

Triage a dependency set:

> Read `SCOPE.md`. Run `trivy fs --scanners vuln,secret,misconfig .` and
> `semgrep --config=auto`, then write the findings that matter into the report.

## Guardrails already in place

Audit mode enforces its own gate (see *Run the audit* above). These come from the
launcher's permission rules and apply whether or not you are doing security work:

- the agent asks before **writing or reading above the folder you launched it in**
  (`edit ../*` and `read ../*` → ask)
- the agent asks before **touching any directory outside the project**
  (`external_directory *` → ask; only the runtime's own data/temp folders are
  pre-allowed)
- the agent asks before running a command **outside the shell sandbox**
  (`shell.unsandboxed` → ask)
- a repeated identical tool call **asks first** (`doom_loop` → ask)
- subagents are disabled, so nothing spawns unattended background work
- `--trust-project` is required before a project's own config, plugins or MCP
  startup commands are loaded — opening an untrusted repository does not execute
  its hooks

Approve per action, not "always allow", while you learn what the agent does.

## Reporting a vulnerability in LocalCode itself

See [SECURITY.md](SECURITY.md).
