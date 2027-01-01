# slo-compiler

Compile OpenSLO-style YAML into Prometheus SLO alerting that is **tested before it ships**:

- recording rules for the error ratio over 5m, 30m, 1h, 2h, 6h, 1d, 3d and the SLO window
- multi-window, multi-burn-rate alerts (Google SRE workbook, chapter 5): one page alert, one ticket alert
- a `promtool test rules` file per SLO, with synthetic traffic built from _your_ selectors
- a Grafana error-budget dashboard (JSON) and an error-budget policy page (markdown)
- a `manifest.json` describing everything, for other tools (gameday-in-a-box reads it)

A typo in a selector, a wrong threshold or a swapped window makes the generated tests fail, so
a broken alert fails CI instead of failing silently at 3 a.m.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/slo-compiler validate examples/streamlab.yaml
.venv/bin/slo-compiler compile examples/streamlab.yaml -o out
.venv/bin/slo-compiler test out        # promtool check rules + promtool test rules
```

`test` finds promtool on `PATH`, in `$PROMTOOL`, or in a parent `.local-ci/tools/bin/`.
You can also run it from Docker:
`docker run --rm -v "$PWD/out:/out" -w /out/tests --entrypoint promtool prom/prometheus test rules *.test.yml`.

## An SLO file

```yaml
apiVersion: openslo/v1
kind: SLO
metadata:
  name: streamlab-api-availability
  labels: { team: streamlab }
spec:
  service: streamlab-api
  timeWindow: [{ duration: 30d, isRolling: true }]
  objectives: [{ target: 0.999 }]
  indicator:
    ratioMetric:
      bad: http_requests_total{job="streamlab-api",status=~"5.."}
      total: http_requests_total{job="streamlab-api"}
  alerting: { pageFor: 2m, ticketFor: 15m, runbookUrl: https://example.com/runbook }
```

Indicators:

- `ratioMetric`: `bad` or `good`, plus `total`. Each is a counter series selector; the compiler
  wraps it in `sum(rate(...[window]))`.
- `latencyMetric`: `histogram` (base name), optional `selector`, and `threshold` in seconds,
  which must be one of the histogram's bucket bounds. Good events are
  `<histogram>_bucket{le="<threshold>"}` and total is `<histogram>_count`.

Several SLOs can share a file as YAML documents separated by `---`. See
[examples/streamlab.yaml](examples/streamlab.yaml), which covers the streamlab API.

## The alerts

| Alert                      | Severity | Long window | Short window | Burn rate | Budget spent (30d) |
| -------------------------- | -------- | ----------- | ------------ | --------- | ------------------ |
| `SLOErrorBudgetBurnPage`   | page     | 1h          | 5m           | 14.4x     | 2%                 |
| `SLOErrorBudgetBurnPage`   | page     | 6h          | 30m          | 6x        | 5%                 |
| `SLOErrorBudgetBurnTicket` | ticket   | 1d          | 2h           | 3x        | 10%                |
| `SLOErrorBudgetBurnTicket` | ticket   | 3d          | 6h           | 1x        | 10%                |

Both windows of a pair must be over `burn rate x (1 - objective)`. The long window keeps alerts
precise, and the short window makes them stop soon after the service recovers.
[docs/burn-rate-maths.md](docs/burn-rate-maths.md) works out when each pair fires and clears for
a given error ratio, and the smallest error ratio that can page.

### Optional: a faster page

With one event in three failing on a 99% objective, the 1h window takes about 28 minutes to page.
Where that is too slow, an SLO can add a third page pair:

```yaml
alerting:
  fastPage: { longWindow: 15m, shortWindow: 5m, burnRate: 20, minBadEvents: 10 } # the defaults
```

That fault then pages in about 11 minutes. The tier needs at least 10 bad events in the window, so a
few failures at low traffic don't page. It is off by default.
[docs/fast-page-tier.md](docs/fast-page-tier.md) shows how the thresholds were chosen, what they cost
in false pages, and when not to use it. [examples/fast-page.yaml](examples/fast-page.yaml) is a full
example.

### Optional: a page that stays on through dips

At low traffic a steady fault can dip under the threshold by chance, so the page clears and fires again.
`alerting.pageKeepFiringFor: 5m` holds the page until its condition has been false for 5 minutes, using
Prometheus's `keep_firing_for` (2.42 or later). Every page then clears 5 minutes later after a real
recovery. It is off by default. The [design note](docs/fast-page-tier.md#holding-the-page-through-a-dip)
has the simulated flap rates and the cost, and [examples/held-page.yaml](examples/held-page.yaml) uses it.

## What the generated tests prove

Each SLO gets six promtool scenarios. All use synthetic counters whose labels the compiler solves
from your selectors:

1. **Healthy**: errors at 0.5x the budget for 6h. Nothing fires.
2. **Full outage** after 1h healthy pages within 5 minutes (at 99.9%; the test name shows the
   bound for other objectives).
3. **20x burn** pages through the 1h/5m pair, and clears 6 minutes after recovery (the short window).
4. **8x burn** is below 14.4x, so only the 6h/30m pair can page. It pages after about 4.4h.
5. **4x burn after 3 days of history** opens a ticket through the 3d/6h pair and never pages.
6. **4x burn after a traffic drop** opens a ticket through the 1d/2h pair and clears after recovery.

Scenario 6 exists because, with steady traffic, a 1d ratio above 3x means the 3d ratio is above
1x, so the 1d/2h pair can't fire on its own. Two busy days followed by a quiet bad day separate them.

An SLO with `fastPage` gets three more: a burn that only the fast pair can catch that soon, and a
low-traffic burst just under and at the minimum-event guard. Scenario 3 then burns at 17.2x, to stay
under the fast pair. With `pageKeepFiringFor`, the scenarios where a page clears also check the
hold, to within about two minutes.

`ci/mutation.sh` checks the tests themselves. It breaks the generated rules in 21 ways (thresholds,
windows, the error selector, `for`, the guard, the hold) and fails if any break survives.

## Use it from a coding agent (MCP)

`slo-mcp` gives an agent the compiler as three tools, over [MCP](https://modelcontextprotocol.io) on stdio:

| Tool           | What it does                                                                                   |
| -------------- | ---------------------------------------------------------------------------------------------- |
| `validate_slo` | checks an SLO file and says what is wrong with it                                              |
| `compile_slo`  | writes the rules, tests, dashboard and policy, and returns each alert's windows and thresholds |
| `test_alerts`  | runs promtool on the compiled rules and returns what it printed, per SLO                       |

It needs Python 3.11 or later, and promtool for `test_alerts`:

```bash
pip install 'slo-compiler[mcp] @ git+https://github.com/NoelKhan/slo-compiler'
claude mcp add slo -- slo-mcp --root "$PWD"     # Claude Code; other clients take the same command
```

With Intel Python on a Mac, put `PIP_ONLY_BINARY=cryptography` in front of `pip`: the newest release of that
dependency has no ready-made build there.

The tools read and write only under `--root`, apart from temporary copies that they delete. `compile_slo` only
replaces files listed in the folder's own `manifest.json`, so use one output folder per SLO file.

`test_alerts` makes its tests from the SLO file on every call, so an agent can't get a broken alert through by
editing the generated tests. Edited rules are never `ok`, even if they pass: the tests can't notice every edit,
such as an extra alert. `matches_slo` says which SLO was edited, and the fix is to change the SLO file and recompile.

The agent still chooses the objective and the selectors. The tests use made-up traffic, so they can't tell
it that a metric name doesn't exist in your Prometheus.

## Output layout

```
out/
  manifest.json                       # contract v1, see docs/output-contract.md
  rules/<slo>.rules.yml               # recording rules + alerts (load into Prometheus)
  tests/<slo>.test.yml                # promtool unit tests (rule_files: ../rules/<slo>.rules.yml)
  dashboards/<slo>.json               # Grafana dashboard (datasource picked by a variable)
  docs/<slo>.budget-policy.md         # objective, alert table, budget policy
```

Metric, alert and label names are a stable contract. See [docs/output-contract.md](docs/output-contract.md).

## How it compares with Sloth and Pyrra

[Sloth](https://github.com/slok/sloth) and [Pyrra](https://github.com/pyrra-dev/pyrra) are mature
and widely used. If you want a Kubernetes operator or a web UI, use them. slo-compiler is a small
CLI with one different focus:

|                                        | slo-compiler              | Sloth                        | Pyrra                               |
| -------------------------------------- | ------------------------- | ---------------------------- | ----------------------------------- |
| Input                                  | OpenSLO-style YAML subset | Sloth spec, OpenSLO, K8s CRD | K8s CRD / config files              |
| Recording rules + MWMBR alerts         | yes                       | yes                          | yes                                 |
| Runs as                                | CLI                       | CLI, K8s controller          | K8s operator / filesystem mode + UI |
| Generated promtool tests for every SLO | **yes**                   | no                           | no                                  |
| Mutation check of the tests            | **yes**                   | no                           | no                                  |
| Dashboard                              | generated JSON per SLO    | shared Grafana dashboards    | built-in web UI                     |
| Budget policy document                 | **generated**             | no                           | no                                  |
| Plugins, SLI templates, many SLI kinds | no                        | yes                          | some (bool gauge, latency)          |
| What-if replay against history         | planned (ROADMAP)         | no                           | no                                  |

The differences that matter: every output ships with tests, and the tests are checked by mutation.

## Architecture

```
schema.py    pydantic models (OpenSLO v1 subset), validation
selector.py  PromQL selector parser + label solver for synthetic series
rules.py     workbook window table, SLI expressions, recording rules, alerts
testgen.py   promtool test scenarios
dashboard.py Grafana JSON;  policy.py budget policy markdown
compiler.py  file loading, output layout, manifest;  cli.py  validate / compile / test
mcp_server.py  the same three steps as tools for a coding agent
```

## Honest limits

- One objective and one rolling window per SLO. Only `Occurrences` budgeting (no time slices).
- SLIs are aggregated to a single series (`sum` without `by`). There are no per-route SLOs yet.
- Objectives must be at least 95%. Below that, a 14.4x burn means over 100% errors and the page can't fire.
- With no traffic the ratio is `NaN` and nothing fires. Low-traffic services need a
  synthetic probe or a longer window. This is a known weakness of ratio burn-rate alerts. Only the
  fast page tier has a minimum-event guard.
- The latency threshold must equal a bucket bound. Prometheus 3 writes `le="1.0"` for 1, and the
  compiler does the same.
- The selector solver handles common regexes (`5..`, alternations, character classes). If it
  can't build a matching series, it stops with a clear error.
- The SLO-window rule is a plain `rate(...[30d])`. That can be heavy on large Prometheus
  servers. Sloth's sum-over-5m approach is on the roadmap.

## CI

`ci/run.sh` runs preflight, static (ruff, shellcheck), unit (pytest, golden files), promtool and
mutation. `ci/run.sh --fast` skips mutation. The promtool stages skip cleanly when promtool is
missing. Regenerate the golden files with `UPDATE_GOLDEN=1 .venv/bin/python -m pytest`.

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md), the
[code of conduct](CODE_OF_CONDUCT.md) and [ROADMAP.md](ROADMAP.md).

## Licence

MIT. See [LICENSE](LICENSE).
