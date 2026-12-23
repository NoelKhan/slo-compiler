"""Prometheus recording rules and multi-window, multi-burn-rate alerts.

The window pairs and burn-rate factors come from the Google SRE workbook, chapter 5
("Alerting on SLOs"), table 5-8: two pairs page, two pairs open a ticket.
"""

from __future__ import annotations

from dataclasses import dataclass

from .schema import SLO, LatencyMetric, duration_minutes
from .selector import Matcher, parse_selector

PAGE_ALERT = "SLOErrorBudgetBurnPage"
TICKET_ALERT = "SLOErrorBudgetBurnTicket"


@dataclass(frozen=True)
class BurnWindow:
    severity: str  # page | ticket
    long: str
    short: str
    factor: float
    min_bad_events: int | None = None  # guard: bad events the long window must hold (fast page tier only)

    def budget_consumed(self, period: str) -> float:
        """Share of the whole period's error budget spent when the long window fires."""
        return self.factor * duration_minutes(self.long) / duration_minutes(period)


WORKBOOK_WINDOWS: tuple[BurnWindow, ...] = (
    BurnWindow("page", "1h", "5m", 14.4),
    BurnWindow("page", "6h", "30m", 6),
    BurnWindow("ticket", "1d", "2h", 3),
    BurnWindow("ticket", "3d", "6h", 1),
)


def burn_windows(slo: SLO) -> tuple[BurnWindow, ...]:
    """The workbook pairs, with the optional fast page tier (alerting.fastPage) in front."""
    fast = slo.spec.alerting.fast_page
    if fast is None:
        return WORKBOOK_WINDOWS
    tier = BurnWindow("page", fast.long_window, fast.short_window, fast.burn_rate, fast.min_bad_events)
    return (tier, *WORKBOOK_WINDOWS)


ALERT_NAMES = {"page": PAGE_ALERT, "ticket": TICKET_ALERT}


def num(x: float) -> str:
    """Stable, short number formatting for PromQL and YAML (0.0144, not 0.014400000000000001)."""
    return format(round(x, 12), ".12g")


def sli_windows(slo: SLO) -> list[str]:
    ws: list[str] = []
    for w in burn_windows(slo):
        for d in (w.short, w.long):
            if d not in ws:
                ws.append(d)
    if slo.window not in ws:
        ws.append(slo.window)
    return sorted(ws, key=duration_minutes)


def guard_windows(slo: SLO) -> list[str]:
    """Windows whose bad events are counted for a minimum-event guard."""
    return [w.long for w in burn_windows(slo) if w.min_bad_events is not None]


def sli_record(window: str) -> str:
    return f"slo:sli_error:ratio_rate{window}"


def le_value(threshold: float) -> str:
    """Prometheus 3 normalises classic-histogram `le` labels to float text: 1 -> "1.0"."""
    s = num(threshold)
    return s if any(c in s for c in ".e") else s + ".0"


def latency_selectors(lm: LatencyMetric) -> tuple[str, str]:
    """(good, total) series selectors of a latency SLI."""
    sel = parse_selector("x" + lm.selector)
    bucket = sel.render((Matcher("le", "=", le_value(lm.threshold)),), metric=f"{lm.histogram}_bucket")
    return bucket, sel.render(metric=f"{lm.histogram}_count")


def error_ratio_expr(slo: SLO, window: str) -> str:
    ind = slo.spec.indicator
    if ind.ratio_metric is not None:
        rm = ind.ratio_metric
        total = f"sum(rate({rm.total}[{window}]))"
        if rm.bad is not None:
            return f"(sum(rate({rm.bad}[{window}])))\n/\n({total})"
        return f"1 - (\n  (sum(rate({rm.good}[{window}])))\n  /\n  ({total})\n)"
    lm = ind.latency_metric
    assert lm is not None
    bucket, count = latency_selectors(lm)
    return f"1 - (\n  (sum(rate({bucket}[{window}])))\n  /\n  (sum(rate({count}[{window}])))\n)"


def bad_events_record(window: str) -> str:
    return f"slo:sli_bad_events:increase{window}"


def bad_events_expr(slo: SLO, window: str) -> str:
    """How many bad events the window holds (the numerator of the error ratio, as a count)."""
    ind = slo.spec.indicator
    if ind.ratio_metric is not None:
        rm = ind.ratio_metric
        if rm.bad is not None:
            return f"sum(increase({rm.bad}[{window}]))"
        total, good = rm.total, rm.good
    else:
        lm = ind.latency_metric
        assert lm is not None
        good, total = latency_selectors(lm)
    return f"sum(increase({total}[{window}]))\n-\nsum(increase({good}[{window}]))"


def slo_labels(slo: SLO) -> dict[str, str]:
    labels = {"slo": slo.name, "service": slo.spec.service}
    for k, v in sorted(slo.metadata.labels.items()):
        labels.setdefault(k, v)
    return labels


def _sel(slo: SLO) -> str:
    return f'{{slo="{slo.name}"}}'


def _fires_when(slo: SLO, w: BurnWindow) -> str:
    spent = w.budget_consumed(slo.window) * 100
    if w.min_bad_events is None:
        return f"{w.long}/{w.short} windows above {num(w.factor)}x burn ({num(spent)}% of the {slo.window} budget)"
    return (
        f"{w.long}/{w.short} windows above {num(w.factor)}x burn ({num(round(spent, 2))}% of the {slo.window} budget)"
        f" with at least {w.min_bad_events} bad events in {w.long}"
    )


def alert_annotations(slo: SLO, severity: str) -> dict[str, str]:
    how = "; ".join(_fires_when(slo, w) for w in burn_windows(slo) if w.severity == severity)
    ann = {
        "summary": f"{slo.spec.service}: {slo.name} is burning its error budget too fast",
        "description": f"SLO {num(slo.target * 100)}% over {slo.window}. Fires when {how}.",
    }
    if slo.spec.alerting.runbook_url:
        ann["runbook_url"] = slo.spec.alerting.runbook_url
    return ann


def alert_expr(slo: SLO, severity: str) -> str:
    parts = []
    for w in (w for w in burn_windows(slo) if w.severity == severity):
        thr = num(w.factor * slo.budget)
        conditions = [f"{sli_record(w.long)}{_sel(slo)} > {thr}", f"{sli_record(w.short)}{_sel(slo)} > {thr}"]
        if w.min_bad_events is not None:
            conditions.append(f"{bad_events_record(w.long)}{_sel(slo)} >= {w.min_bad_events}")
        parts.append("(\n  " + "\n  and\n  ".join(conditions) + "\n)")
    return "\nor\n".join(parts)


def rule_groups(slo: SLO) -> list[dict]:
    labels = slo_labels(slo)
    sli = {
        "name": f"slo-compiler:{slo.name}:sli",
        "rules": [
            {"record": sli_record(w), "expr": error_ratio_expr(slo, w), "labels": dict(labels)}
            for w in sli_windows(slo)
        ]
        + [
            {"record": bad_events_record(w), "expr": bad_events_expr(slo, w), "labels": dict(labels)}
            for w in guard_windows(slo)
        ],
    }
    meta = {
        "name": f"slo-compiler:{slo.name}:meta",
        "rules": [
            {"record": "slo:objective:ratio", "expr": f"vector({num(slo.target)})", "labels": dict(labels)},
            {"record": "slo:error_budget:ratio", "expr": f"vector({num(slo.budget)})", "labels": dict(labels)},
            {
                "record": "slo:error_budget_remaining:ratio",
                "expr": f"1 - ({sli_record(slo.window)}{_sel(slo)} / {num(slo.budget)})",
                "labels": dict(labels),
            },
        ],
    }
    keep = slo.spec.alerting.page_keep_firing_for
    alerts = {
        "name": f"slo-compiler:{slo.name}:alerts",
        "rules": [
            {
                "alert": ALERT_NAMES[sev],
                "expr": alert_expr(slo, sev),
                "for": slo.spec.alerting.page_for if sev == "page" else slo.spec.alerting.ticket_for,
                **({"keep_firing_for": keep} if keep and sev == "page" else {}),
                "labels": {"severity": sev, **labels},
                "annotations": alert_annotations(slo, sev),
            }
            for sev in ("page", "ticket")
        ],
    }
    return [sli, meta, alerts]
