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

## What using it feels like

You don't operate Prumo. You answer it.

1. **Tell your agent to start.** Prumo interviews you — once per project, about what you are building, what it solves, and what survives when everything optional is cut away (the *core*); once per run, about what this run cuts toward it. It pushes back while you answer. A core that was never challenged is decoration.
2. **You approve one frozen plan.** The spec carries objective acceptance criteria and a bounded work plan. From the moment you approve, it is hashed — change one character and the machine refuses to build.
3. **Workers build. You watch, or walk away.** Isolated sub-agents build in small passes, each inside its declared files. Your real lint, test and build commands run with timeouts and full logs — never the agent's word that they passed. Then a fresh reviewer audits the diff against the plan, physically unable to read how the build went or what the builder claimed.
4. **The machine asks. You decide.** A few times per run, one question lands on your desk: where you are, what is being decided, why it matters, what each option costs, and which one is recommended. At most four options. And if a question ever collapses to a single lawful answer, the machine says so — it never performs a fake choice.
5. **Your moves are real ones.** Send the work back with feedback (`steer`). Change the frozen plan lawfully when reality disagrees (`amend-spec`). Accept a pass and continue (`next-bolt`), close the run (`close-loop`), or discard it (`drop`) — archived and recoverable, your product files untouched unless you explicitly say otherwise.

Want to watch instead of wait? `python .prumo/prumo.py dashboard` is a live read-only page: where the run is, the question on your desk, every decision you have made so far — and a glossary of the machine's words at the bottom.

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

One run is eight stages. Three of them are human checkpoints; the machine never decides what matters:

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

The orchestrator runs one command in a loop — `python .prumo/prumo.py next --json` — and the machine answers with exactly what happens next: dispatch this worker with this prompt, run this exact command, ask the human, or stop. Workers cannot drive the machine — the commands that move it refuse them — and they never start blind: every worker prompt carries your project's core and what this run cuts toward it.

The core itself — `.prumo/core.md`, rendered from `core.json` — is yours alone. The loop refuses to start without it, workers can never edit it, and it is archived with every run.

## Install

```bash
pipx install prumo-ai          # or: pip install prumo-ai

prumo install /path/to/your-project
cd /path/to/your-project
git init && git add -A && git commit -m "start"    # the scope check needs git
```

No pip? Clone this repo and run `python install.py /path/to/your-project`. Your project gets its own copy in `.prumo/`, so everyone else needs only Python.

Then tell your agent to start. On Devin CLI/Desktop, run `/prumo`. Elsewhere, point your agent at the `AGENTS.md` protocol the installer writes into your project — same machine, same rules. The agent interviews you, proposes your lint/test/build commands for your approval, and types. You approve everything.

Python 3.10+. Linux, macOS, Windows. Standard library only, so there is nothing to vendor and nothing to break.

## The honest edges

- **The CLI is the enforcement, not a handcuff.** Anyone with a free shell can still edit files. Prumo makes skipping a rule loud, not impossible.
- **The scope check needs git**, and it diffs against real commits.
- **Prumo does not commit for you.** Committing between build passes keeps each review boundary clean; the machine warns when the tree is dirty, and the choice stays yours.
- **No migration from Prumo 1.x.** Version 2.0 is a breaking redesign of the old 16-stage machine; start a fresh workspace.

## Reference

Using Prumo needs none of it — but if you want to drive the CLI by hand, every command, exit code, configuration key, and platform integration detail lives in [docs/REFERENCE.md](docs/REFERENCE.md).

---

*Obra no prumo.* (A wall that is true.)

[MIT](LICENSE) © 2026 Melquisedeque
