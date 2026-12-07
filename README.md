# LOOPS — Human-Steered Iterative Engineering Harness

**LOOPS** is a deterministic Python orchestrator (zero external dependencies in the core) that builds software inside a **single agent platform** (Devin CLI/Desktop, Codex, or similar) while keeping **humans in control of every critical decision** and enforcing **fail-fast validation before production engineering**.

## Core principles

1. **Two concentric loops:**
   - **Outer loop (`Loop 01`, `Loop 02`...):** the full product lifecycle (`SEED → SCAN → PROTOTYPE → SPEC → BUILD → PUBLISH → MEASURE`).
   - **Inner loop (`Bolt 01`, `Bolt 02`...):** short, incremental production slices inside `BUILD`, each gated by automated checks, a blind review, and a human check-in.
2. **Fail-fast before spec:** no production code is written until a disposable prototype has been tested and locked by the human.
3. **Strict context isolation:** the orchestrator never writes code or reviews its own output. Every stage runs in a clean worker sub-session reading only the inputs its role allows.
4. **Rules have mechanisms:** every written rule is enforced by code — a gate, a lint, a hash, or a hard exit code — not by good intentions.

## Installation

```bash
python install.py /path/to/target-repo            # everything (AGENTS.md + .devin/)
python install.py /path/to/target-repo --platform devin   # same as above
python install.py /path/to/target-repo --platform codex   # no .devin/ files
```

The installer is idempotent and safe to re-run (e.g. after upgrading the harness):
it refreshes the tooling, preserves your `config.json`, artifacts and history,
updates the managed `<!-- LOOPS:BEGIN -->` block inside your `AGENTS.md` in place,
and merges — never overwrites — `.devin/hooks.v1.json`.

## Repository structure

```text
loops-harness/
├── README.md                   # this file
├── install.py                  # injects LOOPS into any target repository
├── core/
│   ├── loops.py                # state machine, gates, approvals, audit chain, CLI
│   ├── config.schema.json      # per-project gates and plugins schema
│   └── hooks/
│       └── devin_guard.py      # experimental Devin hook guard (stdlib only)
├── plugins/
│   └── web_visual.py           # optional Playwright plugin for web projects
├── templates/
│   ├── AGENTS.md               # the orchestrator protocol (managed block source)
│   ├── style_guide.md          # writing rules for workers and artifacts
│   ├── artifacts/              # Markdown templates (00_seed.md ... 09_next_loop.md)
│   └── devin/
│       ├── skills/loops/SKILL.md   # orchestrator skill for Devin CLI/Desktop
│       ├── agents/loops-*.md       # seven worker subagent profiles
│       └── hooks.v1.json           # hook wiring for devin_guard.py
└── tests/                      # unittest suites (flow, guards, unit, install, docs)
```

An installed target repo looks like:

```text
target-repo/
├── AGENTS.md                   # your rules + the managed LOOPS block
├── .devin/                     # (devin platform) skill, agent profiles, hooks
└── .loops/
    ├── loops.py                # the state machine CLI
    ├── config.json             # your gates, plugins, timeouts, approvers
    ├── state.json              # current stage/loop/bolt — CLI-owned, never edit
    ├── audit.log               # hash-chained, tamper-evident event log
    ├── hooks/devin_guard.py
    ├── templates/              # pristine artifact templates + style guide
    ├── prototypes/loop_XX/     # disposable sandbox per loop
    ├── artifacts/              # active artifacts for the current loop
    │   └── evidence/bolt_XX/attempt_NN/   # raw gate/plugin logs per attempt
    └── history/loop_XX/        # immutable archives of completed loops
```

## The state machine

| Stage | Executor | Generated output | How it advances |
| :--- | :--- | :--- | :--- |
| `SEED` | Human | `00_seed.md` | `seed` |
| `SCAN` | worker `scanner` | `01_sinais.md` | `advance` |
| `CHOOSE_SCOPE` | Human | recorded scope choice | `choose --option X` |
| `PROTOTYPE` | worker `prototyper` | `prototypes/loop_XX/` + `02_prototype_log.md` | `advance` |
| `PROTO_CHECK` | Human | refine/pivot/lock decision | `proto --action …` |
| `SPEC` | worker `specifier` | `03_intent.md` + `04_spec.md` | `advance` |
| `SPEC_APPROVAL` | Human | frozen spec (SHA-256) | `approve-spec` |
| `BUILD` | worker `builder` | production code + `bolts/bolt_XX.md` | `advance` |
| `GATE` | local machine | `05_evidence.md` + raw logs | `gate` |
| `REVIEW` | worker `reviewer` | `06_review.md` | `advance` |
| `BOLT_CHECK` | Human | next/steer/finish decision | `next-bolt` · `steer` · `finish-build` |
| `PUBLISH` | worker `publisher` | `07_release.md` | `advance` |
| `DEPLOY_CONFIRM` | Human | confirmed deploy | `confirm-deploy` |
| `MEASURE` | worker `analyst` | `08_medicoes.md` + `09_next_loop.md` | `advance` |
| `CLOSE_LOOP` | Human | archived loop | `close-loop [--next]` |

At any `WAIT_HUMAN` stage you may instead run `rework --feedback "…"` (valid in
`CHOOSE_SCOPE`, `SPEC_APPROVAL`, `DEPLOY_CONFIRM`, `CLOSE_LOOP`) to send the work
back to its worker with your feedback. The feedback reaches the worker verbatim
and is cleared once consumed.

## Driving it

The orchestrator loop is one command:

```bash
python .loops/loops.py next --json
```

The JSON tells the orchestrator (human or agent) exactly what to do:
`DISPATCH_WORKER` (with the worker profile and verbatim prompt), `RUN_LOCAL`
(the exact command), `WAIT_HUMAN` (a structured question with 1–4 options, exactly
one recommended, each with the exact CLI command to run), `CIRCUIT_BREAKER`, or
`DONE`. Plain `next` prints the human-readable form.

## Human approvals

Every human decision command requires a real person's name, recorded in the
artifact sign-off block and the audit log:

```bash
python .loops/loops.py approve-spec --approved-by "Ana Silva"
```

or once per shell: `export LOOPS_APPROVER="Ana Silva"`. Empty names and
AI-looking names (devin, claude, gpt, bot, assistant, …) are rejected with exit 5.
Optionally pin an allowlist in `config.json`: `"approvers": ["Ana Silva"]`.

This checks the *form* of approval, not its truth — it exists so no machine ever
records a human decision the human did not visibly make.

## Exit codes

| Code | Meaning |
| :--- | :--- |
| 0 | success |
| 1 | validation failure (wrong stage, invalid artifact, lint, gate/review failure) |
| 2 | spec tamper — `04_spec.md` digest mismatch, gate never ran |
| 3 | worker-mode refusal — `LOOPS_MODE=worker` may only run `status`/`doctor` |
| 4 | did-not-run — gates unconfigured or git missing; no retry consumed |
| 5 | approver rejected — nothing was written |

## Rules and their mechanisms

| Rule | Mechanism |
| :--- | :--- |
| Human approval recorded | `--approved-by` validation, AI names rejected (exit 5) |
| Spec frozen after approval | normalized SHA-256 digest checked before every gate (exit 2) |
| Workers can't drive the machine | `LOOPS_MODE=worker` guard (exit 3) + Devin tool/hook restrictions |
| Gates actually configured | blank commands exit 4 without consuming retries |
| Gates don't hang | per-gate `timeout_sec` (default 1800s), TIMEOUT is a failure |
| Evidence is real | full raw logs per attempt in `evidence/bolt_XX/attempt_NN/`, linked from `05_evidence.md` |
| Bolt file scope | git diff vs `bolt_base` at gate time; out-of-scope files fail |
| Fresh work per attempt | artifact baseline hashes on stage entry; unchanged output blocks `advance` |
| Objective acceptance criteria | spec lint blocks subjective words and invalid methods/bolt targets |
| Honest metrics | undated or unsourced numbers block MEASURE; `NOT MEASURED` is always valid |
| Seeds have substance | required fields checked before SCAN |
| Scans end in a recommendation | scan lint requires 2+ real options and a valid recommended option |
| Prose quality | style guide appended to worker prompts; trope warnings (never blocking) |
| History is immutable | hash-chained `audit.log`; `doctor` verifies the chain |
| No silent skipping | `doctor` distinguishes PASS/FAIL/WARN/NOT_RUN for every check |

Run `python .loops/loops.py doctor` any time for a health report.

## Command reference

| Command | Stage | What it does |
| :--- | :--- | :--- |
| `init` | any | create missing workspace files; never overwrites (run by the installer) |
| `status` | any | print loop/bolt/stage/retries summary — the only command workers may run |
| `next [--json]` | any | print the next directive; `--json` is the machine-readable form |
| `advance` | worker stages | validate outputs and move forward; refuses stale or template artifacts |
| `gate` | `GATE` | hash check → scope check → gates → plugins → evidence report |
| `seed` | `SEED` | validate the seed's required fields, record approver, enter SCAN |
| `choose --option X` | `CHOOSE_SCOPE` | record the scope decision, enter PROTOTYPE |
| `proto --action refine\|pivot\|lock` | `PROTO_CHECK` | iterate, archive-and-restart, or freeze the prototype |
| `approve-spec` | `SPEC_APPROVAL` | freeze the spec digest, set bolt_base, enter BUILD |
| `next-bolt` | `BOLT_CHECK` | accept the bolt, advance to the next one |
| `steer --feedback …` | `BOLT_CHECK` / breaker | send the same bolt back with feedback |
| `finish-build` | `BOLT_CHECK` | close production engineering, enter PUBLISH |
| `confirm-deploy [--tag T] [--url U]` | `DEPLOY_CONFIRM` | record the deploy, enter MEASURE |
| `reset-breaker` | breaker tripped | clear retries and return to BUILD |
| `close-loop [--next] [--candidate C]` | `CLOSE_LOOP` | archive into `history/loop_XX/`; optionally start the next loop |
| `rework --feedback …` | human checkpoints | send work back to its worker stage with feedback |
| `doctor` | any | health report: python, state, config, gates, git, templates, audit chain |

All human decision commands take `--approved-by "Name"` (or `LOOPS_APPROVER`).

## config.json

```json
{
  "project_name": "my-project",
  "max_retries": 2,
  "gate_timeout_sec": 1800,
  "scope_check": true,
  "approvers": [],
  "gates": [
    {"name": "Lint",  "cmd": ""},
    {"name": "Tests", "cmd": "{python} -m unittest discover -s tests"},
    {"name": "Build", "cmd": ""}
  ],
  "plugins": [
    {"name": "web_visual", "enabled": false,
     "cmd": "{python} .loops/plugins/web_visual.py --url http://localhost:3000"}
  ],
  "worker_constraints": ["Never modify .loops/artifacts/04_spec.md after human approval."]
}
```

- `{python}` in commands expands to the running interpreter (portable across OSs).
- Blank gate commands mean *not configured*: `gate` exits 4. Fill them in.
- Per-gate/plugin `timeout_sec` overrides `gate_timeout_sec`.
- `scope_check` requires a git repo; disable only if your project is not in git.

## Devin CLI/Desktop integration

With `--platform devin` (the default) the installer adds:

- **`.devin/skills/loops/SKILL.md`** — the orchestrator skill (`/loops`): drives
  `next --json`, asks the structured questions with `ask_user_question`, dispatches
  workers in the foreground one at a time.
- **`.devin/agents/loops-*.md`** — seven worker profiles with per-role tool
  restrictions (e.g. the reviewer cannot edit, the publisher cannot deploy).
- **`.devin/hooks.v1.json`** + **`.loops/hooks/devin_guard.py`** — experimental
  defense-in-depth: blocks human-decision commands unless the user was asked this
  turn, and blocks direct writes to `state.json`, `audit.log`, `history/`, and the
  frozen spec. The CLI's own validation remains the primary enforcement.
- `.gitignore` gains `.loops/.approvals/`.

## Development

```bash
python -m unittest discover -s tests -v   # the full suite
```

Standard library only in `core/`, `install.py` and `core/hooks/`. The optional
web plugin needs Playwright (`pip install playwright && playwright install chromium`).
