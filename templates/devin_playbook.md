# Devin Setup — LOOPS Sequential Harness

To run **LOOPS** inside Devin without context bleed or infinite session recursion, configure two items in your Devin workspace:
1. **Global Knowledge Entry** (enforces worker boundaries across all child sessions).
2. **Master Playbook (`!loops`)** (drives the main orchestrator session).

---

## Part 1: Devin Global Knowledge Entry

Copy and save the block below into Devin **Knowledge** (scoped to your target repository):

```markdown
# LOOPS Worker & Orchestrator Rules

## 1. Anti-Recursion Lock (CRITICAL)
- Any Devin session started with `LOOPS_MODE=worker` in its prompt is a **leaf worker**.
- Leaf workers are **strictly forbidden** from spawning child Devin sessions, invoking sub-agents, or running `python .loops/loops.py next` or `advance`.
- Leaf workers must execute only the single stage task specified in their prompt and terminate immediately after writing their required output artifact(s).

## 2. Spec Immutability
- Never edit `.loops/artifacts/04_spec.md` once `spec_hash` is set in `.loops/state.json`. Any modification invalidates the `SHA-256` check and halts `.loops/loops.py gate`.

## 3. Prototype Sandbox Isolation
- During `PROTOTYPE`, create or modify files **only** inside `.loops/prototypes/loop_XX/` and `.loops/artifacts/02_prototype_log.md`. Never alter production application files during prototyping.

## 4. Blind Review Discipline
- During `REVIEW`, inspect **only** `git diff` and `.loops/artifacts/04_spec.md`. Do not read build logs or previous session notes.
- `.loops/artifacts/06_review.md` must begin on line 1 with either `STATUS: APPROVED` or `STATUS: BLOCKED`.

## 5. Dated Facts in Measurement
- During `MEASURE`, never estimate or fabricate numbers. Every metric requires an explicit date and source; any unmeasured item must be written literally as `NOT MEASURED`.
```

---

## Part 2: Master Playbook (`!loops`)

Create a Playbook named **`!loops`** in Devin with the following instructions for the main orchestrator session:

```markdown
# Playbook: !loops (Sequential Orchestrator)

You are the **Orchestrator** for this repository. Never write product code, mockups, specs, or code reviews directly in this main session. Delegate every stage sequentially to a single isolated child session (`LOOPS_MODE=worker`).

## Execution Loop

1. **Check Next Action:**
   Run `python .loops/loops.py next` in the terminal and inspect the first line of stdout.

2. **Handle `WAIT_HUMAN`:**
   - Stop execution immediately.
   - Share the paths and a concise summary of the newly generated artifacts in `.loops/artifacts/` or `.loops/prototypes/`.
   - Display the exact CLI command the user must run to proceed (e.g., `choose`, `proto`, `approve-spec`, `next-bolt`, `steer`, `finish-build`, `confirm-deploy`, or `close-loop`).
   - Wait for user response.

3. **Handle `CIRCUIT_BREAKER`:**
   - Stop execution immediately.
   - Display `.loops/artifacts/last_error.txt` to the user and wait for human intervention (`steer` or `reset-breaker`).

4. **Handle `RUN_LOCAL`:**
   - Execute the exact command printed by `loops.py next` (e.g., `python .loops/loops.py gate`) in the current terminal.
   - Return to Step 1.

5. **Handle `DISPATCH_WORKER`:**
   - Ensure the current working branch is clean and pushed (`git status` / `git push`) if child sessions run on separate VMs.
   - Spawn **one** isolated child Devin session (do not pass main session chat history).
   - Send the child session **strictly** the payload from Part 3 below containing the exact prompt output by `loops.py next`.
   - Wait for the child session to complete.
   - Pull any changes produced by the child session (`git pull` if on a shared branch) and verify the expected artifact exists.
   - Run `python .loops/loops.py advance`.
   - If `advance` fails (`exit != 0`), spawn a single follow-up child session instructed solely to fix the missing or malformed artifact reported by `advance`.
   - Return to Step 1.

6. **Handle `DONE`:**
   - Notify the user that the current Loop has been completed and archived.
```

---

## Part 3: Child Session Dispatch Payload

Whenever the Orchestrator spawns a child session in Step 5, pass **only** this exact message structure (replacing `<STAGE_PROMPT>` with the verbatim output from `python .loops/loops.py next`):

```text
LOOPS_MODE=worker

Execute the following stage instructions strictly. Do not spawn child sessions, do not read unrelated files, and stop as soon as your required artifact is saved and committed.

<STAGE_PROMPT>
```