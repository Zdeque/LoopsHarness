# AGENTS.md — LoopsHarness repository

This is the **harness repository** (`LoopsHarness`), not a target project. It builds and tests the LOOPS tooling itself.

## Layout

- `core/loops.py` — the state machine, gates, and CLI (standard library only).
- `core/config.schema.json` — JSON Schema for per-project `.loops/config.json`.
- `install.py` — installer that copies LOOPS into a target repo (standard library only).
- `plugins/web_visual.py` — optional Playwright plugin (Playwright imported lazily).
- `templates/` — pristine artifact and protocol templates the installer copies from.
- `tests/test_loops_flow.py` — unittest suite (standard library only).

## Stdlib-only rule

`core/loops.py` and `install.py` MUST import only Python standard-library modules. Do not add third-party imports to either file. `plugins/web_visual.py` may import Playwright, but only lazily inside a function, so the plugin remains importable without Playwright installed.

## Running the tests

```bash
python -m unittest discover -s tests -v
```

All tests must pass. They use only `unittest`, `tempfile`, `subprocess`, `json`, `os`, `sys`, `pathlib`, `shutil`.

## Install smoke test

```bash
rm -rf /tmp/smoke-repo
python install.py /tmp/smoke-repo --mkdir
python /tmp/smoke-repo/.loops/loops.py next
python /tmp/smoke-repo/.loops/loops.py status
```

The first line of `next` must be exactly:

```
WAIT_HUMAN: Fill .loops/artifacts/00_seed.md and run 'seed'
```

Re-running the installer on the same target is idempotent: state and artifacts are untouched, and an existing `AGENTS.md` is preserved without `--force`.

## Verifying the stdlib-only rule

```bash
python -c "
import ast, sys
bad = []
for f in ['core/loops.py', 'install.py']:
    tree = ast.parse(open(f).read(), f)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for n in node.names:
                bad.append((f, n.name.split('.')[0]))
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module:
                bad.append((f, node.module.split('.')[0]))
bad = [(f, m) for f, m in bad if m not in sys.stdlib_module_names]
for f, m in bad:
    print(f'{f}: {m}')
"
```

That should print nothing (no non-stdlib top-level imports).
