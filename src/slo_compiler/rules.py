"""Prometheus recording rules and multi-window, multi-burn-rate alerts.

The window pairs and burn-rate factors come from the Google SRE workbook, chapter 5
("Alerting on SLOs"), table 5-8: two pairs page, two pairs open a ticket.
"""

from __future__ import annotations

from dataclasses import dataclass

from .schema import SLO, duration_minutes
from .selector import Matcher, parse_selector

PAGE_ALERT = "SLOErrorBudgetBurnPage"
TICKET_ALERT = "SLOErrorBudgetBurnTicket"


@dataclass(frozen=True)
class BurnWindow:
    severity: str  # page | ticket
    long: str
    short: str
    factor: float

    def budget_consumed(self, period: str) -> float:
        """Share of the whole period's error budget spent when the long window fires."""
        return self.factor * duration_minutes(self.long) / duration_minutes(period)


WORKBOOK_WINDOWS: tuple[BurnWindow, ...] = (
    BurnWindow("page", "1h", "5m", 14.4),
    BurnWindow("page", "6h", "30m", 6),
    BurnWindow("ticket", "1d", "2h", 3),
    BurnWindow("ticket", "3d", "6h", 1),
)

ALERT_NAMES = {"page": PAGE_ALERT, "ticket": TICKET_ALERT}


def num(x: float) -> str:
    """Stable, short number formatting for PromQL and YAML (0.0144, not 0.014400000000000001)."""
    return format(round(x, 12), ".12g")


def sli_windows(slo: SLO) -> list[str]:
    ws: list[str] = []
    for w in WORKBOOK_WINDOWS:
        for d in (w.short, w.long):
            if d not in ws:
                ws.append(d)
    if slo.window not in ws:
        ws.append(slo.window)
    return sorted(ws, key=duration_minutes)


def sli_record(window: str) -> str:
    return f"slo:sli_error:ratio_rate{window}"


def le_value(threshold: float) -> str:
    """Prometheus 3 normalises classic-histogram `le` labels to float text: 1 -> "1.0"."""
    s = num(threshold)
    return s if any(c in s for c in ".e") else s + ".0"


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
    sel = parse_selector("x" + lm.selector)
    bucket = sel.render((Matcher("le", "=", le_value(lm.threshold)),), metric=f"{lm.histogram}_bucket")
    count = sel.render(metric=f"{lm.histogram}_count")
    return f"1 - (\n  (sum(rate({bucket}[{window}])))\n  /\n  (sum(rate({count}[{window}])))\n)"


def slo_labels(slo: SLO) -> dict[str, str]:
    labels = {"slo": slo.name, "service": slo.spec.service}
    for k, v in sorted(slo.metadata.labels.items()):
        labels.setdefault(k, v)
    return labels


def _sel(slo: SLO) -> str:
    return f'{{slo="{slo.name}"}}'


def alert_annotations(slo: SLO, severity: str) -> dict[str, str]:
    pairs = [w for w in WORKBOOK_WINDOWS if w.severity == severity]
    how = "; ".join(
        f"{w.long}/{w.short} windows above {num(w.factor)}x burn "
        f"({num(w.budget_consumed(slo.window) * 100)}% of the {slo.window} budget)"
        for w in pairs
    )
    ann = {
        "summary": f"{slo.spec.service}: {slo.name} is burning its error budget too fast",
        "description": f"SLO {num(slo.target * 100)}% over {slo.window}. Fires when {how}.",
    }
    if slo.spec.alerting.runbook_url:
        ann["runbook_url"] = slo.spec.alerting.runbook_url
    return ann


def alert_expr(slo: SLO, severity: str) -> str:
    parts = []
    for w in (w for w in WORKBOOK_WINDOWS if w.severity == severity):
        thr = num(w.factor * slo.budget)
        parts.append(
            f"(\n  {sli_record(w.long)}{_sel(slo)} > {thr}\n  and\n  {sli_record(w.short)}{_sel(slo)} > {thr}\n)"
        )
    return "\nor\n".join(parts)


def rule_groups(slo: SLO) -> list[dict]:
    labels = slo_labels(slo)
    sli = {
        "name": f"slo-compiler:{slo.name}:sli",
        "rules": [
            {"record": sli_record(w), "expr": error_ratio_expr(slo, w), "labels": dict(labels)}
            for w in sli_windows(slo)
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
    alerts = {
        "name": f"slo-compiler:{slo.name}:alerts",
        "rules": [
            {
                "alert": ALERT_NAMES[sev],
                "expr": alert_expr(slo, sev),
                "for": slo.spec.alerting.page_for if sev == "page" else slo.spec.alerting.ticket_for,
                "labels": {"severity": sev, **labels},
                "annotations": alert_annotations(slo, sev),
            }
            for sev in ("page", "ticket")
        ],
    }
    return [sli, meta, alerts]
