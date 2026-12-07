<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/icon-dark.svg">
    <img src="assets/icon-light.svg" alt="A hydrogen atom — one core, one loop" width="110">
  </picture>

  <h1>LOOPS</h1>

  <p><strong>A human-steered engineering harness for AI agents.</strong></p>

  <p>
    <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-6D28D9"></a>
    <img alt="Python 3.10+ · standard library only" src="https://img.shields.io/badge/python%203.10%2B-stdlib%20only-6D28D9">
  </p>
</div>

One nucleus, one electron, one loop — the hydrogen atom on the tin is the method: find the innermost core of what you're building, then orbit it one loop at a time.

**LOOPS is a deterministic, zero-dependency Python state machine** that forces agent-driven development through the checkpoints where a person actually decides: scope, prototype, spec, ship, and what happens next.

```
pip install nothing — it's just Python. Standard library only.
```

## The problem it solves

Ask an agent to build something and it will happily write a thousand lines before you have seen a single one — wrong scope, wrong assumptions, no way back short of "start over." The usual fixes are rituals written in a rules file: *ask before big decisions*, *prototype first*, *review the diff*. Rules written in prose are decoration. The agent follows them until it doesn't, and you can't tell afterward whether a check ran, passed, or was quietly skipped.

LOOPS turns those rituals into a state machine with teeth:

- **The agent cannot skip ahead.** Every stage transition is validated by code — required artifacts, linted content, fresh work since the last attempt.
- **The spec is frozen when you approve it.** A normalized SHA-256 digest is checked before every gate run. One edited character and the gate refuses to run (exit 2).
- **Builders are fenced in.** Each work slice declares its files up front; the gate diffs against the slice's start commit and fails anything out of scope.
- **Every human decision is recorded with your name** — and the CLI rejects names that look like an AI signing for you.
- **Failures are loud and specific.** Unconfigured gates, missing git, hanging test commands: distinct exit codes, full raw logs per attempt, and an audit log that is hash-chained so tampering shows.

## How it works

Two concentric loops. The **outer loop** is a product lifecycle; the **inner loop** slices production work into bolts small enough to implement, gate, and blind-review in one worker pass:

```
SEED ──▶ SCAN ──▶ PROTOTYPE ──▶ SPEC ──▶ BUILD ──▶ PUBLISH ──▶ MEASURE ──▶ next loop
 you    worker    worker+you    worker    bolts      worker     worker
                   fail fast     you       you gate   you        facts
                   before spec   freeze    & review   deploy     only
```

Three roles, strictly separated:

| Role | Who | Can do |
| :--- | :--- | :--- |
| **Orchestrator** | the main agent session | drive the machine, ask you questions, dispatch workers — never write code |
| **Worker** | isolated sub-sessions, one at a time | exactly one job (scan, prototype, specify, build, review, publish, measure) with exactly the inputs its role allows |
| **Human** | you | every decision, recorded with your name |

The orchestrator loop is one command:

```bash
python .loops/loops.py next --json
```

The JSON says what happens next: `DISPATCH_WORKER` (with the worker's verbatim prompt), `RUN_LOCAL` (the exact gate command), or `WAIT_HUMAN` — a structured question with one recommended option and the exact CLI command each choice maps to. On Devin CLI/Desktop these become real `ask_user_question` prompts; on any other platform they are plain text a human or agent can follow.

## Quick start

```bash
# clone the harness anywhere, then install it into your project
python install.py /path/to/your-project

cd /path/to/your-project
git init && git add -A && git commit -m "start"   # the scope check needs git
```

Then hand the first steps to your agent. On Devin CLI/Desktop, `/loops` is already installed and will:

1. **Interview you for the core, once** — what is this project about, what does it solve, and what lies at its innermost ring: the part that survives every cut. It challenges your answers ("if this were removed, is the project still itself?"), extracts the *why* of every inspiration, and drafts `.loops/core.md` + `.loops/core.json` — the open reference every worker reads before anything, so agents stop guessing and assumptions shrink.
2. **Interview you for the loop's seed** — shorter: what *this* loop cuts toward the core, who it's for, how you'll know it worked. It drafts `00_seed.md` for you to correct and approve.
3. **Propose your gate commands** — it inspects your stack (`package.json`, `pyproject.toml`, `Makefile`) and suggests concrete lint/test/build entries for `config.json`, which you confirm before they're written.

You review and approve all three; the agent only types. On any other platform the same flow is in the `AGENTS.md` protocol — or drive it manually with `python .loops/loops.py next`, writing the core and seed yourself.

Re-running the installer is safe: it refreshes the tooling, keeps your config, artifacts and history, and updates its managed block inside your `AGENTS.md` in place.

You will be asked for a name the first time a decision is recorded — approvals look like:

```bash
python .loops/loops.py approve-spec --approved-by "Ana Silva"
# or once per shell:
export LOOPS_APPROVER="Ana Silva"
```

## Configuring your project

`.loops/config.json` is the one file you edit by hand:

```json
{
  "project_name": "my-project",
  "max_retries": 2,
  "gate_timeout_sec": 1800,
  "scope_check": true,
  "approvers": ["Ana Silva"],
  "gates": [
    {"name": "Lint",  "cmd": "ruff check ."},
    {"name": "Tests", "cmd": "{python} -m unittest discover -s tests"},
    {"name": "Build", "cmd": "make build", "timeout_sec": 600}
  ],
  "plugins": [
    {"name": "web_visual", "enabled": false,
     "cmd": "{python} .loops/plugins/web_visual.py --base-url http://localhost:3000"}
  ]
}
```

- `{python}` expands to the running interpreter — gate commands stay portable across Linux, macOS and Windows.
- **Blank commands mean "not configured"** and `gate` exits 4 — the machine never treats a missing check as a passed one.
- `scope_check` diffs each bolt against `bolt_base` (the commit where the bolt started) and needs a git repo; the approvers allowlist is optional but recommended on multi-user projects.
- The optional `web_visual` plugin needs Playwright (`pip install playwright && playwright install chromium`) and screenshots your pages across viewports and color schemes, failing on horizontal overflow, console errors, and HTTP errors.

## A bolt, end to end

```
BUILD      worker implements bolt 01 inside its declared file scope
   │
GATE       spec digest verified → scope diff clean → your lint/test/build run
   │       (timeouts enforced, full logs saved per attempt)
   │
REVIEW     a fresh worker audits only the git diff against the spec,
   │       blind — no build logs, no commit messages, nothing to anchor on
   │
BOLT_CHECK you decide: next-bolt, steer with feedback, or finish-build
```

Don't like what a worker produced? At any checkpoint:

```bash
python .loops/loops.py rework --feedback "the scan misses the CLI-only constraint" --approved-by "Ana"
```

The work goes back to its worker with your feedback verbatim — no manual edits, no context smuggling.

## Rules have mechanisms

This is the point of the project. A non-exhaustive list:

| Rule | Mechanism |
| :--- | :--- |
| Spec frozen after approval | SHA-256 digest checked before every gate (exit 2) |
| Human approval recorded | `--approved-by` validated, AI-looking names rejected (exit 5) |
| Workers can't drive the machine | `LOOPS_MODE=worker` guard (exit 3) |
| Gates actually configured | blank commands exit 4 — never silently "pass" |
| Gates don't hang | per-gate timeouts; `TIMEOUT` is a failure |
| Evidence is real | full raw logs in `evidence/bolt_XX/attempt_NN/`, linked from the report |
| Bolt file scope | git diff vs the bolt's start commit |
| Fresh work per attempt | baseline hashes; unchanged output blocks `advance` |
| Objective acceptance criteria | lint blocks subjective words ("fast", "clean", "robust"…) in spec ACs |
| Honest metrics | undated/unsourced numbers block; `NOT MEASURED` is always valid |
| No AI slop in artifacts | a style guide plus trope warnings on `advance` |
| History is immutable | hash-chained `audit.log`; `doctor` verifies the chain |

Run `python .loops/loops.py doctor` for a health report on any workspace.

## Exit codes

| Code | Meaning |
| :--- | :--- |
| 0 | success |
| 1 | validation failure |
| 2 | spec tamper — digest mismatch, gate never ran |
| 3 | worker-mode refusal |
| 4 | did-not-run — gates unconfigured or git missing; no retry consumed |
| 5 | approver rejected — nothing was written |

## Devin CLI/Desktop integration

Installed with `--platform devin` (the default), you also get:

- **`/loops`** — an orchestrator skill that drives the loop and turns `WAIT_HUMAN` into real question prompts.
- **Seven worker profiles** (`loops-scanner` … `loops-analyst`) with per-role tool restrictions — the reviewer can't edit, the publisher can't deploy.
- **An experimental hook guard** (`.loops/hooks/devin_guard.py`) that blocks human-decision commands unless you were actually asked this turn, and protects `state.json`, `audit.log`, `history/`, and the frozen spec from direct writes. Defense in depth: the CLI's own validation is the real enforcement.

## Command reference

| Command | What it does |
| :--- | :--- |
| `init` | create missing workspace files; never overwrites |
| `status` | loop/bolt/stage summary — the only command workers may run |
| `next [--json]` | print the next directive |
| `advance` | validate outputs and move forward |
| `gate` | hash check → scope check → gates → plugins → evidence |
| `seed` | validate the seed, enter SCAN |
| `choose --option X` | record the scope decision |
| `proto --action refine\|pivot\|lock` | iterate, archive-and-restart, or freeze the prototype |
| `approve-spec` | freeze the spec, start BUILD |
| `next-bolt` / `steer` / `finish-build` | bolt checkpoint decisions |
| `confirm-deploy [--tag T] [--url U]` | record the deploy |
| `reset-breaker` | clear the circuit breaker |
| `close-loop [--next] [--candidate C]` | archive the loop; optionally start the next |
| `rework --feedback …` | send work back to its worker |
| `doctor` | workspace health report |

## Notes

- Standard library only in `core/`, `install.py` and `core/hooks/` — nothing to vendor, nothing to upgrade, nothing to break.
- Supports Python 3.10+ on Linux, macOS, and Windows.
- The hydrogen atom is the method: one core, one loop at a time.

## License

[MIT](LICENSE) © 2026 Melquisedeque
