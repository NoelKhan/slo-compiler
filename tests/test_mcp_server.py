"""slo-mcp: the three agent tools, called directly and then through the real server over stdio."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

import pytest

from slo_compiler import mcp_server
from slo_compiler.cli import find_promtool
from slo_compiler.compiler import compile_files

ROOT = Path(__file__).parent.parent
AVAILABILITY = "out/rules/streamlab-api-availability.rules.yml"
needs_promtool = pytest.mark.skipif(find_promtool() is None, reason="promtool not found")
needs_mcp = pytest.mark.skipif(sys.version_info < (3, 11), reason="the mcp package needs Python 3.11")


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    shutil.copy(ROOT / "examples" / "streamlab.yaml", root / "slo.yaml")
    (root / "one.yaml").write_text((root / "slo.yaml").read_text().split("\n---\n")[0])
    (root / "bad.yaml").write_text((root / "slo.yaml").read_text().replace("target: 0.999", "target: 0.5"))
    return root.resolve()


def break_rule(path: Path, old: str = "> 0.0144\n", new: str = "> 0.0288\n") -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


# validate


def test_validate_lists_the_slos(work):
    r = mcp_server.validate_slo(work, "slo.yaml")
    assert r.ok and r.errors == []
    assert [(s.name, s.objective, s.window) for s in r.slos][0] == ("streamlab-api-availability", 0.999, "30d")


def test_validate_says_what_is_wrong(work):
    r = mcp_server.validate_slo(work, "bad.yaml")
    assert not r.ok and r.slos == []
    assert "target must be in [0.95, 1)" in r.errors[0]
    assert str(work) not in r.errors[0]


@pytest.mark.parametrize("name", ["missing.yaml", ".", "latin.yaml"])
def test_validate_reports_unreadable_files(work, name):
    (work / "latin.yaml").write_bytes(b"name: caf\xe9\n")
    r = mcp_server.validate_slo(work, name)
    assert not r.ok and r.errors


@pytest.mark.parametrize("name", ["../outside.yaml", "link.yaml", "ABSOLUTE"])
def test_files_outside_the_root_are_refused(work, name):
    outside = work.parent / "outside.yaml"
    shutil.copy(work / "slo.yaml", outside)
    (work / "link.yaml").symlink_to(outside)
    r = mcp_server.validate_slo(work, str(outside) if name == "ABSOLUTE" else name)
    assert not r.ok and "outside" in r.errors[0]


# compile


def test_compile_writes_exactly_what_the_compiler_makes(work):
    r = mcp_server.compile_slo(work, "slo.yaml", "out")
    want = compile_files([work / "slo.yaml"])
    assert r.ok
    assert sorted(r.files) == sorted(f"out/{rel}" for rel in want)
    for rel, text in want.items():
        assert (work / "out" / rel).read_text() == text
    assert r.slos[0]["alerts"][0]["windows"][0]["threshold"] == 0.0144


def test_compile_writes_nothing_for_a_bad_file(work):
    r = mcp_server.compile_slo(work, "bad.yaml", "out")
    assert not r.ok and "target must be" in r.errors[0]
    assert not (work / "out").exists()


def test_compile_can_be_repeated(work):
    assert mcp_server.compile_slo(work, "slo.yaml", "out").ok
    break_rule(work / AVAILABILITY)
    assert mcp_server.compile_slo(work, "slo.yaml", "out").ok
    assert "> 0.0144\n" in (work / AVAILABILITY).read_text()


def test_compile_refuses_to_overwrite_files_it_did_not_make(work):
    (work / "manifest.json").write_text('{"name": "my web app"}')
    r = mcp_server.compile_slo(work, "slo.yaml", ".")
    assert not r.ok and "manifest.json" in r.errors[0]
    assert (work / "manifest.json").read_text() == '{"name": "my web app"}'
    assert not (work / "rules").exists()


def test_compile_does_not_write_through_a_link_out_of_the_root(work):
    elsewhere = work.parent / "elsewhere"
    elsewhere.mkdir()
    (work / "out").mkdir()
    (work / "out" / "rules").symlink_to(elsewhere)
    r = mcp_server.compile_slo(work, "slo.yaml", "out")
    assert not r.ok and "outside" in r.errors[0]
    assert list(elsewhere.iterdir()) == [] and [p.name for p in (work / "out").iterdir()] == ["rules"]


# test: one promtool run takes seconds per SLO, so these share runs where they can


@needs_promtool
def test_only_the_broken_slo_fails_even_when_its_tests_were_edited_to_pass(work):
    mcp_server.compile_slo(work, "slo.yaml", "out")
    break_rule(work / AVAILABILITY)
    test_file = work / "out" / "tests" / "streamlab-api-availability.test.yml"
    test_file.write_text("rule_files: [../rules/streamlab-api-availability.rules.yml]\ntests: []\n")
    latency = work / "out" / "rules" / "streamlab-api-latency.rules.yml"
    latency.write_text(latency.read_text() + "# an edit the tests cannot notice\n")
    r = mcp_server.test_alerts(work, "slo.yaml", "out")
    assert not r.ok and r.errors == []
    assert [(s.name, s.passed, s.matches_slo) for s in r.slos] == [
        ("streamlab-api-availability", False, False),
        ("streamlab-api-latency", True, False),
    ]
    assert "SLOErrorBudgetBurnPage" in r.slos[0].output


@needs_promtool
def test_a_rule_that_is_not_valid_promql_fails(work):
    mcp_server.compile_slo(work, "one.yaml", "out")
    break_rule(work / AVAILABILITY, "> 0.0144\n", "> > 0.0144\n")
    r = mcp_server.test_alerts(work, "one.yaml", "out")
    assert not r.ok and "parse" in r.slos[0].output


def test_missing_and_extra_rule_files_are_reported(work, monkeypatch):
    monkeypatch.setattr(mcp_server, "find_promtool", lambda: "/usr/bin/true")
    mcp_server.compile_slo(work, "one.yaml", "out")
    (work / AVAILABILITY).rename(work / "out" / "rules" / "old-name.rules.yml")
    r = mcp_server.test_alerts(work, "one.yaml", "out")
    assert not r.ok and not r.slos[0].passed and "compile" in r.slos[0].output
    assert r.untested == ["out/rules/old-name.rules.yml"]


def test_long_output_keeps_the_start_and_the_end():
    text = "first\n" + "x" * (3 * mcp_server.MAX_OUTPUT) + "\nlast"
    short = mcp_server.shorten(text)
    assert short.startswith("first") and short.endswith("last") and "left out" in short
    assert len(short) <= mcp_server.MAX_OUTPUT + 100
    assert mcp_server.shorten("fine") == "fine"


def test_no_promtool_is_not_a_pass(work, monkeypatch):
    mcp_server.compile_slo(work, "slo.yaml", "out")
    monkeypatch.setattr(mcp_server, "find_promtool", lambda: None)
    r = mcp_server.test_alerts(work, "slo.yaml", "out")
    assert not r.ok and "promtool not found" in r.errors[0]
    monkeypatch.setattr(mcp_server, "find_promtool", lambda: str(work / "no-such-promtool"))
    r = mcp_server.test_alerts(work, "slo.yaml", "out")
    assert not r.ok and "no-such-promtool" in r.errors[0]


def test_a_stuck_promtool_is_stopped(work, monkeypatch):
    mcp_server.compile_slo(work, "slo.yaml", "out")
    slow = work / "promtool"
    slow.write_text("#!/bin/sh\nexec sleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setattr(mcp_server, "find_promtool", lambda: str(slow))
    monkeypatch.setattr(mcp_server, "TIMEOUT_SECONDS", 0.2)
    r = mcp_server.test_alerts(work, "slo.yaml", "out")
    assert not r.ok and "0.2" in r.errors[0]


# the server


def test_the_whole_disk_is_not_a_root(capsys):
    assert mcp_server.main(["--root", "/"]) == 2
    assert "--root" in capsys.readouterr().err


def over_stdio(root: Path, calls: list[tuple[str, dict]], env: dict | None = None):
    """Start the real server as a client does, and return (tools, results)."""
    from mcp import Client, StdioServerParameters

    async def go():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "slo_compiler.mcp_server", "--root", str(root)],
            env={**os.environ, **(env or {})},
        )
        async with Client(params, read_timeout_seconds=60) as client:
            tools = (await client.list_tools()).tools
            return tools, [await client.call_tool(name, args) for name, args in calls]

    return asyncio.run(go())


@needs_mcp
def test_server_lists_tools_and_answers(work):
    tools, (good, bad, outside, compiled) = over_stdio(
        work,
        [
            ("validate_slo", {"slo_file": "slo.yaml"}),
            ("validate_slo", {"slo_file": "bad.yaml"}),
            ("validate_slo", {"slo_file": "/etc/hosts"}),
            ("compile_slo", {"slo_file": "slo.yaml", "out_dir": "out"}),
        ],
    )
    assert {t.name for t in tools} == {"validate_slo", "compile_slo", "test_alerts"}
    assert all(t.description and t.output_schema for t in tools)
    assert good.structured_content["ok"] is True
    assert bad.structured_content["ok"] is False
    assert "target must be" in bad.structured_content["errors"][0]
    assert "outside" in outside.structured_content["errors"][0]
    assert compiled.structured_content["ok"] and (work / AVAILABILITY).is_file()


@needs_mcp
@needs_promtool
def test_server_runs_promtool_without_breaking_the_protocol(work):
    mcp_server.compile_slo(work, "one.yaml", "out")
    mcp_server.compile_slo(work, "slo.yaml", "broken")
    break_rule(work / "broken" / "rules" / "streamlab-api-availability.rules.yml")
    _, (passed, failed, again) = over_stdio(
        work,
        [
            ("test_alerts", {"slo_file": "one.yaml", "out_dir": "out"}),
            ("test_alerts", {"slo_file": "slo.yaml", "out_dir": "broken"}),
            ("validate_slo", {"slo_file": "slo.yaml"}),
        ],
    )
    assert passed.structured_content["ok"] is True
    assert passed.structured_content["slos"][0]["matches_slo"] is True
    assert failed.structured_content["ok"] is False
    broken, untouched = failed.structured_content["slos"]
    assert not broken["passed"] and "SLOErrorBudgetBurnPage" in broken["output"]
    assert untouched["passed"] and untouched["matches_slo"]
    assert again.structured_content["ok"] is True
