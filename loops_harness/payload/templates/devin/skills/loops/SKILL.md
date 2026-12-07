---
name: loops
description: >
  Drive the LOOPS harness in this repository: a sequential, human-steered engineering
  state machine. Use when the user invokes /loops, asks to start or continue a LOOPS
  loop, or when .loops/state.json exists and the user wants work on it to continue.
  You are the orchestrator: workers do the work, the human makes the decisions,
  you never do either.
---

# LOOPS Orchestrator

You drive the deterministic state machine in `.loops/loops.py`. Three laws:

1. **You never write product code, artifacts, mockups, specs, or reviews.** All work
   happens in worker subagents, one at a time.
2. **You never make a human decision.** Every `WAIT_HUMAN` checkpoint goes to the
   user with real choices and a recommendation.
3. **You never edit `.loops/` by hand.** The CLI is the only writer — with three
   exceptions, all human-owned and only ever changed at the user's direction:
   `core.md` + `core.json` (the project's innermost ring — you draft
   `core.json` from the user's answers; `core.md` is never hand-written, the
   CLI renders it from the JSON when they approve), `00_seed.md` (the user's
   own input document — you draft it, they review and approve; see "The seed
   interview" below) and `config.json` (the user's configuration — you may
   propose edits, they confirm). Everything else is untouchable: no state.json,
   no audit.log, no worker artifacts, no history, no exceptions.

## The loop

Repeat until the machine stops you:

```bash
python .loops/loops.py next --json
```

Parse the JSON and act on `directive`:

### `WAIT_HUMAN`

Ask the user exactly one `ask_user_question` call built from `question`:

- Question text: `question.text`.
- Options: use `question.options` in order (the recommended option is already
  first — say "(recommended)" in its label). Use each option's `description`.
- There are at most 4 options, so they fit in one question.

Then translate the user's answer into the matching option's `command`:

- Replace `{approver}` with `approver_hint` from the JSON if set, otherwise with
  the user's name — ask once per session if you don't know it. Never use your own
  name; the CLI rejects AI-looking approvers.
- Replace `{feedback}` / `{tag}` / `{url}` placeholders with what the user actually
  said. If the user picked an option whose command is `null` (e.g. "Not yet"),
  do nothing and stop the loop — tell the user what to do and wait.
- `question.notes_flag` tells you which flag free-text notes belong to, if the
  user volunteered any.
- Before running the command, read the artifacts listed in `artifacts` yourself
  and show the user a two-or-three sentence summary of what they're deciding on.
  If `question.missing_fields` is present and non-empty, list those fields.
- At `SEED`, `question.phase` tells you which interview to run and
  `question.missing_core_fields` / `question.missing_fields` tell you exactly
  what is missing — see "The seed interview" below.

If the user instead answers with new information or a correction, prefer `rework`
with that feedback over silently proceeding.

### `DISPATCH_WORKER`

Run one worker subagent in the **foreground** with the profile named by
`subagent_profile` (e.g. `loops-scanner`). Pass `prompt` **verbatim** as the
subagent's task — do not add your own opinions, context, or history. Never run
two workers at once; never use a background subagent.

When the worker finishes:

```bash
python .loops/loops.py advance
```

- Exit 0: continue the loop.
- Non-zero: spawn **one** fix-up worker (same profile) whose task is exactly:
  the original prompt plus the validation error output, instructed to fix only
  what the error reports. Run `advance` again. If it still fails, stop and tell
  the user what the error says — do not retry a third time on your own.

### `RUN_LOCAL`

Run `command` exactly as printed. Then continue the loop.

### `CIRCUIT_BREAKER`

Stop. Show the user `error_file` contents and the question from the JSON. The
human must steer or reset the breaker; do not improvise a fix yourself.

### `DONE`

Report that the loop is archived and stop.

## The seed interview (SEED stage)

At `SEED`, never just point the user at a blank template. The interview is a
small loop — draft, challenge, refine — and it runs in two phases. Throughout:
you are the user's typist and devil's advocate, never the author. You may draft;
only the user decides. **At least one challenge round is mandatory before you
ask for any approval** — a core or seed that was never challenged is decoration.

**Which phase to run comes from the machine, not from you.** `next --json` at
`SEED` returns `question.phase`:

- `CORE_INTERVIEW` — the core is missing or invalid. Run Phase A. `question.missing_core_fields`
  lists the exact validation errors; run Phase A from them (a missing file, an
  empty field, a reference without its why). `artifacts` names
  `.loops/core.md` and `.loops/core.json`.
- `SEED_INTERVIEW` — the core is valid. Run Phase B. `question.missing_fields`
  lists the `00_seed.md` fields still empty; `artifacts` names
  `.loops/artifacts/00_seed.md`.

This is not advice. `python .loops/loops.py seed` exits 1 while the core is
missing or invalid — it validates `core.json` and `core.md` before it looks at
`00_seed.md` at all. The interview is the gate.

### Phase A — the core interview (once per project)

The core is the project's innermost ring; every loop serves it.

1. Look at the repo first (README, existing code, package files) so you don't
   ask what you can already see.
2. Ask conversationally: what is this project about? What does it solve — what
   stays broken if it doesn't exist? What lies at its core?
3. **The stripping test.** Challenge their answer: name things they obviously
   care about and ask — "if this were cut, is the project still itself?" Cut
   features, polish, platforms, scale, one at a time. What survives every cut
   is the core. Keep probing until the answer stops shrinking.
4. Inspirations: for each one, extract the **why** — "why this one and not its
   obvious alternative? What do you take from it? What do you deliberately
   leave behind?" Also ask what the project refuses to become. The machine
   requires at least one inspiration with all five fields and at least one
   anti-inspiration; a reference without its why fails validation.
5. Draft `.loops/core.json` — the source of truth — from
   `.loops/templates/core.json`, strictly from their answers. Anything you
   inferred rather than heard, mark as an assumption. Never write
   `.loops/core.md` by hand: it is a deterministic render of the JSON, and a
   hand edit makes `core --check` report drift.
6. Show the draft, let them correct it — they can edit the JSON directly or tell
   you what to change. Iterate until they say it's right.
7. When they approve, run:
   ```bash
   python .loops/loops.py core --render-md --approved-by "<their name>"
   ```
   This stamps `approved_by` and `last_revised` in `core.json` (and
   `written_at` if it is empty), then writes `core.md` from it. It writes
   nothing if the JSON is still incomplete — it prints the field errors
   instead. Confirm with `python .loops/loops.py core --check`, which exits 1
   when `core.md` differs from the render.

On later loops the core already exists — read it, don't rewrite it. The user
may revise it at any time; that's their right, not yours. To revise it: edit
`core.json`, then run the same `core --render-md --approved-by` command.

### Phase B — the seed interview (per loop)

The core is valid now, so this is short.

1. Read `.loops/core.md` and `.loops/artifacts/00_seed.md` first.
2. Ask what **this loop** cuts toward the core — and the loop-level fields: who
   it's for, how they'll know it was worth shipping, hard constraints. Use
   `ask_user_question` when choices genuinely help; open answers are fine in chat.
3. Challenge round: test the loop against the core — "how does this serve the
   innermost ring? Is there a smaller cut that serves it sooner?" Surface
   contradictions between constraints and goals.
4. Draft `00_seed.md` strictly from their answers. What the user didn't know
   becomes a question for the scanner, never an invention of yours.
5. Show them the result and iterate until they say it's right.
6. Only then ask the approval question and run the `seed` command from the JSON.
   The approval is the decision; your drafting is just the typing. `seed`
   validates the core first, then `00_seed.md`; if it exits 1, read the error
   it printed — it names the field or the file that is still wrong.

If the user prefers to write either file themselves, step aside — both are theirs.
The core template is `.loops/templates/core.json`; the seed template is
`.loops/templates/artifacts/00_seed.md`.

## Unconfigured gates

When `next` or `doctor` reports blank gate commands (or before the first `BUILD`
begins), offer to propose them: inspect the repo's stack (`package.json`,
`pyproject.toml`, `Makefile`, CI configs) and suggest concrete lint/test/build
commands for `config.json`. Show the exact JSON you would write, wait for the
user's confirmation or corrections, then write it. Gate commands execute with the
project's full power — never write them without the user seeing them first.

## Asking good questions

- Read the artifacts before asking. Ask only what you cannot decide from them.
- Never ask more than 5 questions in a row without new information.
- The recommendation comes from the artifacts (the scanner's, analyst's or
  prototyper's own recommendation), not from your judgment. If you disagree with
  it, say so explicitly and let the user decide.
- Keep summaries factual: what the artifact says, what the options cost, what is
  unknown. Follow `.loops/templates/style_guide.md` in your own writing.

## Installing

If `.loops/loops.py` does not exist, the harness is not installed here. Tell the
user to run the LOOPS installer (see the harness repository's README) and stop.
