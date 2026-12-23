"""Grafana error-budget dashboard (one per SLO), built only on the recorded series."""

from __future__ import annotations

import hashlib

from .rules import burn_windows, num, sli_record
from .schema import SLO

DS = {"type": "prometheus", "uid": "${datasource}"}


def _target(expr: str, legend: str, ref: str) -> dict:
    return {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref}


def _thresholds(steps: list[tuple[str, float | None]]) -> dict:
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}


def _panel(
    pid: int,
    title: str,
    kind: str,
    grid: tuple[int, int, int, int],
    targets: list[dict],
    unit: str,
    thresholds: dict | None = None,
    extra: dict | None = None,
) -> dict:
    x, y, w, h = grid
    defaults: dict = {"unit": unit}
    if thresholds:
        defaults["thresholds"] = thresholds
    p = {
        "id": pid,
        "type": kind,
        "title": title,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": []},
    }
    if extra:
        p.update(extra)
    return p


def dashboard(slo: SLO) -> dict:
    sel = f'{{slo="{slo.name}"}}'
    period = sli_record(slo.window)
    budget_steps = _thresholds([("red", None), ("orange", 0), ("yellow", 0.25), ("green", 0.5)])
    burn_targets = [
        _target(
            f"{sli_record(w.long)}{sel} / {num(slo.budget)}", f"{w.long} burn (alert > {num(w.factor)}x)", chr(65 + i)
        )
        for i, w in enumerate(burn_windows(slo))
    ]
    panels = [
        _panel(
            1,
            f"SLI over {slo.window}",
            "stat",
            (0, 0, 6, 5),
            [_target(f"1 - {period}{sel}", "SLI", "A")],
            "percentunit",
            _thresholds([("red", None), ("green", slo.target)]),
            {"options": {"reduceOptions": {"calcs": ["lastNotNull"]}}},
        ),
        _panel(
            2,
            "Objective",
            "stat",
            (6, 0, 6, 5),
            [_target(f"slo:objective:ratio{sel}", "objective", "A")],
            "percentunit",
            extra={"options": {"reduceOptions": {"calcs": ["lastNotNull"]}}},
        ),
        _panel(
            3,
            "Error budget remaining",
            "gauge",
            (12, 0, 12, 5),
            [_target(f"slo:error_budget_remaining:ratio{sel}", "remaining", "A")],
            "percentunit",
            budget_steps,
            {
                "options": {"reduceOptions": {"calcs": ["lastNotNull"]}},
                "fieldConfig": {
                    "defaults": {"unit": "percentunit", "min": -0.5, "max": 1, "thresholds": budget_steps},
                    "overrides": [],
                },
            },
        ),
        _panel(
            4,
            "Burn rate (x budget)",
            "timeseries",
            (0, 5, 24, 8),
            burn_targets,
            "none",
            _thresholds([("green", None), ("orange", 1), ("red", 6)]),
        ),
        _panel(
            5,
            "Error ratio",
            "timeseries",
            (0, 13, 12, 8),
            [
                _target(f"{sli_record('5m')}{sel}", "5m error ratio", "A"),
                _target(f"slo:error_budget:ratio{sel}", "budget (1 - objective)", "B"),
            ],
            "percentunit",
        ),
        _panel(
            6,
            "Error budget remaining over time",
            "timeseries",
            (12, 13, 12, 8),
            [_target(f"slo:error_budget_remaining:ratio{sel}", "remaining", "A")],
            "percentunit",
            budget_steps,
        ),
    ]
    # An id, not a security hash. The digest is the same with or without the flag.
    uid = "slo-" + hashlib.sha1(slo.name.encode(), usedforsecurity=False).hexdigest()[:10]
    return {
        "uid": uid,
        "title": f"SLO / {slo.spec.service} / {slo.metadata.display_name or slo.name}",
        "tags": ["slo", "slo-compiler", slo.spec.service],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "editable": True,
        "time": {"from": "now-7d", "to": "now"},
        "refresh": "1m",
        "templating": {
            "list": [
                {
                    "name": "datasource",
                    "label": "Prometheus",
                    "type": "datasource",
                    "query": "prometheus",
                    "current": {},
                    "hide": 0,
                }
            ]
        },
        "annotations": {"list": []},
        "panels": panels,
    }
