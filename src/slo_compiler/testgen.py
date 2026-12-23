"""Generate `promtool test rules` files that prove each SLO's alerts behave.

Six scenarios per SLO, all built from synthetic counters that match the SLO's own
selectors (so a typo in a selector fails the tests too):

* healthy   - errors at 0.5x the budget for 6h: no page, no ticket.
* fast burn - 1h healthy, then a full outage: pages within max(5m, detection time).
* one scenario per window pair, shaped so only that pair can fire (20x, 8x, 4x burn and a
  4x burn after a traffic drop), so a wrong threshold, window or selector in any pair fails.

With the fast page tier on (alerting.fastPage) there are three more: a burn only that pair can catch
so soon, and a short burst at low traffic with too few and with enough bad events for the guard.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .rules import ALERT_NAMES, alert_annotations, burn_windows, le_value, num, slo_labels
from .schema import SLO, duration_minutes
from .selector import parse_selector, solve_labels

REQ_PER_MIN = 1_000_000
HEALTHY_BURN = 0.5
SLOW_BURN = 4.0


@dataclass(frozen=True)
class Segment:
    minutes: int
    err_fraction: float
    traffic: int = 1  # multiple of REQ_PER_MIN
    requests: int | None = None  # exact requests per minute instead of a multiple


def _counter(segments: list[Segment], pick) -> str:
    """promtool expanding notation for a counter fed `pick(seg)` per minute."""
    parts = ["0"]
    cur = 0
    for seg in segments:
        inc = pick(seg)
        parts.append(f"{cur + inc}+{inc}x{seg.minutes - 1}")
        cur += inc * seg.minutes
    return " ".join(parts)


def _total(seg: Segment) -> int:
    return REQ_PER_MIN * seg.traffic if seg.requests is None else seg.requests


def _errs(seg: Segment) -> int:
    return round(_total(seg) * seg.err_fraction)


def _oks(seg: Segment) -> int:
    return _total(seg) - _errs(seg)


def _series(name: str, labels: dict[str, str]) -> str:
    inner = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    return f"{name}{{{inner}}}"


def input_series(slo: SLO, segments: list[Segment]) -> list[dict]:
    ind = slo.spec.indicator
    total_fn = _total
    if ind.latency_metric is not None:
        lm = ind.latency_metric
        sel = parse_selector("x" + lm.selector)
        labels = solve_labels([sel], metric="x") if sel.matchers else {}
        return [
            {
                "series": _series(f"{lm.histogram}_bucket", {**labels, "le": le_value(lm.threshold)}),
                "values": _counter(segments, _oks),
            },
            {
                "series": _series(f"{lm.histogram}_bucket", {**labels, "le": "+Inf"}),
                "values": _counter(segments, total_fn),
            },
            {"series": _series(f"{lm.histogram}_count", labels), "values": _counter(segments, total_fn)},
        ]
    rm = ind.ratio_metric
    assert rm is not None
    total = parse_selector(rm.total)
    if rm.bad is not None:
        a_sel, a_pick, b_pick = parse_selector(rm.bad), _errs, _oks
    else:
        a_sel, a_pick, b_pick = parse_selector(rm.good), _oks, _errs
    if a_sel.metric == total.metric:
        a_labels = solve_labels([a_sel, total])
        b_labels = solve_labels([total], must_not=[a_sel])
        return [
            {"series": _series(a_sel.metric, a_labels), "values": _counter(segments, a_pick)},
            {"series": _series(total.metric, b_labels), "values": _counter(segments, b_pick)},
        ]
    return [
        {"series": _series(a_sel.metric, solve_labels([a_sel])), "values": _counter(segments, a_pick)},
        {"series": _series(total.metric, solve_labels([total])), "values": _counter(segments, total_fn)},
    ]


def _dur(minutes: int) -> str:
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def _expect(slo: SLO, severity: str, at: int, firing: bool) -> dict:
    exp = []
    if firing:
        exp = [
            {
                "exp_labels": {"severity": severity, **slo_labels(slo)},
                "exp_annotations": alert_annotations(slo, severity),
            }
        ]
    return {"eval_time": _dur(at), "alertname": ALERT_NAMES[severity], "exp_alerts": exp}


def fast_burn_page_minutes(slo: SLO) -> int:
    """Minutes from the start of a full outage (after 1h healthy) until the page fires."""
    page = burn_windows(slo)[0]
    b = slo.budget
    healthy = HEALTHY_BURN * b
    long_m = duration_minutes(page.long)
    # long-window ratio after k outage minutes: (k + healthy*(long-k)) / long > factor*b
    k = math.floor((page.factor * b - healthy) * long_m / (1 - healthy)) + 1
    return max(5, k + 1 + duration_minutes(slo.spec.alerting.page_for) + 1)


def _hold(slo: SLO) -> int:
    """Minutes the page stays on after its condition clears (alerting.pageKeepFiringFor)."""
    keep = slo.spec.alerting.page_keep_firing_for
    return duration_minutes(keep) if keep else 0


def _held(slo: SLO, end: int, over: float, short_m: int) -> list[tuple[str, int, bool]]:
    """The last minute the hold must still keep the page on, after a burn that stopped at `end`.

    `over` is that burn as a multiple of the firing pair's burn rate. At one sample a minute the short
    window holds short_m - 1 steps, so it stays over the threshold for at least this many minutes.
    """
    if not _hold(slo):
        return []
    return [("page", end + math.floor((short_m - 1) * (1 - 1 / over)) + _hold(slo), True)]


def _scenario(slo: SLO, name: str, segments: list[Segment], checks: list[tuple[str, int, bool]]) -> dict:
    return {
        "name": f"{slo.name}: {name}",
        "interval": "1m",
        "input_series": input_series(slo, segments),
        "alert_rule_test": [_expect(slo, sev, at, firing) for sev, at, firing in checks],
    }


def fast_page_scenarios(slo: SLO) -> list[dict]:
    """The fast page tier on its own, then its minimum-event guard from both sides.

    promtool runs rule groups in no fixed order, so an alert can see the recorded ratios one
    evaluation late. Every check here allows for that minute.
    """
    fast = slo.spec.alerting.fast_page
    if fast is None:
        return []
    ok, h6 = HEALTHY_BURN * slo.budget, 6 * 60
    long_m, short_m = duration_minutes(fast.long_window), duration_minutes(fast.short_window)
    hold = duration_minutes(slo.spec.alerting.page_for)
    pair = f"{fast.long_window}/{fast.short_window}"

    def minutes_to(factor: float, window: int, ratio: float) -> int:
        """Minutes at `ratio` until a window full of healthy traffic goes over factor x budget."""
        return math.floor((factor * slo.budget - ok) * window / (ratio - ok)) + 1

    ratio = min(1.0, 1.5 * fast.burn_rate * slo.budget)
    fires = minutes_to(fast.burn_rate, long_m, ratio) + hold + 1
    # At one sample a minute a window of n minutes holds n - 1 steps, so it can cross a little early.
    quiet = minutes_to(fast.burn_rate, long_m - 1, ratio) + hold - 1
    # Burn until the long window is full of it, so that only the short window can clear the page.
    end = max(fires + 1, long_m)
    clears = math.floor(short_m * (1 - 14.4 * slo.budget / ratio)) + 2 + _hold(slo)
    burn = _scenario(
        slo,
        f"{num(round(ratio / slo.budget, 1))}x burn pages through the {pair} pair within {fires}m"
        f" and clears {clears}m after recovery",
        [Segment(h6, ok), Segment(end, ratio), Segment(short_m + 5 + _hold(slo), ok)],
        [
            ("page", h6 + quiet, False),
            ("page", h6 + fires, True),
            *_held(slo, h6 + end, ratio / slo.budget / fast.burn_rate, short_m),
            ("page", h6 + end + clears, False),
        ],
    )

    # A busy healthy spell, silence for one long window, then a one-minute burst that is well over
    # the ratio threshold. The 1h and 6h windows still hold the busy spell, so only the fast pair can
    # page. The burst has good events too, so a guard that counted all requests would not pass.
    def burst(bad: int, pages: bool) -> dict:
        start = h6 + long_m
        total = max(bad, math.floor(0.7 * bad / (fast.burn_rate * slo.budget)))
        what = "pages" if pages else "stays silent"
        return _scenario(
            slo,
            f"a low-traffic burst of {bad} bad events {what} (guard: {fast.min_bad_events} in {fast.long_window})",
            [
                Segment(h6, ok),
                Segment(long_m, 0.0, requests=0),
                Segment(1, bad / total, requests=total),
                # one bad event a minute keeps the ratio up while `for` runs, without helping the silent case
                Segment(hold + 5, 1.0, requests=1 if pages else 0),
            ],
            [("page", start, False), ("page", start + 2 + hold, pages)],
        )

    # increase() extrapolates to the window edges, by about 1/15 at one sample a minute, so the
    # silent case stays 20% under the guard. A guard of 1 has no such case.
    below = math.floor(0.8 * fast.min_bad_events)
    return [burn, *([burst(below, False)] if below else []), burst(fast.min_bad_events, True)]


def test_file(slo: SLO, rule_file: str) -> dict:
    b = slo.budget
    ok = HEALTHY_BURN * b

    def burn(rate: float) -> float:
        return min(1.0, rate * b)

    fast = slo.spec.alerting.fast_page
    # The 1h/5m pair needs a burn over its own 14.4x that the fast tier, when on, does not catch first.
    mid, mid_min = (20.0, 60) if fast is None else (round((14.4 + fast.burn_rate) / 2, 1), 75)
    fast_at = fast_burn_page_minutes(slo)
    h6, d3 = 6 * 60, 3 * 1440
    healthy = _scenario(
        slo,
        f"healthy traffic ({num(HEALTHY_BURN)}x budget) stays silent",
        [Segment(h6, ok)],
        [(sev, at, False) for at in (10, 60, h6) for sev in ("page", "ticket")],
    )
    healthy["promql_expr_test"] = [
        {
            "expr": f'slo:objective:ratio{{slo="{slo.name}"}}',
            "eval_time": "10m",
            "exp_samples": [{"labels": _series("slo:objective:ratio", slo_labels(slo)), "value": slo.target}],
        }
    ]
    tests = [
        healthy,
        _scenario(
            slo,
            f"full outage pages within {fast_at}m",
            [Segment(60, ok), Segment(fast_at + 5, 1.0)],
            [("page", 59, False), ("page", 60 + fast_at, True)],
        ),
        # 20x burn (less with the fast tier on, to stay under it): only the 1h/5m pair can fire
        # this soon (6h pair needs ~100m).
        # 6m after recovery the 1h window is still hot, but the 5m short window has cleared. With
        # pageKeepFiringFor the page is held that much longer.
        _scenario(
            slo,
            f"{num(mid)}x burn pages through the 1h/5m pair and clears {6 + _hold(slo)}m after recovery",
            [Segment(h6, ok), Segment(mid_min, burn(mid)), Segment(10 + _hold(slo), ok)],
            [
                ("page", h6 + 30, False),
                ("page", h6 + mid_min, True),
                *_held(slo, h6 + mid_min, burn(mid) / b / 14.4, 5),
                ("page", h6 + mid_min + 6 + _hold(slo), False),
            ],
        ),
        # 8x burn: under 14.4, so only the 6h/30m pair can page (after ~4.4h).
        _scenario(
            slo,
            "8x burn pages through the 6h/30m pair",
            [Segment(h6, ok), Segment(4 * 60 + 45, burn(8))],
            [("page", h6 + 180, False), ("page", h6 + 280, True)],
        ),
        # 4x burn after 3d of history: the 3d/6h pair tickets after ~10.3h, nothing pages.
        _scenario(
            slo,
            f"slow burn ({num(SLOW_BURN)}x budget) tickets through the 3d/6h pair and never pages",
            [Segment(d3, ok), Segment(12 * 60 + 5, burn(SLOW_BURN))],
            [
                ("ticket", d3 + 120, False),
                ("page", d3 + 120, False),
                ("page", d3 + h6, False),
                ("ticket", d3 + 12 * 60, True),
                ("page", d3 + 12 * 60, False),
            ],
        ),
        # With steady traffic the 1d/2h pair can't fire without the 3d/6h pair. A traffic drop
        # (2 busy days at 10x, then a quiet burning day) keeps the 3d ratio under 1x, so only
        # the 1d/2h pair can open this ticket.
        _scenario(
            slo,
            "4x burn after a traffic drop tickets through the 1d/2h pair and clears after recovery",
            [Segment(2 * 1440, ok, traffic=10), Segment(24 * 60 + 10, burn(SLOW_BURN)), Segment(80, ok)],
            [
                ("ticket", 2 * 1440 + 20 * 60, False),
                ("ticket", 2 * 1440 + 24 * 60 + 10, True),
                ("page", 2 * 1440 + 24 * 60 + 10, False),
                # 70m after recovery the 1d window is still hot but the 2h short window has cleared
                ("ticket", 2 * 1440 + 24 * 60 + 80, False),
            ],
        ),
        *fast_page_scenarios(slo),
    ]
    return {"rule_files": [rule_file], "evaluation_interval": "1m", "tests": tests}
