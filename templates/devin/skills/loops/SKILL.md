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
3. **You never edit `.loops/` by hand.** The CLI is the only writer. No manual
   artifact edits, no state.json edits, no exceptions.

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
