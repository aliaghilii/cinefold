# Contributing to CineFold

Thanks for your interest. CineFold is a small, focused Windows desktop app;
please keep changes small and well tested.

## Development setup

```bash
git clone https://github.com/aliaghilii/cinefold.git
cd cinefold
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

## Running tests and checks

```bash
pytest
ruff check .
ruff format --check .
```

Tests must not touch the network. Mock TMDb (see `tests/conftest.py`).

## Architecture rules

* `src/cinefold/core/` must not import any UI toolkit.
* A scan never writes to the filesystem.
* Apply only runs after explicit confirmation and never overwrites.
* Undo must restore files and remove empty folders and icon metadata.

## Licenses

Runtime dependencies are restricted to MIT, BSD, Apache-2.0, MIT-CMU, CC0-1.0,
MPL-2.0 and LGPL-3.0 (guessit only, used unmodified). See
`THIRD_PARTY_NOTICES.md`. The test `tests/test_licenses.py` enforces this.

## Pull requests

Use conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
Open a PR against `main`; CI must pass.
```

Issue/PR templates.<|end|><|start|>start to=run_terminal_command<|channel|>analysis <|constrain|>xml<|message|><rfl:parameter name="command">
mkdir -p "/c/Users/Ali Aghili/Desktop/Working/.github/ISSUE_TEMPLATE" && cat > "/c/Users/Ali Aghili/Desktop/Working/.github/ISSUE_TEMPLATE/bug_report.md" <<'EOF'
---
name: Bug report
about: Report a problem
---

**What happened?**

**Steps to reproduce**

**Expected behavior**

**Environment**
- Windows version:
- CineFold version:
EOF
cat > "/c/Users/Ali Aghili/Desktop/Working/.github/PULL_REQUEST_TEMPLATE.md" <<'EOF'
## Summary

## Changes

## Test plan
- [ ] `pytest` passes
- [ ] `ruff check .` passes
EOF
echo done