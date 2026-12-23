# Output contract (v1)

Other tools (gameday-in-a-box first) depend on these names. A breaking change bumps
`contract` in `manifest.json` and is called out in the changelog.

## Recorded series

All carry the labels `slo`, `service`, plus any `metadata.labels` from the SLO file.

| Series                             | Meaning                                                                                    |
| ---------------------------------- | ------------------------------------------------------------------------------------------ |
| `slo:sli_error:ratio_rate<w>`      | error ratio (0..1) over `<w>` in 5m, 30m, 1h, 2h, 6h, 1d, 3d and the SLO window (e.g. 30d) |
| `slo:objective:ratio`              | the objective, e.g. 0.999                                                                  |
| `slo:error_budget:ratio`           | 1 - objective                                                                              |
| `slo:error_budget_remaining:ratio` | 1 - (window error ratio / budget); below 0 means the budget is spent                       |

With `alerting.fastPage` set there are two more, named after its long window (15m by default):

| Series                           | Meaning                                                |
| -------------------------------- | ------------------------------------------------------ |
| `slo:sli_error:ratio_rate15m`    | error ratio over the fast tier's long window           |
| `slo:sli_bad_events:increase15m` | bad events in that window, as a count (the page guard) |

Burn rate = `slo:sli_error:ratio_rate<w> / slo:error_budget:ratio`.

## Alerts

| Alert                      | Labels                                                 | Fires on                              |
| -------------------------- | ------------------------------------------------------ | ------------------------------------- |
| `SLOErrorBudgetBurnPage`   | `severity="page"`, `slo`, `service`, metadata labels   | 1h and 5m > 14.4x, or 6h and 30m > 6x |
| `SLOErrorBudgetBurnTicket` | `severity="ticket"`, `slo`, `service`, metadata labels | 1d and 2h > 3x, or 3d and 6h > 1x     |

With `alerting.fastPage`, `SLOErrorBudgetBurnPage` also fires on 15m and 5m > 20x with at least 10 bad
events in the 15m (all four numbers are settings). Its name and labels stay the same.

With `alerting.pageKeepFiringFor`, the page also carries `keep_firing_for` (Prometheus 2.42 or later).
A tool that rescales the rules' windows and `for` has to rescale this field too.

Annotations: `summary`, `description`, and `runbook_url` when set. Annotations are static
text (no `$value`), so promtool tests can match them exactly.

Rule groups are named `slo-compiler:<slo>:sli`, `slo-compiler:<slo>:meta` and `slo-compiler:<slo>:alerts`.

## Files

`compile` writes `manifest.json`, `rules/<slo>.rules.yml`, `tests/<slo>.test.yml`,
`dashboards/<slo>.json` and `docs/<slo>.budget-policy.md`. `manifest.json` lists each SLO with
its objective, window, budget, SLI type, recorded series, alerts (windows, burn rates,
thresholds, `min_bad_events` on a guarded pair, and `keep_firing_for` on a held page), `full_outage_page_within_minutes` and file paths.

## CLI

`slo-compiler validate FILE...` exits 0 or 1. `compile FILE... -o DIR [--clean]` exits 0, or 1
on invalid input. `test DIR [--promtool PATH]` exits with promtool's status, or 2 if promtool is
missing.
