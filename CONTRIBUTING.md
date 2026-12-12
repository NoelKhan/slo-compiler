# Contributing to slo-compiler

Issues and pull requests are welcome. This project is developed inside a larger monorepo
(Self-made), and accepted pull requests are applied there and synced out, so your commit may
land with a different hash.

## Setup and checks

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
ci/run.sh --fast      # ruff, pytest (golden files), promtool tests on the example
ci/run.sh             # + mutation check (needs promtool)
```

If you change generated output on purpose, regenerate the golden files with
`UPDATE_GOLDEN=1 .venv/bin/python -m pytest` and review the diff. Changing metric, alert or label
names breaks [docs/output-contract.md](docs/output-contract.md), so discuss it in an issue first.
