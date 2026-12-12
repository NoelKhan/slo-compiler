from pathlib import Path

import pytest
import yaml

from slo_compiler.compiler import SLOFileError, load_slos
from slo_compiler.rules import WORKBOOK_WINDOWS, alert_expr, error_ratio_expr, le_value, num, sli_windows
from slo_compiler.schema import SLO
from slo_compiler.selector import SelectorError, parse_selector, solve_labels

EXAMPLE = Path(__file__).parent.parent / "examples" / "streamlab.yaml"


def slo(**indicator) -> SLO:
    doc = {
        "apiVersion": "openslo/v1",
        "kind": "SLO",
        "metadata": {"name": "svc-avail"},
        "spec": {
            "service": "svc",
            "objectives": [{"target": 0.999}],
            "indicator": indicator or {"ratioMetric": {"bad": 'req_total{code=~"5.."}', "total": "req_total"}},
        },
    }
    return SLO.model_validate(doc)


def test_example_loads():
    names = [s.name for s in load_slos(EXAMPLE)]
    assert names == ["streamlab-api-availability", "streamlab-api-latency"]


@pytest.mark.parametrize(
    ("factor", "long", "consumed"),
    [(14.4, "1h", 0.02), (6, "6h", 0.05), (3, "1d", 0.10), (1, "3d", 0.10)],
)
def test_workbook_table(factor, long, consumed):
    # SRE workbook table 5-8: budget consumed over a 30d window when each pair fires
    w = next(w for w in WORKBOOK_WINDOWS if w.long == long)
    assert w.factor == factor
    assert w.budget_consumed("30d") == pytest.approx(consumed)


def test_thresholds_are_factor_times_budget():
    s = slo()
    page = alert_expr(s, "page")
    assert 'slo:sli_error:ratio_rate1h{slo="svc-avail"} > 0.0144' in page
    assert 'slo:sli_error:ratio_rate5m{slo="svc-avail"} > 0.0144' in page
    assert 'slo:sli_error:ratio_rate30m{slo="svc-avail"} > 0.006' in page
    ticket = alert_expr(s, "ticket")
    assert 'ratio_rate2h{slo="svc-avail"} > 0.003' in ticket and 'ratio_rate3d{slo="svc-avail"} > 0.001' in ticket
    assert sli_windows(s) == ["5m", "30m", "1h", "2h", "6h", "1d", "3d", "30d"]


def test_good_and_latency_expressions():
    good = slo(ratioMetric={"good": 'req_total{code!~"5.."}', "total": "req_total"})
    assert error_ratio_expr(good, "1h").startswith("1 - (")
    lat = slo(latencyMetric={"histogram": "h_seconds", "selector": '{job="a"}', "threshold": 1})
    expr = error_ratio_expr(lat, "5m")
    assert 'h_seconds_bucket{job="a",le="1.0"}[5m]' in expr and 'h_seconds_count{job="a"}[5m]' in expr
    assert le_value(0.25) == "0.25" and num(14.4 * 0.001) == "0.0144"


@pytest.mark.parametrize(
    "indicator",
    [
        {"ratioMetric": {"bad": "a", "good": "b", "total": "c"}},
        {"ratioMetric": {"total": "c"}},
        {"ratioMetric": {"bad": "a{x=}", "total": "c"}},
        {"latencyMetric": {"histogram": "h_bucket", "threshold": 1}},
        {},
    ],
)
def test_bad_indicators_rejected(indicator):
    with pytest.raises(ValueError):
        slo(**indicator) if indicator else SLO.model_validate({"apiVersion": "openslo/v1", "kind": "SLO"})


def test_target_and_duplicates(tmp_path):
    with pytest.raises(ValueError, match="0.95"):
        SLO.model_validate(
            {
                **yaml.safe_load(EXAMPLE.read_text().split("---")[0]),
                "spec": {
                    "service": "s",
                    "objectives": [{"target": 0.9}],
                    "indicator": {"ratioMetric": {"bad": "a", "total": "b"}},
                },
            }
        )
    doc = EXAMPLE.read_text().split("---")[0]
    f = tmp_path / "dupe.yaml"
    f.write_text(doc + "---\n" + doc)
    with pytest.raises(SLOFileError, match="duplicate"):
        load_slos(f)


def test_selector_solver():
    bad = parse_selector('http_requests_total{job="api",status=~"5.."}')
    total = parse_selector('http_requests_total{job="api"}')
    a = solve_labels([bad, total])
    assert a["job"] == "api" and a["status"].startswith("5")
    b = solve_labels([total], must_not=[bad])
    assert b["job"] == "api" and not bad.matches("http_requests_total", b)
    good = parse_selector('req{code!~"5..|429"}')
    g = solve_labels([good])
    assert good.matches("req", g)
    with pytest.raises(SelectorError):
        parse_selector('{job="x"}')
