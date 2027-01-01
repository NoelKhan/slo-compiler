# Roadmap

## v1 (done)

Schema, ratio and latency SLIs, workbook burn-rate alerts, generated promtool tests with
per-window-pair scenarios, mutation check, Grafana dashboard, budget policy, manifest, streamlab example.

## After v1 (done)

- Optional fast page tier (`alerting.fastPage`): 15m/5m at 20x with a minimum-event guard, thresholds
  worked out in [docs/fast-page-tier.md](docs/fast-page-tier.md).
- Optional hold on the page (`alerting.pageKeepFiringFor`), so a dip at low traffic does not clear it. The
  same document works out how often that happens and what the hold costs.
- `slo-mcp`: validate, compile and test as tools for a coding agent.

## v2

- `slo-mcp`: a mutation check of any SLO's rules (`ci/mutation.sh` only knows the examples), a draft tool that
  starts from existing PromQL, and time left on the budget at the current burn.
- `slo-compiler what-if`: replay a Prometheus range query (or a CSV export) through the alert
  logic and count pages and tickets per month. This makes alert fatigue measurable before you ship.
- Grouped SLIs (`by: [route]`) with per-group alerts and tests.
- Cheaper SLO-window rule (average of the 5m ratio, as Sloth does) as an option.
- Time-slice budgeting and bool-gauge SLIs.
- Low-traffic handling for the workbook pairs: the fast tier's minimum-event guard as an option there,
  and a synthetic-probe recipe.
- Wire `examples/streamlab.yaml` into streamlab's Prometheus (gameday-in-a-box).
