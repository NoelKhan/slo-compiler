"""slo-compiler command line.

slo-compiler validate FILE...           check SLO files against the schema
slo-compiler compile FILE... -o DIR     write rules, tests, dashboards, policy docs, manifest
slo-compiler test DIR                   promtool check rules + promtool test rules on DIR
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .compiler import SLOFileError, compile_files, load_slos, write_outputs


def find_promtool(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    if os.environ.get("PROMTOOL"):
        return os.environ["PROMTOOL"]
    found = shutil.which("promtool")
    if found:
        return found
    # monorepo checkout: <root>/.local-ci/tools/bin/promtool
    for parent in Path(__file__).resolve().parents:
        cand = parent / ".local-ci" / "tools" / "bin" / "promtool"
        if cand.is_file():
            return str(cand)
    return None


def cmd_validate(args) -> int:
    rc = 0
    for f in args.files:
        try:
            slos = load_slos(Path(f))
            print(f"ok   {f}: {', '.join(s.name for s in slos)}")
        except (SLOFileError, OSError) as e:
            print(f"FAIL {e}", file=sys.stderr)
            rc = 1
    return rc


def cmd_compile(args) -> int:
    try:
        files = compile_files([Path(f) for f in args.files])
    except (SLOFileError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    out = Path(args.out)
    if args.clean and out.exists():
        for sub in ("rules", "tests", "dashboards", "docs"):
            shutil.rmtree(out / sub, ignore_errors=True)
    for p in write_outputs(files, out):
        print(p)
    return 0


def cmd_test(args) -> int:
    promtool = find_promtool(args.promtool)
    if not promtool:
        print("error: promtool not found (PATH, $PROMTOOL or .local-ci/tools/bin)", file=sys.stderr)
        return 2
    out = Path(args.dir)
    rules = sorted(str(p) for p in (out / "rules").glob("*.rules.yml"))
    tests = sorted(p.name for p in (out / "tests").glob("*.test.yml"))
    if not rules or not tests:
        print(f"error: no rules/*.rules.yml or tests/*.test.yml under {out}", file=sys.stderr)
        return 1
    rc = subprocess.call([promtool, "check", "rules", *rules])
    if rc:
        return rc
    return subprocess.call([promtool, "test", "rules", *tests], cwd=out / "tests")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="slo-compiler", description="Compile OpenSLO-style YAML into tested Prometheus alerts."
    )
    ap.add_argument("--version", action="version", version=f"slo-compiler {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="check SLO files")
    v.add_argument("files", nargs="+")
    v.set_defaults(fn=cmd_validate)
    c = sub.add_parser("compile", help="write rules, tests, dashboards and policy docs")
    c.add_argument("files", nargs="+")
    c.add_argument("-o", "--out", default="out", help="output directory (default: out)")
    c.add_argument("--clean", action="store_true", help="remove old generated files in DIR first")
    c.set_defaults(fn=cmd_compile)
    t = sub.add_parser("test", help="run promtool check + test on a compiled directory")
    t.add_argument("dir")
    t.add_argument("--promtool", help="path to promtool")
    t.set_defaults(fn=cmd_test)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
