"""slo-mcp: validate, compile and test SLO files from a coding agent, over MCP (stdio).

slo-mcp [--root DIR]      the tools only read and write files under DIR (default: current directory)

Every tool calls the same code as the slo-compiler command line. Problems come back as `ok: false` with
`errors`, so the agent can read them and try again.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

from . import __version__
from .cli import find_promtool
from .compiler import compile_files, load_slos, write_outputs

MAX_OUTPUT = 4000  # characters of promtool output returned per SLO
TIMEOUT_SECONDS = 120  # per promtool run
WORKERS = 4  # promtool runs at once

INSTRUCTIONS = """Write an SLO file (OpenSLO-style YAML), then call validate_slo, compile_slo and test_alerts.
Fix the SLO file and repeat until test_alerts returns ok. Change alerts by editing the SLO file, not the
generated rules: test_alerts makes its tests from the SLO file each time, so edited rules or tests do not help."""


class SLOSummary(BaseModel):
    name: str
    service: str
    objective: float
    window: str


class ValidateResult(BaseModel):
    ok: bool
    errors: list[str] = []
    slos: list[SLOSummary] = []


class CompileResult(BaseModel):
    ok: bool
    errors: list[str] = []
    files: list[str] = Field(default=[], description="Files written, relative to the server's root")
    slos: list[dict] = Field(default=[], description="Alerts, windows, burn rates and thresholds of each SLO")


class SLOTest(BaseModel):
    name: str
    passed: bool
    matches_slo: bool = Field(description="False when the rules file is not exactly what the SLO file compiles to")
    output: str = Field(description="What promtool printed")


class TestResult(BaseModel):
    __test__ = False  # not a pytest class

    ok: bool = Field(description="True only when every SLO in the file passed")
    errors: list[str] = Field(default=[], description="Why the tests could not run")
    slos: list[SLOTest] = []
    untested: list[str] = Field(default=[], description="Rule files in out_dir that no SLO in this file covers")


class Refused(ValueError):
    pass


def inside(root: Path, path: str | Path) -> Path:
    """Resolve a path, links included, and refuse it when it is outside the root."""
    full = (root / path).resolve()
    if not full.is_relative_to(root):
        raise Refused(f"{path} is outside the folder this server may use ({root})")
    return full


def explain(error: Exception, root: Path) -> list[str]:
    return [str(error).replace(f"{root}/", "")]


def shorten(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return f"{text[:half]}\n... {len(text) - 2 * half} characters left out ...\n{text[-half:]}"


def validate_slo(root: Path, slo_file: str) -> ValidateResult:
    try:
        slos = load_slos(inside(root, slo_file))
    except (ValueError, OSError) as e:
        return ValidateResult(ok=False, errors=explain(e, root))
    return ValidateResult(
        ok=True,
        slos=[SLOSummary(name=s.name, service=s.spec.service, objective=s.target, window=s.window) for s in slos],
    )


def made_by_us(manifest: Path) -> bool:
    try:
        return json.loads(manifest.read_text()).get("generator") == "slo-compiler"
    except (ValueError, OSError, AttributeError):
        return False


def compile_slo(root: Path, slo_file: str, out_dir: str) -> CompileResult:
    try:
        files = compile_files([inside(root, slo_file)])
        out = inside(root, out_dir)
        existing = [rel for rel in sorted(files) if inside(root, out / rel).exists()]
        if existing and not made_by_us(out / "manifest.json"):
            raise Refused(f"{out_dir} already has {', '.join(existing)}, not made by slo-compiler; use another folder")
        written = write_outputs(files, out)
    except (ValueError, OSError) as e:
        return CompileResult(ok=False, errors=explain(e, root))
    return CompileResult(
        ok=True,
        files=[str(p.relative_to(root)) for p in written],
        slos=json.loads(files["manifest.json"])["slos"],
    )


def run_promtool(promtool: str, *args: str, cwd: Path) -> tuple[bool, str]:
    # stdin and stdout carry the MCP protocol, so promtool must not inherit them.
    p = subprocess.run(
        [promtool, *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=TIMEOUT_SECONDS,
    )
    return p.returncode == 0, p.stdout


def test_one(promtool: str, name: str, rules: Path, fresh: dict[str, str]) -> SLOTest:
    """Run the SLO's own tests, made now, against the rules file on disk."""
    if not rules.is_file():
        return SLOTest(name=name, passed=False, matches_slo=False, output="no rules file: run compile_slo first")
    text = rules.read_text()
    rules_rel, test_rel = f"rules/{name}.rules.yml", f"tests/{name}.test.yml"
    with tempfile.TemporaryDirectory(prefix="slo-mcp-") as tmp:
        write_outputs({rules_rel: text, test_rel: fresh[test_rel]}, Path(tmp))
        passed, output = run_promtool(promtool, "check", "rules", rules_rel, cwd=Path(tmp))
        if passed:
            passed, output = run_promtool(promtool, "test", "rules", Path(test_rel).name, cwd=Path(tmp) / "tests")
    return SLOTest(name=name, passed=passed, matches_slo=text == fresh[rules_rel], output=shorten(output.strip()))


def test_alerts(root: Path, slo_file: str, out_dir: str) -> TestResult:
    try:
        fresh = compile_files([inside(root, slo_file)])
        out = inside(root, out_dir)
        names = [s["name"] for s in json.loads(fresh["manifest.json"])["slos"]]
        rules = {name: inside(root, out / "rules" / f"{name}.rules.yml") for name in names}
        promtool = find_promtool()
        if not promtool:
            raise Refused("promtool not found (PATH, $PROMTOOL or .local-ci/tools/bin), so nothing was tested")
        with ThreadPoolExecutor(WORKERS) as pool:
            slos = list(pool.map(lambda name: test_one(promtool, name, rules[name], fresh), names))
        covered = {path.name for path in rules.values()}
        untested = sorted(
            str(p.relative_to(root)) for p in (out / "rules").glob("*.rules.yml") if p.name not in covered
        )
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        return TestResult(ok=False, errors=explain(e, root))
    return TestResult(ok=all(s.passed for s in slos), slos=slos, untested=untested)


test_one.__test__ = test_alerts.__test__ = False  # not pytest tests


def build_server(root: Path):
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    server = MCPServer("slo-mcp", version=__version__, instructions=INSTRUCTIONS, log_level="WARNING")
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    writes = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)

    @server.tool(name="validate_slo", annotations=reads)
    def validate(slo_file: str) -> ValidateResult:
        """Check an SLO file against the schema. Returns its SLOs, or what is wrong with it."""
        return validate_slo(root, slo_file)

    @server.tool(name="compile_slo", annotations=writes)
    def compile_(slo_file: str, out_dir: str) -> CompileResult:
        """Compile an SLO file into out_dir: Prometheus recording rules and burn-rate alerts, promtool tests,
        a Grafana dashboard and an error-budget policy. Replaces files it generated there before."""
        return compile_slo(root, slo_file, out_dir)

    @server.tool(name="test_alerts", annotations=reads)
    def test(slo_file: str, out_dir: str) -> TestResult:
        """Run promtool against the rules in out_dir: outages must page, slow burns must open a ticket, and
        healthy traffic must stay quiet. Takes some seconds per SLO. The tests are made from the SLO file on
        every call; the test files in out_dir are not used."""
        return test_alerts(root, slo_file, out_dir)

    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="slo-mcp", description="slo-compiler as tools for a coding agent (MCP, stdio).")
    ap.add_argument("--version", action="version", version=f"slo-mcp {__version__}")
    ap.add_argument("--root", default=".", help="only read and write files under this folder (default: current)")
    root = Path(ap.parse_args(argv).root).resolve()
    if not root.is_dir() or root == Path(root.anchor):
        print(f"error: {root} is not a usable folder; pass your project's folder with --root", file=sys.stderr)
        return 2
    try:
        server = build_server(root)
    except ImportError as e:
        print(f"error: {e}. slo-mcp needs Python 3.11 and: pip install 'slo-compiler[mcp]'", file=sys.stderr)
        return 2
    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
