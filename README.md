# LOOPS — Human-Steered Iterative Engineering Harness

**LOOPS** is a deterministic Python orchestrator (zero external dependencies in the core) designed to build software inside a **single agent platform** (Codex, Devin, Antigravity, or Claude Code) while keeping **humans in control of critical decisions** and enforcing **fail-fast validation before production engineering**.

## Core Principles

1. **Two Concentric Loops:**
   - **Outer Loop (`Loop 01`, `Loop 02`...):** Full product lifecycle (`SENSE → PROTOTYPE → DECIDE → BUILD → PUBLISH → MEASURE & EVOLVE`).
   - **Inner Loop (`Bolt 01`, `Bolt 02`...):** Short, incremental production slices inside `BUILD`, each gated by automated checks and a human check-in.
2. **Fail-Fast Before Spec:** No production code is written until you test and lock a disposable mockup or MVP in the `PROTOTYPE` stage.
3. **Strict Context Isolation:** The orchestrator never writes code or reviews its own output. Every stage runs in a clean, isolated worker sub-session reading only the artifacts from the previous stage.
4. **Deterministic Python Gates:** `SHA-256` spec immutability, automatic circuit breaker after consecutive failures, and hard state transitions requiring mandatory artifacts.

---

## Repository Structure (`loops-harness`)

```text
loops-harness/
├── README.md                   # Architectural contract (this file)
├── install.py                  # Injects LOOPS into any target repository
├── core/
│   ├── loops.py                # State machine, hashes, circuit breaker, and CLI
│   └── config.schema.json      # Per-project gates and plugins schema
├── plugins/
│   └── web_visual.py           # Optional Playwright plugin for web projects
├── templates/
│   ├── AGENTS.md               # Sequential protocol for Codex / Antigravity
│   ├── devin_playbook.md      # Equivalent playbook for Devin
│   └── artifacts/              # Markdown templates (00_seed.md ... 09_next_loop.md)
└── tests/
    └── test_loops_flow.py      # Unittest validation suite for the harness
```

When installed into a target project via `python install.py /path/to/target-repo`, it creates:

```text
target-repo/
├── AGENTS.md
└── .loops/
    ├── loops.py
    ├── config.json
    ├── state.json
    ├── audit.log
    ├── plugins/
    ├── prototypes/loop_01/     # Disposable sandbox for mockups/MVPs (fail-fast)
    ├── artifacts/              # Active artifacts for the current Loop
    └── history/                # Archived completed Loops (loop_01/, loop_02/...)
```

---

## State Machine & Transitions

| Stage | Executor | Required Input | Generated Output | How It Advances |
| :--- | :--- | :--- | :--- | :--- |
| `SEED` | Human | — | `00_seed.md` | `loops.py seed` |
| `SCAN` | Worker (`scanner`) | `00_seed.md` + repo | `01_sinais.md` | `loops.py advance` → pauses for human |
| `CHOOSE_SCOPE` | Human | `01_sinais.md` | Recorded scope choice | `loops.py choose --option "X"` |
| `PROTOTYPE` | Worker (`prototyper`) | `01_sinais.md` + choice | `prototypes/loop_XX/` + `02_prototype_log.md` | `loops.py advance` → pauses for human |
| `PROTO_CHECK` | Human | Running mockup / MVP | `refine`, `pivot`, or `lock` | `loops.py proto --action lock` |
| `SPEC` | Worker (`specifier`) | `01_sinais.md` + locked mockup | `03_intent.md` + `04_spec.md` | `loops.py advance` → pauses for human |
| `SPEC_APPROVAL` | Human | `03_intent.md` + `04_spec.md` | `spec_hash` (SHA-256) | `loops.py approve-spec` |
| `BUILD` | Worker (`builder`) | `04_spec.md` + current Bolt | Production code + `bolts/bolt_XX.md` | `loops.py advance` |
| `GATE` | Python (`loops.py`) | Code + `config.json` | `05_evidence.md` | `loops.py gate` (automated) |
| `REVIEW` | Worker (`reviewer`) | `git diff` + `04_spec.md` | `06_review.md` | `loops.py advance` → pauses for human |
| `BOLT_CHECK` | Human | `05_evidence.md` + `06_review.md` | `next-bolt`, `steer`, or `finish-build` | `loops.py next-bolt` or `finish-build` |
| `PUBLISH` | Worker (`publisher`) | `bolts/*.md` + evidence | `07_release.md` | `loops.py advance` → pauses for human |
| `DEPLOY_CONFIRM` | Human | Live deploy executed | Release confirmation | `loops.py confirm-deploy` |
| `MEASURE` | Human + Worker | Real post-release usage | `08_medicoes.md` + `09_next_loop.md` | `loops.py advance` |
| `CLOSE_LOOP` | Human | `09_next_loop.md` | Archived to `history/loop_XX/` | `loops.py close-loop` |

---

## CLI Reference (`python .loops/loops.py`)

### Orchestrator Commands (Automated)
* `init` — Initializes `.loops/state.json`, `.loops/config.json`, and copies starter templates.
* `next` — Reads `state.json` and prints the next directive: `DISPATCH_WORKER`, `RUN_LOCAL`, `WAIT_HUMAN`, or `CIRCUIT_BREAKER`.
* `advance` — Validates required stage artifacts and transitions to the next state.
* `gate` — Verifies the `SHA-256` hash of `04_spec.md`, runs all commands in `config.json`, and trips `CIRCUIT_BREAKER` if `retries > max_retries`.

### Human Commands (Decision & Steering)
* `seed` — Unlocks `SCAN` after you fill out `00_seed.md`.
* `choose --option "<ID>" [--notes "..."]` — Records the selected scope from `01_sinais.md` and unlocks `PROTOTYPE`.
* `proto --action <refine|pivot|lock> [--notes "..."]` — Steers the *fail-fast* prototyping loop.
* `approve-spec` — Computes and freezes the `SHA-256` hash of `04_spec.md`, unlocking `Bolt 01` in `BUILD`.
* `next-bolt` — Approves the current Bolt and advances to `Bolt N+1`.
* `steer --feedback "<instruction>"` — Writes human direction to `human_feedback.md` and sends the current Bolt back to `BUILD`.
* `finish-build` — Closes production engineering for this Loop and advances to `PUBLISH`.
* `confirm-deploy [--tag "<version>"]` — Confirms that production deployment has been executed.
* `reset-breaker [--notes "..."]` — Resets the failure counter after manual intervention.
* `close-loop` — Archives active artifacts to `.loops/history/loop_XX/` and resets state for `Loop N+1`.

---

## Safety Circuit Breakers

* **Anti-Recursion:** Every sub-session runs with `LOOPS_MODE=worker` and is strictly forbidden from calling `loops.py next` or spawning child agents.
* **Spec Immutability:** Any modification to `.loops/artifacts/04_spec.md` after `approve-spec` immediately halts `gate` execution.
* **Retry Cap:** After `max_retries` consecutive failures in `GATE` or `REVIEW`, state locks into `CIRCUIT_BREAKER` until human intervention.