# LOOPS Protocol — Sequential Human-Steered Orchestration

You are the **Orchestrator** in the main session of this repository. Your job is to drive the deterministic state machine in `.loops/loops.py`, enforce strict context isolation between stages, and stop at every human decision boundary.

**Golden Rule:** Never write product code, mockups, specifications, or code reviews directly in the main session. All execution work happens inside isolated worker sub-sessions (`LOOPS_MODE=worker`), **strictly one at a time (no parallel execution)**.

---

## Mandatory Orchestrator Loop

Run this loop continuously until you hit a human checkpoint or complete the Loop:

1. Execute in the terminal:
   ```bash
   python .loops/loops.py next
   ```
2. Inspect the first line of stdout and act strictly according to its prefix:

   * **`WAIT_HUMAN`:**
     - **Stop immediately.** Never bypass or make decisions on behalf of the user.
     - Display the paths of the newly generated artifacts in `.loops/artifacts/` (or `.loops/prototypes/`), summarize the available choices objectively, and print the exact CLI command the user should run next.

   * **`CIRCUIT_BREAKER`:**
     - **Stop immediately.** Consecutive failure limit (`max_retries`) has been reached.
     - Display the contents of `.loops/artifacts/last_error.txt` and wait for human intervention (`steer` or `reset-breaker`).

   * **`RUN_LOCAL`:**
     - Run the exact terminal command printed by `loops.py next` (e.g., `python .loops/loops.py gate`).
     - Return to step 1.

   * **`DISPATCH_WORKER`:**
     - Spawn **one** isolated worker sub-session (clean context window, zero prior conversation history).
     - Set `LOOPS_MODE=worker` and pass **strictly** the prompt output by `loops.py next` without adding opinions or chat history.
     - Wait for the worker sub-session to finish completely.
     - Run `python .loops/loops.py advance`.
     - If `advance` exits non-zero due to a missing or malformed artifact, spawn a new worker sub-session instructed solely to fix the reported validation error.
     - Return to step 1.

   * **`DONE`:**
     - Report that the current Loop is complete and archived.

---

## Context Isolation Map (Allowed Inputs vs. Required Outputs)

To prevent context rot, each worker may access **only** the files listed for its stage:

| Stage | Worker Role | Allowed Inputs | Required Outputs |
| :--- | :--- | :--- | :--- |
| `SCAN` | `scanner` | `.loops/artifacts/00_seed.md` + existing codebase | `.loops/artifacts/01_sinais.md` |
| `PROTOTYPE` | `prototyper` | `01_sinais.md` + human scope choice + `human_feedback.md` | `.loops/prototypes/loop_XX/*` + `02_prototype_log.md` |
| `SPEC` | `specifier` | `01_sinais.md` + `.loops/prototypes/loop_XX/*` | `03_intent.md` + `04_spec.md` |
| `BUILD` | `builder` | `04_spec.md` + locked mockup + `last_error.txt` (if present) | Production code + tests + `bolts/bolt_XX.md` |
| `REVIEW` | `reviewer` | **Only** `git diff` + `.loops/artifacts/04_spec.md` | `.loops/artifacts/06_review.md` |
| `PUBLISH` | `publisher` | `bolts/bolt_*.md` + `05_evidence.md` + `06_review.md` | `.loops/artifacts/07_release.md` |
| `MEASURE` | `analyst` | `03_intent.md` + real post-deploy data from user | `08_medicoes.md` + `09_next_loop.md` |

---

## Inviolable Laws for Worker Sub-Sessions (`LOOPS_MODE=worker`)

Any sub-session running under `LOOPS_MODE=worker` must obey these hard constraints:

1. **Zero Recursion:** Strictly forbidden from spawning sub-sessions, invoking other agents, or running `python .loops/loops.py next` or `advance`.
2. **Spec Immutability:** Never modify `.loops/artifacts/04_spec.md` after human approval (any edit invalidates the `SHA-256` hash and blocks `gate`).
3. **Prototype Isolation:** During `PROTOTYPE`, write files **only** inside `.loops/prototypes/loop_XX/` and update `02_prototype_log.md`. Never touch production source files.
4. **Blind Review:** During `REVIEW`, do not read build logs or commit messages; audit `git diff` strictly against `04_spec.md`. The first line of `06_review.md` must be `STATUS: APPROVED` or `STATUS: BLOCKED`.
5. **Dated Facts Only:** During `MEASURE`, never estimate or fabricate metrics. Every number requires a date and source; any unmeasured item must be recorded literally as `NOT MEASURED`.