# The fast page tier: why 15m/5m at 20x, with at least 10 bad events

`alerting.fastPage` adds a third window pair to the page alert. It is off by default, and without it
the compiled output does not change by a byte. This page works out its thresholds.
[fast_page_numbers.py](fast_page_numbers.py) computes the marked tables, and a unit test fails if
they go stale.

```yaml
alerting:
  pageFor: 2m
  fastPage: # every field is optional; these are the defaults
    longWindow: 15m
    shortWindow: 5m
    burnRate: 20
    minBadEvents: 10
```

The page then fires on `(15m > 20x and 5m > 20x and bad events in 15m >= 10)`, or on either workbook
pair as before. It is the same alert with the same labels and `for`.

## The problem it solves

A 1h window at 14.4x on a 99% objective needs 14.4% of an hour's events to be bad. If one event in
three is bad, that takes 26 minutes, plus `for: 2m`. For most services that is a fair price for few
false pages. It is a poor one when the failure reaches users directly, nothing retries it, and no
other alert can see it.

All numbers below are for a 99% objective over 30 days and steady traffic with a clean history.
Burn rates scale with the budget, so for another objective, scale the cut rates by its budget:
20x burn is 20% bad at 99% and 2% bad at 99.9%.

## Which window and burn rate

<!-- numbers:candidates -->

| long window, burn | cut rate needed | 1 in 3 cut, crosses after | total break tolerated in the window | budget at the threshold |
| ----------------- | --------------- | ------------------------- | ----------------------------------- | ----------------------- |
| 10m at 20x        | 20.0%           | 6.0 min                   | 2.0 min                             | 0.46%                   |
| 15m at 14.4x      | 14.4%           | 6.5 min                   | 2.2 min                             | 0.50%                   |
| 15m at 20x        | 20.0%           | 9.0 min                   | 3.0 min                             | 0.69%                   |
| 15m at 28.8x      | 28.8%           | 13.0 min                  | 4.3 min                             | 1.00%                   |
| 30m at 14.4x      | 14.4%           | 13.0 min                  | 4.3 min                             | 1.00%                   |

<!-- /numbers -->

Three rules picked 15m at 20x:

1. **A clear step up from the 1h pair.** Spend at most half of its 2% budget at the threshold (the
   schema enforces this), and use a higher burn rate, so the workbook pair still has a job.
2. **One in three bad must be well over the threshold.** At 28.8x the threshold is 28.8%, so a 33%
   fault sits close enough for sampling noise to hide it.
3. **A restart must not page.** The fourth column is how much total failure the window absorbs.
   A crash and a model reload cost about a minute, and two in a quarter of an hour should still be
   quiet, which rules out 2.0 and 2.2 minutes.

The short window is the workbook's 5m. The usual 1/12 of the long window would be about 1m, too few
samples for `rate()` at a 30 s or 60 s scrape.

## How long until it pages

Times include `for: 2m` but no scrape or evaluation delay.

<!-- numbers:detection -->

| streams cut | workbook pairs | 15m/5m tier | page now after | budget spent before | budget spent now |
| ----------- | -------------- | ----------- | -------------- | ------------------- | ---------------- |
| 10%         | 218.0 min      | never       | 218.0 min      | 5.0%                | 5.0%             |
| 20%         | 45.2 min       | never       | 45.2 min       | 2.1%                | 2.1%             |
| 33%         | 27.9 min       | 11.0 min    | 11.0 min       | 2.2%                | 0.8%             |
| 43%         | 22.1 min       | 9.0 min     | 9.0 min        | 2.2%                | 0.9%             |
| 100%        | 10.6 min       | 5.0 min     | 5.0 min        | 2.5%                | 1.2%             |

<!-- /numbers -->

The tier does nothing at 20% cut and below; that is still the workbook pairs' job. A real 20% fault
sits on the threshold, so chance decides which pair catches it.

promtool agrees. This is the first one-minute evaluation at which the compiled rules fire, at one
request per second (`fast_page_numbers.py --promtool PROMTOOL RULES_DIR`). It can be one evaluation
late either way, because promtool runs rule groups in no fixed order:

| streams cut | page fires after |
| ----------- | ---------------- |
| 10%         | 219 min          |
| 20%         | 46 min           |
| 33%         | 11 min           |
| 43%         | 9 min            |
| 100%        | 6 min            |

## False pages, and why there is a guard

These are upper bounds on false pages **a month** for a healthy service. They treat each 30 s
evaluation as a separate chance to page, ignore `for: 2m` and ignore the 5m window, so the real
numbers are lower.

<!-- numbers:traffic -->

| traffic | requests in 15m | 0.5% cut, no guard | 0.5% cut, guard 10 | 1% cut, no guard | 1% cut, guard 10 |
| ------- | --------------- | ------------------ | ------------------ | ---------------- | ---------------- |
| 0.003/s | 3               | 833                | < 1e-12            | 1666             | < 1e-12          |
| 0.01/s  | 9               | 110                | < 1e-12            | 276              | < 1e-12          |
| 0.03/s  | 27              | 0.03               | 4.2e-11            | 0.34             | 3.8e-08          |
| 0.1/s   | 90              | < 1e-12            | < 1e-12            | 5.7e-11          | 5.5e-11          |
| 1/s     | 900             | < 1e-12            | < 1e-12            | < 1e-12          | < 1e-12          |
| 10/s    | 9000            | < 1e-12            | < 1e-12            | < 1e-12          | < 1e-12          |

<!-- /numbers -->

At 0.1 requests a second or more, chance alone never gets near 20% bad, guard or no guard. Below
that it does: with nine requests in the window, two bad ones are 22%. The guard is for that case.

Its size comes from the worst traffic level for each value:

<!-- numbers:guard -->

| minimum bad events | 1% cut (1x burn) | 2% cut (2x burn) | worst traffic at 2% |
| ------------------ | ---------------- | ---------------- | ------------------- |
| 1                  | 1678             | 3367             | 0.0035/s            |
| 3                  | 11               | 85               | 0.014/s             |
| 5                  | 0.1              | 3                | 0.025/s             |
| 7                  | 1.1e-03          | 0.12             | 0.035/s             |
| 8                  | 1.1e-04          | 0.024            | 0.04/s              |
| 9                  | 1.2e-05          | 4.8e-03          | 0.045/s             |
| 10                 | 1.3e-06          | 9.9e-04          | 0.05/s              |
| 12                 | 1.5e-08          | 4.4e-05          | 0.063/s             |

<!-- /numbers -->

The target is less than one false page in ten years (8.3e-03 a month) at **any** traffic level, even
at 2x burn, which should open a ticket and not page. Nine is the smallest guard that meets it. Ten
leaves room for `increase()`, which extrapolates to the window's edges and can read up to about 7%
high at a 60 s scrape.

**What the guard costs:** nothing at 0.056 requests a second or more, because by the time 20% of the
15m is bad, ten events already are. Below that the tier waits for the tenth bad event. Below
`10 / (900 s x bad share)` requests a second (0.033 at one in three) it never fires, and the
workbook pairs page as before.

## Holding the page through a dip

The page clears as soon as its condition does. With few requests in the 5m window, chance alone takes a
steady fault back to 20% now and then: the page clears, `for` runs again, and someone gets a second page
for the same fault. `alerting.pageKeepFiringFor` sets Prometheus's `keep_firing_for` (2.42 or later) on
the page. It then clears only after its condition has been false for that long.

```yaml
alerting:
  pageKeepFiringFor: 5m # off by default; 1m to 1h
```

This is how often the page clears at least once during a one-hour fault that never stops. Each cell is
200 simulated faults with random arrivals and random cuts, on the tier and both workbook pairs together,
so read it as within about 7 points either way:

<!-- numbers:hold -->

| traffic | requests in 5m | streams cut | no hold | 2m hold | 5m hold | 10m hold |
| ------- | -------------- | ----------- | ------- | ------- | ------- | -------- |
| 0.05/s  | 15             | 22%         | 94%     | 81%     | 56%     | 28%      |
| 0.05/s  | 15             | 25%         | 96%     | 80%     | 52%     | 18%      |
| 0.05/s  | 15             | 30%         | 94%     | 60%     | 22%     | 7%       |
| 0.05/s  | 15             | 40%         | 65%     | 16%     | 2%      | 0%       |
| 0.1/s   | 30             | 22%         | 97%     | 76%     | 43%     | 14%      |
| 0.1/s   | 30             | 25%         | 94%     | 67%     | 34%     | 10%      |
| 0.1/s   | 30             | 30%         | 84%     | 36%     | 4%      | 0%       |
| 0.1/s   | 30             | 40%         | 16%     | 3%      | 0%      | 0%       |
| 0.3/s   | 90             | 22%         | 94%     | 75%     | 38%     | 13%      |
| 0.3/s   | 90             | 25%         | 80%     | 34%     | 7%      | 1%       |
| 0.3/s   | 90             | 30%         | 22%     | 2%      | 0%      | 0%       |
| 0.3/s   | 90             | 40%         | 0%      | 0%      | 0%      | 0%       |
| 1/s     | 300            | 22%         | 90%     | 55%     | 18%     | 4%       |
| 1/s     | 300            | 25%         | 26%     | 8%      | 0%      | 0%       |
| 1/s     | 300            | 30%         | 0%      | 0%      | 0%      | 0%       |
| 1/s     | 300            | 40%         | 0%      | 0%      | 0%      | 0%       |

<!-- /numbers -->

And this is what it costs, as the median time from a complete fix to a cleared page, at one request a second:

<!-- numbers:recovery -->

| fault lasted | streams cut | no hold  | 2m hold  | 5m hold  | 10m hold |
| ------------ | ----------- | -------- | -------- | -------- | -------- |
| 20 min       | 30%         | 2.0 min  | 4.0 min  | 7.0 min  | 12.0 min |
| 20 min       | 50%         | 3.5 min  | 5.5 min  | 8.5 min  | 13.5 min |
| 20 min       | 100%        | 4.5 min  | 6.5 min  | 9.5 min  | 14.5 min |
| 60 min       | 30%         | 3.0 min  | 5.0 min  | 8.0 min  | 13.0 min |
| 60 min       | 50%         | 27.0 min | 29.0 min | 32.0 min | 37.0 min |
| 60 min       | 100%        | 28.5 min | 30.5 min | 33.5 min | 38.5 min |

<!-- /numbers -->

After an hour at half or more cut, the 6h/30m pair is firing too, and that pair takes most of the time.

**5m is the length to start with.** It equals the short window, so by the time the page clears, that
window holds nothing from before the dip. Two minutes leaves a lot of flapping in place at low
traffic. 10m helps mostly at 20% to 25% cut, for twice the wait.

- **The cost is always paid.** Every page clears that much later, however short the fault was. It does
  not change when a page first fires, and tickets are not held.
- **It does not fix a fault on the threshold.** At 22% cut the ratio is really below 20% much of the time,
  and even a 10m hold clears early in some of those faults.
- **It is not worth it on a busy service with clear-cut faults.** At 1 request a second and 30% cut the
  page never flapped in the simulation, so the hold only adds the wait.
- **A page that is still on is not proof the fault is.** During the hold the condition is already false;
  look at the ratio before acting on a page you are late to.

## What these numbers do not cover

- **Failures that come in groups.** The table assumes each event fails on its own. One crash that
  cuts every open stream is the opposite. The guard does not stop that at high traffic; the
  3 minutes of total failure in the candidates table does.
- **One client in a retry loop.** Ten failures from one broken client at low traffic will page.
- **Flapping at low traffic.** The guard covers the long window only. With few requests in the 5m window,
  a cut rate not far above 20% dips to 20% by chance and the page clears for a moment. An llm-gameday
  drill at 1/20 scale saw it with about 30% cut and about 10 requests in the short window: fired at 60 s,
  cleared at 65 s, back at 85 s. With 44% cut the page stayed on, in one run with
  almost regular cuts. Don't read one clear as recovery. `pageKeepFiringFor` (above) hides most such dips.
- **Counters that start at their first failure.** `increase()` cannot see events from before the first
  scrape of a new series. Export the bad-event counter at zero, or the first failures after a restart are
  not counted.
- **Uneven traffic.** See the limits in [burn-rate-maths.md](burn-rate-maths.md).
- **More pages.** A total outage of about 6 minutes that recovers alone now pages; before, it took 11. Turn the
  tier on for SLOs where someone would want that page, not for all of them.
