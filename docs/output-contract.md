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

Burn rate = `slo:sli_error:ratio_rate<w> / slo:error_budget:ratio`.

## Alerts

| Alert                      | Labels                                                 | Fires on                              |
| -------------------------- | ------------------------------------------------------ | ------------------------------------- |
| `SLOErrorBudgetBurnPage`   | `severity="page"`, `slo`, `service`, metadata labels   | 1h and 5m > 14.4x, or 6h and 30m > 6x |
| `SLOErrorBudgetBurnTicket` | `severity="ticket"`, `slo`, `service`, metadata labels | 1d and 2h > 3x, or 3d and 6h > 1x     |

Annotations: `summary`, `description`, and `runbook_url` when set. Annotations are static
text (no `$value`), so promtool tests can match them exactly.

Rule groups are named `slo-compiler:<slo>:sli`, `slo-compiler:<slo>:meta` and `slo-compiler:<slo>:alerts`.

## Files

`compile` writes `manifest.json`, `rules/<slo>.rules.yml`, `tests/<slo>.test.yml`,
`dashboards/<slo>.json` and `docs/<slo>.budget-policy.md`. `manifest.json` lists each SLO with
its objective, window, budget, SLI type, recorded series, alerts (windows, burn rates,
thresholds), `full_outage_page_within_minutes` and file paths.

## CLI

`slo-compiler validate FILE...` exits 0 or 1. `compile FILE... -o DIR [--clean]` exits 0, or 1
on invalid input. `test DIR [--promtool PATH]` exits with promtool's status, or 2 if promtool is
missing.
