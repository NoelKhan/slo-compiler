# Burn-rate maths: when the compiled alerts fire and clear

This page works through the numbers behind the rules in `src/slo_compiler/rules.py`, so you can
predict what an SLO will page on before you ship it. The worked examples use streamlab's
availability SLO: 99.9% over a rolling 30 days, `pageFor: 2m`, `ticketFor: 15m`.

## Terms

- **Error budget** `b = 1 - objective`. At 99.9%, `b = 0.001`: one request in a thousand may fail.
- **Error ratio** over a window `w` is what `slo:sli_error:ratio_rate<w>` records.
- **Burn rate** = error ratio / `b`. A burn rate of 1 spends exactly the whole budget in the SLO
  window. A burn rate of 14.4 spends a 30-day budget in 30 / 14.4 = 2.08 days.

## The four window pairs

A pair fires when **both** its long and short window are over `factor x b`. For 99.9%:

| severity | long / short | factor | error-ratio threshold | budget spent when the long window fires |
| -------- | ------------ | ------ | --------------------- | --------------------------------------- |
| page     | 1h / 5m      | 14.4   | 1.44%                 | 14.4 x 1h / 30d = 2%                    |
| page     | 6h / 30m     | 6      | 0.6%                  | 6 x 6h / 30d = 5%                       |
| ticket   | 1d / 2h      | 3      | 0.3%                  | 3 x 1d / 30d = 10%                      |
| ticket   | 3d / 6h      | 1      | 0.1%                  | 1 x 3d / 30d = 10%                      |

The threshold column is exactly the number in the compiled `expr` (`> 0.0144`, `> 0.006`, ...).
The last column is `BurnWindow.budget_consumed()` and appears in each alert's `description`.

An SLO can add a third, faster page pair: see [fast-page-tier.md](fast-page-tier.md).

## When a pair fires

Take steady traffic, a clean history, and an error ratio that jumps from 0 to `e` at time 0.
After `t` minutes (with `t` shorter than the window) the long window's ratio is `e x t / W_long`.
It crosses `factor x b` at

```
t_fire = factor x b x W_long / e        (only if e > factor x b; otherwise never)
```

The short window crosses earlier by the ratio of the windows, so the long window decides. Then
the rule's `for` adds its own time (2 minutes for the page, 15 for the ticket), plus one or two
scrape and evaluation intervals.

Time until the long window fires, for 99.9% / 30d (`for` not included):

| error ratio `e` | burn rate | page 1h/5m | page 6h/30m | ticket 1d/2h | ticket 3d/6h | budget gone in |
| --------------- | --------- | ---------- | ----------- | ------------ | ------------ | -------------- |
| 100%            | 1000x     | 52 s       | 2.2 min     | 4.3 min      | 4.3 min      | 43.2 min       |
| 10%             | 100x      | 8.6 min    | 21.6 min    | 43.2 min     | 43.2 min     | 7.2 h          |
| 2%              | 20x       | 43.2 min   | 108 min     | 3.6 h        | 3.6 h        | 36 h           |
| 1%              | 10x       | never      | 3.6 h       | 7.2 h        | 7.2 h        | 3.0 d          |
| 0.5%            | 5x        | never      | never       | 14.4 h       | 14.4 h       | 6.0 d          |
| 0.2%            | 2x        | never      | never       | never        | 36 h         | 15 d           |

How to read it:

- **A full outage pages in about 3 minutes**: 52 s for the 1h window, then `for: 2m`. The
  generated "full outage" test asserts it pages within 5 minutes.
- **Every page arrives with plenty of budget left.** At 2% errors the budget lasts 36 hours and
  the page comes after 43 minutes. That margin is the point: the page is early enough to act on.
- **The smallest error ratio that can page is 0.6%** (6 x b). Anything below that only ever opens
  a ticket, and below 0.1% nothing fires at all, by design: it is within budget.
- **The two ticket pairs give the same time from a clean start** (`3 x 1d = 1 x 3d`). That is
  why the generated tests need a traffic drop to show the 1d/2h pair firing on its own
  (README, scenario 6).
- The generated tests line up with the table: a 20x burn pages through the 1h/5m pair (43 min
  from a clean start), and an 8x burn after healthy history pages through 6h/30m after about
  4.4 hours (6 x b x 6h / 8b = 4.5 h from a clean start; the half-budget history makes it a
  little earlier).

## When an alert clears

After a fault that lasted longer than the short window, the short window's ratio falls to the
threshold after `W_short x (1 - factor x b / e)`, which is almost the whole short window when
`e` is large. A pair stops firing as soon as its short window does; the long window can stay
high for hours and doesn't matter.

The page alert clears only when **both** page pairs are quiet. If the fault lasted long enough
to trip the 6h/30m pair too (2.2 minutes at a full outage), the page keeps firing for about
**30 minutes after the fix**. That is not a bug, but on-call should expect it, and a drill
budget for "clears within N" has to allow for it. gameday-in-a-box measured exactly this
(see its README, `dependency-5xx`).

With `alerting.pageKeepFiringFor` set, add the hold to every time in this section: 5m makes that about
35 minutes ([why you might want it](fast-page-tier.md#holding-the-page-through-a-dip)).

## Limits of the model

- **Traffic is assumed steady.** The ratios are `rate(bad) / rate(total)`, so a night-time dip
  makes a few failures count for more, and a spike dilutes them. Scenario 6 in the generated
  tests relies on this.
- **Low traffic breaks it.** With 10 requests in the 5-minute window, one failure is a 10%
  error ratio, which passes 14.4 x 0.1% on its own. With no requests the ratio is `NaN` and
  nothing fires. Use a longer window or a synthetic probe. Only the optional
  [fast page tier](fast-page-tier.md) has a minimum-event guard; the workbook pairs do not.
- **No traffic because the service is down** also gives `NaN`. Pair every SLO alert with a
  target-health alert (`up == 0`, or a crash-loop rule like gameday-in-a-box's).
- **Objectives below 93.06% can't page through the 1h/5m pair**, because 14.4 x b would be
  above 100% errors. The schema requires at least 95%.
- Prometheus' `rate()` extrapolates to the window edges, so measured times can differ from the
  formula by a scrape interval or two.
