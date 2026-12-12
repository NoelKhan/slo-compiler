# Roadmap

## v1 (done)

Schema, ratio and latency SLIs, workbook burn-rate alerts, generated promtool tests with
per-window-pair scenarios, mutation check, Grafana dashboard, budget policy, manifest, streamlab example.

## v2

- `slo-compiler what-if`: replay a Prometheus range query (or a CSV export) through the alert
  logic and count pages and tickets per month. This makes alert fatigue measurable before you ship.
- Grouped SLIs (`by: [route]`) with per-group alerts and tests.
- Cheaper SLO-window rule (average of the 5m ratio, as Sloth does) as an option.
- Time-slice budgeting and bool-gauge SLIs.
- Low-traffic handling: minimum-event guard and a synthetic-probe recipe.
- Wire `examples/streamlab.yaml` into streamlab's Prometheus (gameday-in-a-box).
