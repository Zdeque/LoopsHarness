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

## Why LOOPS exists

LOOPS is a harness for building software with AI agents — a small state machine, embedded in your repository, that decides nothing and enforces everything.

It exists because speed was never the bottleneck. Agents already write code faster than anyone can read it. What they do not do is own decisions: they pick a scope without asking, write a thousand lines before you have seen one, and report checks as green that may never have run. The failure mode of agent-driven development is not slow output — it is unowned decisions at high speed.

The usual fix is a rules file: *ask before big decisions, prototype first, review the diff*. Rules written in prose are decoration. The agent follows them until it doesn't, and afterward you cannot tell whether a check ran, passed, or was quietly skipped.

LOOPS is built on two bets. First: **your judgment is the scarce resource.** The machine's job is to protect it — every decision that matters is forced to the surface, presented as a small number of real options with one recommendation, and recorded under your name. Everything else is designed to be fast. Second: **meaning before mechanism.** Enforcement without purpose is bureaucracy. Before anything is built, the project states its core — what it is, what it solves, what survives every cut — and every agent reads it before anything else.

## The core of the project

The architecture is concentric rings, like the atom on the tin.

At the center: **you, and what you mean.** Written once per project in `.loops/core.md` — what the project is about, what it solves, what survives the stripping test: *cut features, polish, platforms, one at a time — is it still itself?* Whatever survives every cut is the core. Inspirations are recorded with their *why*, because a reference without its why is decoration. Every worker reads the core before anything else — the single exception to isolation — so agents stop guessing and assumptions shrink.

The next ring: **the seed.** Each loop states how it serves the core. A loop that cannot answer is not ready to run.

The outer rings: **the lifecycle** — scan, prototype, spec, bolts, publish, measure — where workers do the work, one at a time, each with only the inputs its role allows.

Three roles, strictly separated: workers work, the orchestrator drives, the human decides. Neither of the first two ever does the other's job.

## The loop, technically

Two concentric loops. The **outer loop** is a product lifecycle; the **inner loop** slices production work into bolts small enough to implement, gate, and blind-review in one worker pass:

```
SEED ──▶ SCAN ──▶ PROTOTYPE ──▶ SPEC ──▶ BUILD ──▶ PUBLISH ──▶ MEASURE ──▶ next loop
 you    worker    worker+you    worker    bolts      worker     worker
                   fail fast     you       you gate   you        facts
                   before spec   freeze    & review   deploy     only
```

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

A bolt, end to end:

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

## What a checkpoint feels like

```
agent:  The scan is ready. Three slices, one recommended:

          1. Option B — "CLI-first proof" (recommended)
             smallest cut that tests the core: zero-install enforcement
          2. Option A — "Full web app"
          3. Option C — "Plugin API first"
          4. Something else

you:    why B?
agent:  Your core says the value is in the rules biting, not the UI.
        B puts a working gate in your hands in one bolt. A spends the
        loop on the shell around it.

you:    1
agent:  [runs] choose --option "B" --approved-by "Ana Silva"
```

You are never presented with a finished plan to rubber-stamp. You are presented with a small number of real options, one recommendation, and the reasoning — and the machine records what you picked, under your name.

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

## Quick start

```bash
pipx install loops-harness        # or: pip install loops-harness

loops install /path/to/your-project
cd /path/to/your-project
git init && git add -A && git commit -m "start"   # the scope check needs git
```

No pip? Clone this repo anywhere and run `python install.py /path/to/your-project` instead — same result. Either way your project carries its own copy of the harness in `.loops/`, so collaborators need nothing but Python to drive it.

Then hand the first steps to your agent. On Devin CLI/Desktop, `/loops` is already installed and will:

1. **Interview you for the core** — once per project; see *The core of the project* above.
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

You don't write `.loops/config.json` by hand. During onboarding the agent inspects your stack and *proposes* the gate commands; you correct and confirm, it types. What ships is a blank, safe default — so here is what you are looking at when you review the proposal:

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
    {"name": "visual_proof", "enabled": false,
     "cmd": "{python} .loops/plugins/web_visual.py --urls / --viewports 1440x900,390x844"}
  ],
  "worker_constraints": [
    "Never modify .loops/artifacts/04_spec.md after human approval.",
    "Keep each Bolt focused on the files listed in 04_spec.md Section 4."
  ]
}
```

- **`gates`** — your project's real lint/test/build commands. `{python}` expands to the running interpreter, so commands stay portable across Linux, macOS and Windows. Per-gate `timeout_sec` overrides `gate_timeout_sec`; a timeout is a failure, never a pass. **Blank commands mean "not configured"** and `gate` exits 4 — the machine never treats a missing check as a passed one.
- **`scope_check`** diffs each bolt against `bolt_base` (the commit where the bolt started) and needs a git repo.
- **`approvers`** — optional allowlist of names accepted in `--approved-by`; recommended on multi-user projects.
- **`worker_constraints`** — lines injected verbatim into every worker prompt. Your project's standing orders to its workers.
- **`plugins`** — the optional `visual_proof` plugin needs Playwright (`pip install playwright && playwright install chromium`) and screenshots your pages across viewports and color schemes, failing on horizontal overflow, console errors, and HTTP errors.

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
| `run-worker [--timeout S]` | optional, off by default: run the configured headless worker, then advance |
| `gate` | hash check → scope check → gates → plugins → evidence |
| `core [--check] [--render-md]` | validate or render .loops/core.md from .loops/core.json |
| `seed` | validate the seed, enter SCAN |
| `choose --option X` | record the scope decision |
| `proto --action refine\|pivot\|lock` | iterate, archive-and-restart, or freeze the prototype |
| `approve-spec` | freeze the spec, start BUILD |
| `amend-spec --reason R` | amend the frozen spec mid-build, re-freeze, audit the why |
| `next-bolt` / `steer` / `finish-build` | bolt checkpoint decisions |
| `confirm-deploy [--tag T] [--url U]` | record the deploy |
| `reset-breaker` | clear the circuit breaker |
| `close-loop [--next] [--candidate C]` | archive the loop; optionally start the next |
| `rework --feedback …` | send work back to its worker |
| `doctor` | workspace health report |

## Exit codes

| Code | Meaning |
| :--- | :--- |
| 0 | success |
| 1 | validation failure |
| 2 | spec tamper — digest mismatch, gate never ran |
| 3 | worker-mode refusal |
| 4 | did-not-run — gates unconfigured or git missing; no retry consumed |
| 5 | approver rejected — nothing was written |

## Notes

- Standard library only — nothing to vendor, nothing to upgrade, nothing to break. The copy embedded in your project needs nothing but Python itself.
- Supports Python 3.10+ on Linux, macOS, and Windows.
- The hydrogen atom is the method: one core, one loop at a time.

## License

[MIT](LICENSE) © 2026 Melquisedeque
