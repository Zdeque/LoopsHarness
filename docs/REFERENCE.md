# Prumo reference

Operator documentation for Prumo 2.0 — the machine's commands, exit codes,
configuration, and platform integration. You do not need any of this to use
Prumo: the orchestrator agent operates the machine, and checkpoint questions
explain themselves as they come. This file is for when you want to drive the
CLI by hand, configure a project precisely, or understand exactly what a
failure meant.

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

Every command that changes state ends by printing the next directive, so a
step is one call rather than two. With `--json` the directive is the same
JSON object `next --json` emits.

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

`.prumo/config.json` ships blank and safe. During onboarding the agent reads
your stack and proposes gate commands; you correct and confirm, it types.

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
- Blank gate commands mean "not configured" and exit 4 — a missing check is
  never a passed one.
- `scope_check` diffs each bolt against the commit where it started; it needs git.
- `worker_runner` is `"subagent"` by default. Set it to a command template
  containing `{prompt_file}` (for example `"claude -p {prompt_file}"`) and
  `run-worker` runs the worker itself instead.
- `bolt_base` is machine state, not user configuration: it is recorded when a
  bolt starts, and the gate diffs that bolt against it.
- `plugins` lists optional gate plugins. A plugin entry carries `name`,
  `cmd`, and `enabled`; enabled plugins with blank commands fail configuration
  like blank gates. The shipped example, `web_visual.py`, checks pages with
  Playwright when it is installed.
- `PRUMO_APPROVER` in the environment supplies the approver name when
  `--approved-by` is not passed. AI-looking names are rejected either way.

## Driving it yourself, with no agent

`next` tells you the next step in plain text, and every transition prints the
step after it:

```bash
python .prumo/prumo.py core --init     # create core.json and print the questions
# fill .prumo/core.json, then:
python .prumo/prumo.py core --render-md --approved-by "Ana Silva"
python .prumo/prumo.py next            # what the machine wants next, with its why
python .prumo/prumo.py gates           # suggested lint/test/build commands for your stack
```

At a worker stage, `next` says which role you are playing, which file to
write, and that you run `advance` when done. `status` shows where you are on
the path. Checkpoint questions end with a `watch it live` line pointing at
the dashboard.

## Devin CLI/Desktop integration

Installed by default with `--platform devin`:

- `/prumo`: the orchestrator skill. Turns `WAIT_HUMAN` into real question
  prompts in the fixed minimal format, and keys the interview to the phase
  the machine reports.
- Three worker profiles — `prumo-specifier`, `prumo-builder`, and
  `prumo-reviewer` — with per-role tool limits matching the three worker stages.
- An experimental `devin_guard` hook. It records when you were actually asked
  a decision question, blocks workers from human decision commands, catches
  direct writes to protected harness files, hides sealed review inputs from
  read/write/shell access, and allows read-only `core` validation without
  approval. It is a second line, not the enforcement boundary: the CLI's own
  validation is the real enforcement, and the hook fails open when a payload
  is malformed or unknown.

Worker sessions are expected to run with `PRUMO_MODE=worker` in the
environment; mutating commands then refuse with exit 3. The three worker
profiles set it automatically.

## Commit between bolts

Prumo does not create product commits for you. When a bolt has passed gate
and review, commit its accepted product and artifact changes before choosing
the next bolt. That makes the next bolt's boundary clean.

If tracked or untracked non-`.prumo/` files are still dirty, `next-bolt`
warns on stderr and names the paths. It still proceeds, but those leftovers
will be attributed to the next pass in the scope diff and blind review. Treat
the warning as a hygiene problem: commit or discard bolt output before moving
on.

## Where Prumo stops

Be honest about the string. It shows the wall is crooked; it does not handcuff
the builder.

- **The CLI is the enforcement.** Anyone with a free shell can still edit
  files. Prumo makes skipping a rule loud, not impossible.
- **The audit log is tamper-evident, not tamper-proof.** Commit `.prumo/` and
  review it like code.
- **The hook guard is Devin-only, experimental, and heuristic.** It
  intentionally fails open when it cannot understand a payload. Elsewhere the
  enforcement is the CLI plus `AGENTS.md`.
- **Approver checks catch mistakes, not impostors.** On shared projects, use
  the `approvers` allowlist.
- **Per-attempt gate logs are not physically sealed** during review — only
  the evidence summary and the bolt report are. The reviewer is instructed
  not to read logs, but this is a process boundary rather than a filesystem
  guarantee.
- **`drop --revert` is destructive by design.** It is never the default, it
  archives first, and ambiguous ownership requires an explicit `--force`
  override.

## Upgrading and reinstalling

Re-running the installer is safe. It updates the tooling and keeps your core,
artifacts and history.

Prumo 2.0 is a breaking redesign of the 16-stage Prumo 1.x machine. There is
no automatic migration path for a v1 workspace; archive or clone the old
workspace yourself, then reinitialize a fresh Prumo workspace.
