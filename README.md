<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo-light.svg" alt="Prumo — a plumb line, and the word Prumo in pixel lettering" width="340">
  </picture>


  <p><strong>Your AI agent builds fast. Prumo makes it build straight.</strong></p>

  <p>
    <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-6D28D9"></a>
    <img alt="Python 3.10+, standard library only" src="https://img.shields.io/badge/python%203.10%2B-stdlib%20only-6D28D9">
  </p>
</div>

---

AI agents are great builders and terrible employees. They pick the scope without asking. They write a thousand lines before you have seen one. They report the tests as green when the tests never ran.

**Prumo is a small Python state machine that lives in your repo and says no.**

The agent proposes. You decide. Prumo checks.

*(prumo, pt-BR: a plumb line. The weight on a string that tells a mason the wall is crooked. Same job, different wall.)*

## What it does

- **Makes you state the core first.** What you are building, what it solves, what survives when you cut everything else. No core, no loop.
- **Puts the core in every worker's head.** Every worker prompt carries the Project North Star, so a fresh context never starts blind.
- **Forces every real decision to you.** At most four options, exactly one recommendation, the purpose of the question, and your name on the answer.
- **Freezes one build contract.** `01_spec.md` holds the objective, exclusions, acceptance criteria, architecture, and bolt plan. Change one character after approval and the gate refuses to run.
- **Builds in bounded bolts.** Each bolt declares its files up front. The gate diffs the work against the bolt boundary.
- **Runs your real checks and keeps the receipts.** Lint, tests, build, and enabled plugins, with timeouts and full logs.
- **Reviews blind.** A fresh worker sees only the diff, untracked files, and the frozen spec. The builder's report and gate evidence are physically sealed away until the review ends.
- **Keeps closing honest.** A run closes only after the final planned bolt passes review. Extra work means lawfully amending the spec, not inventing an unplanned bolt.
- **Can drop a run without deleting your work.** `drop` archives the contract, evidence, state, patch, and untracked-file copies first. Product files stay untouched unless you explicitly ask for `--revert`.
- **Refuses to act on stale state.** Two transitions back to back, or a step invented after a failure, and the machine stops until it has been polled again.

## Things your agent will try

| The agent tries to... | What happens |
| :--- | :--- |
| Start building with no stated purpose | `seed` refuses (exit 1) |
| Quietly edit the spec after you approved it | digest mismatch, gate never runs (exit 2) |
| Drive the machine from a worker session | refused (exit 3) |
| Call an unconfigured check "passed" | blank gates never pass (exit 4) |
| Sign your approval as itself | AI-looking names rejected, nothing written (exit 5) |
| Act on a step it invented after a failure | stale state refused until it polls again |
| Touch files outside the bolt | scope diff fails the gate |
| Resubmit the same output after a failure | `advance` blocks it |
| Read the builder's report or the gate evidence during a "blind" review | both are sealed away from their usual paths |
| Let a test hang forever | timeout, and a timeout is a failure |
| Grade its own homework | a fresh worker does it, blind |
| Write "fast, clean, robust" as acceptance criteria | lint blocks it |
| Add an unplanned bolt after the plan is complete | `next-bolt` refuses; `amend-spec` is the lawful path |
| Treat `drop` as a delete button | the default archives and leaves product files alone |
| Rewrite history | hash-chained `audit.log`; `doctor` checks it |

No vibes. Just exit codes.

## How it works

One run of the loop is eight stages. Three of them are human checkpoints; the machine never decides what matters:

```
◎ Seed → ▸ Spec → ◎ Spec approval → ▸ Build → ⚙ Gate → ▸ Review → ◎ Check → ◎ Done

◎ human checkpoint or terminal state   ▸ a worker works   ⚙ the machine runs your checks locally
```

Three roles, no overlap:

| Role | Who | Job |
| :--- | :--- | :--- |
| **Orchestrator** | your main agent session | runs the machine, asks you questions, never writes code |
| **Worker** | an isolated specifier, builder, or reviewer sub-session | does one job with only the inputs that job needs |
| **You** | the human | decide everything that matters |

The orchestrator runs one command in a loop:

```bash
python .prumo/prumo.py next --json
```

It answers with one of five things: `DISPATCH_WORKER` (run this worker with this prompt), `RUN_LOCAL` (run this exact command), `WAIT_HUMAN` (ask the person, here are the options), `CIRCUIT_BREAKER` (too many failures, intervene), or `DONE`.

Every command that changes state answers the same way, so a step is one call rather than two — the transition and the next directive come back together.

Building happens in small **bolts**, and the checkpoint loops until the frozen plan is built:

```
BUILD       worker implements one bolt, inside its declared files
GATE        spec hash → scope diff → your lint/test/build → plugins → evidence
REVIEW      fresh worker audits the diff against the spec, blind
CHECK       you pick the lawful next move
```

While planned bolts remain, `CHECK` offers at most four moves: `next-bolt` (recommended), `steer`, `amend-spec`, or `drop --next`. After the final planned bolt passes review, the close moves replace the next-bolt move: `close-loop --next` (recommended), `close-loop`, `steer`, or `drop --next`.

A run cannot close early just because the agent is tired of the plan. If the work revealed that the plan was wrong, change the contract with `amend-spec`; do not invent an unplanned bolt.

The machine's tokens (`bolt`, `loop`, `WAIT_HUMAN`, the stage names) are the contract you see here and in `--json`; the human-facing text and the dashboard speak friendlier names for the same things — a bolt is a **build pass**, a loop is a **run**, retries count as **attempts**, `WAIT_HUMAN` is **Decision needed**.

### Commit between bolts

Prumo does not create product commits for you. When a bolt has passed gate and review, commit its accepted product and artifact changes before choosing the next bolt. That makes the next bolt's boundary clean.

If tracked or untracked non-`.prumo/` files are still dirty, `next-bolt` warns on stderr and names the paths. It still proceeds, but those leftovers will be attributed to the next pass in the scope diff and blind review. Treat the warning as a hygiene problem: commit or discard bolt output before moving on.

## The core (the part you write once)

Before loop one, Prumo interviews you and saves the answers in `.prumo/core.json` and `.prumo/core.md`:

- **What this is** and **what it solves**
- **The innermost core.** The stripping test: cut features, polish, platforms, one at a time. Still itself? What survives is the core.
- **References, with the why.** Why this one and not the obvious alternative. What to take, what to leave.
- **What it refuses to become.**

`core.json` is the source of truth. `core.md` is rendered from it — hand edits fail `core --check`, and the fix is to edit the JSON and re-render.

A loop cannot start if the core is missing, half-filled, full of `<placeholders>`, or has a reference with no *why*. Workers cannot edit it. When a loop closes or drops, the core is archived with it.

## What a checkpoint looks like

The machine computes the question, the orchestrator relays it in a fixed minimal format — where you are, what is being asked, why it matters, and what each option costs:

```
run 01 · Check (stage 7/8) · build pass 01 · attempt 1 of 3
Decision needed (WAIT_HUMAN): Build pass 01 passed gate and review; 1 planned build pass(es) remain. What next?
  why: run 01 cuts toward: prove the loop end to end — it serves the core: the rules must bite, not the UI
  1. Next build pass (recommended)
     Move to planned build pass 02.
     run: python .prumo/prumo.py next-bolt --approved-by "Ana Silva"
  2. Steer with feedback
     Send the same build pass back with steering notes.
     run: python .prumo/prumo.py steer --feedback "<feedback>" --approved-by "Ana Silva"
  3. Amend the spec
     Correct the frozen contract before the next build pass commits to it.
     run: python .prumo/prumo.py amend-spec --reason "<feedback>" --approved-by "Ana Silva"
  4. Drop and start the next run
     Archive this run as dropped and reseed the next loop; product files stay untouched unless --revert is explicitly added.
     run: python .prumo/prumo.py drop --next --reason "<feedback>" --approved-by "Ana Silva"
```

You answer `1`, or steer with the sentence the builder needs to hear, and the orchestrator runs the matching command. The decision is yours; the audit log keeps the decision, the approver, and the reason.

Two things worth knowing about questions:

- **A question with only one answer is never asked.** If a checkpoint collapses to a single lawful path, the machine says so as a defect report instead of performing a fake choice.
- **Don't like what a worker made?** At spec approval, send it back verbatim:

```bash
python .prumo/prumo.py rework --feedback "the spec misses the CLI-only constraint" --approved-by "Ana"
```

A real build sometimes discovers the spec was wrong. That is the one lawful way to change a frozen contract:

```bash
python .prumo/prumo.py amend-spec --reason "bolt 01 needs a shared helper file the plan missed" --approved-by "Ana"
```

It re-freezes the spec, records the reason and your name in the file and the audit log, and sends the amended contract back through the build, gate, and blind review path.

And sometimes the right answer is to stop:

```bash
python .prumo/prumo.py drop --reason "the first pass disproved the premise" --approved-by "Ana"
```

`drop` is valid at `CHECK`, requires a non-empty reason, and archives before it changes state. Without `--next`, the run ends at `DONE`; with `--next`, loop `N+1` starts at `SEED`. The default never mutates product files. `--revert` is the explicit destructive escape hatch: it reverse-applies the archived diff and deletes the untracked product files captured in the archive, and it refuses ambiguous ownership unless you also pass `--force`.

## Install

```bash
pipx install prumo-ai          # or: pip install prumo-ai

prumo install /path/to/your-project
cd /path/to/your-project
git init && git add -A && git commit -m "start"    # the scope check needs git
```

No pip? Clone this repo and run `python install.py /path/to/your-project`. Your project gets its own copy in `.prumo/`, so everyone else needs only Python.

Prumo 2.0 is a breaking redesign of the 16-stage Prumo 1.x machine. There is no automatic migration path for a v1 workspace; archive or clone the old workspace yourself, then reinitialize a fresh Prumo workspace.

Then tell your agent to start. On Devin CLI/Desktop, run `/prumo`. It will:

1. Interview you for the **core**. Once per project.
2. Interview you for the loop's **seed**. Once per loop.
3. Read your stack and propose your **lint, test and build commands**. You say yes, it types.

You approve everything. The agent just types. On other platforms, the same flow lives in the `AGENTS.md` protocol.

**Driving it yourself, with no agent?** `next` tells you the next step in plain text, and every transition prints the step after it:

```bash
python .prumo/prumo.py core --init     # create core.json and print the questions
# fill .prumo/core.json, then:
python .prumo/prumo.py core --render-md --approved-by "Ana Silva"
python .prumo/prumo.py next            # what the machine wants next, with its why
python .prumo/prumo.py gates           # suggested lint/test/build commands for your stack
```

At a worker stage, `next` says which role you are playing, which file to write, and that you run `advance` when done. `status` shows where you are on the path.

Want to see the loop instead of reading it? `python .prumo/prumo.py dashboard` serves a live page at localhost — the stage path with where you are, the pending question with its why, every decision you have made so far, and a glossary of the machine's words at the bottom. Read-only; stop it with Ctrl-C.

Re-running the installer is safe. It updates the tooling and keeps your core, artifacts and history.

Set your name once per shell:

```bash
export PRUMO_APPROVER="Ana Silva"
```

## Where Prumo stops

Be honest about the string. It shows the wall is crooked; it does not handcuff the builder.

- **The CLI is the enforcement.** Anyone with a free shell can still edit files. Prumo makes skipping a rule loud, not impossible.
- **The audit log is tamper-evident, not tamper-proof.** Commit `.prumo/` and review it like code.
- **The hook guard is Devin-only, experimental, and heuristic.** It intentionally fails open when it cannot understand a payload. Elsewhere the enforcement is the CLI plus `AGENTS.md`.
- **Approver checks catch mistakes, not impostors.** On shared projects, use the `approvers` allowlist.
- **Per-attempt gate logs are not physically sealed** during review — only the evidence summary and the bolt report are. The reviewer is instructed not to read logs, but this is a process boundary rather than a filesystem guarantee.
- **`drop --revert` is destructive by design.** It is never the default, it archives first, and ambiguous ownership requires an explicit `--force` override.

## Command reference

| Command | What it does |
| :--- | :--- |
| `init` | create missing workspace files; never overwrites |
| `status` | stage summary; allowed in worker mode |
| `next [--json]` | the next directive |
| `rework --feedback …` | send spec approval back to the specifier with feedback |
| `advance` | validate worker output, move forward |
| `run-worker [--timeout S]` | optional, off by default: run the configured headless worker, then advance |
| `gate` | hash → scope → gates → plugins → evidence |
| `seed` | validate core and seed, enter SPEC |
| `approve-spec` | freeze the spec, start BUILD |
| `amend-spec --reason R` | amend the frozen spec mid-build, re-freeze, audit the why |
| `next-bolt` | accept this bolt and start the next planned bolt |
| `steer --feedback …` | write human feedback and send the pass back to BUILD |
| `reset-breaker` | clear the circuit breaker and retry the build pass |
| `close-loop [--next] [--notes N]` | archive a completed run and the core; optionally start the next loop |
| `drop [--next] --reason R [--revert] [--force]` | archive the run as dropped; product files stay untouched unless `--revert` is explicit |
| `doctor` | workspace health report; allowed in worker mode |
| `dashboard [--port P] [--no-open]` | serve a live read-only page tracking the loop |
| `gates` | suggest lint/test/build commands for this repo; read-only |
| `core [--check] [--init] [--render-md]` | validate the core, create it from the template, or render `core.md` from `core.json` |

## Exit codes

| Code | Meaning |
| :--- | :--- |
| 0 | success |
| 1 | validation failure |
| 2 | spec tamper: digest mismatch, gate never ran |
| 3 | worker-mode refusal |
| 4 | did-not-run: gates unconfigured or git missing; no retry consumed |
| 5 | approver rejected: nothing written |

## Configuring your project

`.prumo/config.json` ships blank and safe. During onboarding the agent reads your stack and proposes gate commands; you correct and confirm, it types.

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
  "worker_constraints": [
    "Never modify .prumo/artifacts/01_spec.md after human approval.",
    "Keep each Bolt focused on the files listed in 01_spec.md Section 4."
  ],
  "worker_runner": "subagent"
}
```

- `{python}` expands to the running interpreter, so gate commands stay portable.
- Blank gate commands mean "not configured" and exit 4 — a missing check is never a passed one.
- `scope_check` diffs each bolt against the commit where it started; it needs git.
- `worker_runner` is `"subagent"` by default. Set it to a command template containing `{prompt_file}` (for example `"claude -p {prompt_file}"`) and Prumo runs the worker itself instead.
- `bolt_base` is machine state, not user configuration: it is recorded when a bolt starts, and the gate diffs that bolt against it.

## Devin CLI/Desktop integration

Installed by default with `--platform devin`:

- `/prumo`: the orchestrator skill. Turns `WAIT_HUMAN` into real question prompts in the fixed minimal format, and keys the interview to the phase the machine reports.
- Three worker profiles — `prumo-specifier`, `prumo-builder`, and `prumo-reviewer` — with per-role tool limits matching the three worker stages.
- An experimental `devin_guard` hook. It records when you were actually asked a decision question, blocks workers from human decision commands, catches direct writes to protected harness files, hides sealed review inputs from read/write/shell access, and allows read-only `core` validation without approval. It is a second line, not the enforcement boundary: the CLI's own validation is the real enforcement, and the hook fails open when a payload is malformed or unknown.

---

Python 3.10+. Linux, macOS, Windows. Standard library only, so there is nothing to vendor and nothing to break.

*Obra no prumo.* (A wall that is true.)

[MIT](LICENSE) © 2026 Melquisedeque
