"""slo-mcp: validate, compile and test SLO files from a coding agent, over MCP (stdio).

slo-mcp [--root DIR]      the tools only read and write files under DIR (default: current directory)

Every tool runs `slo-compiler compile` in a process of its own, so a file that crashes or hangs the compiler
cannot take the server with it. Problems come back as `ok: false` with `errors`, so the agent can try again.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

from . import __version__
from .cli import find_promtool
from .compiler import write_outputs

MAX_OUTPUT = 4000  # characters returned per error or promtool run
MAX_SLO_BYTES = 1_000_000
COMPILE_SECONDS = 20
TIMEOUT_SECONDS = 120  # per promtool run
WORKERS = 4  # promtool runs at once

INSTRUCTIONS = """Write an SLO file (OpenSLO-style YAML), then call validate_slo, compile_slo and test_alerts.
Fix the SLO file and repeat until test_alerts returns ok. Change alerts by editing the SLO file, not the
generated rules: test_alerts makes its tests from the SLO file each time, and never returns ok for edited rules."""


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

    ok: bool = Field(description="True only when every SLO passed and its rules match the SLO file")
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


def shorten(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return f"{text[:half]}\n... {len(text) - 2 * half} characters left out ...\n{text[-half:]}"


def explain(error: Exception, root: Path) -> list[str]:
    return [shorten(str(error).replace(f"{root}/", ""))]


def run(command: list[str], cwd: Path, seconds: float, **streams) -> subprocess.CompletedProcess:
    # stdin and stdout carry the MCP protocol, so a child must not inherit them.
    return subprocess.run(
        command,
        cwd=cwd,
        env={**os.environ, "PYTHONUTF8": "1"},
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        timeout=seconds,
        **streams,
    )


def compiled(root: Path, slo_file: str) -> tuple[dict[str, str], list[dict]]:
    """Run the compiler on an SLO file. Return {relative path: content} and the manifest's SLO entries."""
    path = inside(root, slo_file)
    if not path.is_file():
        raise Refused(f"{slo_file} is not a file")
    if path.stat().st_size > MAX_SLO_BYTES:
        raise Refused(f"{slo_file} is larger than {MAX_SLO_BYTES} bytes")
    with tempfile.TemporaryDirectory(prefix="slo-mcp-") as tmp:
        command = [sys.executable, "-m", "slo_compiler", "compile", str(path), "-o", "out"]
        try:
            p = run(command, Path(tmp), COMPILE_SECONDS, capture_output=True)
        except subprocess.TimeoutExpired as e:
            raise Refused(f"{slo_file} did not compile within {COMPILE_SECONDS} seconds") from e
        if p.returncode:
            # The compiler's own message, or the last line of a traceback for a file it did not expect.
            error = p.stderr.strip()
            if not error.startswith("error: "):
                error = f"the compiler crashed on {slo_file}: {error.splitlines()[-1] if error else p.returncode}"
            raise Refused(error.removeprefix("error: "))
        out = Path(tmp) / "out"
        files = {str(f.relative_to(out)): f.read_text(encoding="utf-8") for f in out.rglob("*") if f.is_file()}
    return files, json.loads(files["manifest.json"])["slos"]


def validate_slo(root: Path, slo_file: str) -> ValidateResult:
    try:
        _, slos = compiled(root, slo_file)
    except (ValueError, OSError) as e:
        return ValidateResult(ok=False, errors=explain(e, root))
    return ValidateResult(ok=True, slos=[SLOSummary(**{k: s[k] for k in SLOSummary.model_fields}) for s in slos])


def made_by_us(out: Path) -> set[str]:
    """The files that an earlier compile's manifest lists. A manifest we cannot read is not ours."""
    try:
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        if manifest["generator"] != "slo-compiler":
            return set()
        return {"manifest.json"} | {str(f) for slo in manifest["slos"] for f in slo["files"].values()}
    except Exception:
        return set()


def check_targets(out: Path, out_dir: str, files: dict[str, str]) -> None:
    """Refuse the whole compile, before writing, if any file could not or should not be written."""
    ours = made_by_us(out)
    for rel in sorted(files):
        target = out / rel
        if target.resolve() != target:
            raise Refused(f"{out_dir}/{rel} goes through a link; slo-mcp only writes plain files")
        for parent in target.relative_to(out.anchor).parents:
            folder = out.anchor / parent
            if folder.exists() and not folder.is_dir():
                raise Refused(f"{folder} is a file, but {out_dir}/{rel} needs a folder there")
        if target.exists() and (rel not in ours or not target.is_file()):
            raise Refused(
                f"{out_dir}/{rel} exists and is not in the folder's slo-compiler manifest, so it was not replaced."
                " Use one folder per SLO file, or remove that file"
            )


def compile_slo(root: Path, slo_file: str, out_dir: str) -> CompileResult:
    try:
        files, slos = compiled(root, slo_file)
        out = inside(root, out_dir)
        check_targets(out, out_dir, files)
        out.mkdir(parents=True, exist_ok=True)
        # Write everything beside its destination first, so a full disk cannot leave half a file.
        with tempfile.TemporaryDirectory(prefix=".slo-mcp-", dir=out) as tmp:
            write_outputs(files, Path(tmp))
            for rel in files:
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                os.replace(Path(tmp) / rel, out / rel)
    except (ValueError, OSError) as e:
        return CompileResult(ok=False, errors=explain(e, root))
    return CompileResult(ok=True, files=[str((out / rel).relative_to(root)) for rel in sorted(files)], slos=slos)


def run_promtool(promtool: str, *args: str, cwd: Path) -> tuple[bool, str]:
    p = run([promtool, *args], cwd, TIMEOUT_SECONDS, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return p.returncode == 0, p.stdout


def test_one(promtool: str, name: str, rules: Path, fresh: dict[str, str]) -> SLOTest:
    """Run the SLO's own tests, made now, against the rules file on disk."""
    if not rules.is_file():
        return SLOTest(name=name, passed=False, matches_slo=False, output="no rules file: run compile_slo first")
    text = rules.read_text(encoding="utf-8")
    rules_rel, test_rel = f"rules/{name}.rules.yml", f"tests/{name}.test.yml"
    with tempfile.TemporaryDirectory(prefix="slo-mcp-") as tmp:
        write_outputs({rules_rel: text, test_rel: fresh[test_rel]}, Path(tmp))
        passed, output = run_promtool(promtool, "check", "rules", rules_rel, cwd=Path(tmp))
        if passed:
            passed, output = run_promtool(promtool, "test", "rules", Path(test_rel).name, cwd=Path(tmp) / "tests")
    matches, output = text == fresh[rules_rel], shorten(output.strip())
    if not matches:
        output += "\nThe rules file is not what the SLO file compiles to. Edit the SLO file, then run compile_slo."
    return SLOTest(name=name, passed=passed, matches_slo=matches, output=output)


def test_alerts(root: Path, slo_file: str, out_dir: str) -> TestResult:
    try:
        fresh, entries = compiled(root, slo_file)
        out = inside(root, out_dir)
        names = [s["name"] for s in entries]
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
    return TestResult(ok=all(s.passed and s.matches_slo for s in slos), slos=slos, untested=untested)


test_one.__test__ = test_alerts.__test__ = False  # not pytest tests


def build_server(root: Path):
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    server = MCPServer("slo-mcp", version=__version__, instructions=INSTRUCTIONS, log_level="WARNING")
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    writes = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)

    @server.tool(name="validate_slo", annotations=reads)
    def validate(slo_file: str) -> ValidateResult:
        """Check that an SLO file compiles. Returns its SLOs, or what is wrong with it. Writes nothing."""
        return validate_slo(root, slo_file)

    @server.tool(name="compile_slo", annotations=writes)
    def compile_(slo_file: str, out_dir: str) -> CompileResult:
        """Compile an SLO file into out_dir: Prometheus recording rules and burn-rate alerts, promtool tests,
        a Grafana dashboard and an error-budget policy. Replaces what it generated there before, and refuses to
        replace anything else. Use one folder per SLO file."""
        return compile_slo(root, slo_file, out_dir)

    @server.tool(name="test_alerts", annotations=reads)
    def test(slo_file: str, out_dir: str) -> TestResult:
        """Run promtool against the rules in out_dir: outages must page, slow burns must open a ticket, and
        healthy traffic must stay quiet. Takes some seconds per SLO. The tests are made from the SLO file on
        every call; the test files in out_dir are not used. Rules edited by hand are never ok."""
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
        print(f"error: {e}. slo-mcp needs Python 3.11 or later and the [mcp] extra; see the README", file=sys.stderr)
        return 2
    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
