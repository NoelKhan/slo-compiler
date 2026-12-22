import json
import os
from pathlib import Path

import pytest
import yaml

from slo_compiler import cli
from slo_compiler.compiler import compile_files

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "examples" / "streamlab.yaml"
GOLDENS = Path(__file__).parent / "golden"


@pytest.mark.parametrize("name", ["streamlab", "fast-page"])
def test_golden_files(name):
    """Compiled output of each example must match tests/golden. UPDATE_GOLDEN=1 rewrites it."""
    golden = GOLDENS / name
    files = compile_files([ROOT / "examples" / f"{name}.yaml"])
    if os.environ.get("UPDATE_GOLDEN"):
        for rel, content in files.items():
            (golden / rel).parent.mkdir(parents=True, exist_ok=True)
            (golden / rel).write_text(content)
    on_disk = {str(p.relative_to(golden)) for p in golden.rglob("*") if p.is_file()}
    assert on_disk == set(files), "golden file set changed; run UPDATE_GOLDEN=1 pytest"
    for rel, content in files.items():
        assert (golden / rel).read_text() == content, f"{rel} differs from golden"


def test_outputs_parse():
    files = compile_files([EXAMPLE])
    for rel, content in files.items():
        if rel.endswith(".yml"):
            assert yaml.safe_load(content)
        elif rel.endswith(".json"):
            assert json.loads(content)
    manifest = json.loads(files["manifest.json"])
    assert manifest["contract"] == 1
    avail = manifest["slos"][0]
    assert [a["alert"] for a in avail["alerts"]] == ["SLOErrorBudgetBurnPage", "SLOErrorBudgetBurnTicket"]
    assert avail["full_outage_page_within_minutes"] == 5
    dash = json.loads(files["dashboards/streamlab-api-availability.json"])
    exprs = [t["expr"] for p in dash["panels"] for t in p["targets"]]
    assert any("slo:error_budget_remaining:ratio" in e for e in exprs)


def test_cli_compile_validate_test(tmp_path, capsys, monkeypatch):
    assert cli.main(["validate", str(EXAMPLE)]) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text("apiVersion: openslo/v1\nkind: SLO\n")
    assert cli.main(["validate", str(bad)]) == 1
    assert cli.main(["compile", str(bad), "-o", str(tmp_path / "x")]) == 1
    out = tmp_path / "out"
    assert cli.main(["compile", str(EXAMPLE), "-o", str(out)]) == 0
    assert (out / "tests" / "streamlab-api-latency.test.yml").is_file()
    assert (out / "docs" / "streamlab-api-availability.budget-policy.md").is_file()
    monkeypatch.setattr(cli, "find_promtool", lambda explicit=None: None)
    assert cli.main(["test", str(out)]) == 2
