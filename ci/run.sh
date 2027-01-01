#!/usr/bin/env bash
# shellcheck disable=SC2329  # stage_* functions are called indirectly
# slo-compiler local CI. Usage: ci/run.sh [--fast]   (STAGES=a,b to pick stages)
#   full : preflight, static, unit, promtool, mutation (promtool stages skip when promtool is missing)
#   fast : preflight, static, unit, promtool
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD
FAST=0
for a in "$@"; do
  case "$a" in
    --fast) FAST=1 ;;
    -h|--help) sed -n 2,5p "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 64 ;;
  esac
done
if [ -n "${STAGES:-}" ]; then
  IFS=',' read -r -a RUN_STAGES <<<"$STAGES"
elif [ "$FAST" = 1 ]; then
  RUN_STAGES=(preflight static unit promtool)
else
  RUN_STAGES=(preflight static unit promtool mutation)
fi

RUN_ID="$(date +%Y%m%d-%H%M%S)"
OUT="$ROOT/.data/ci/$RUN_ID"
mkdir -p "$OUT"
PY="$ROOT/.venv/bin/python"
BASE_PY="${SLOC_BASE_PYTHON:-}"
if [ -z "$BASE_PY" ]; then
  if [ -x /usr/local/bin/python3.13 ]; then BASE_PY=/usr/local/bin/python3.13; else BASE_PY=python3; fi
fi
export PYTHONPYCACHEPREFIX="$ROOT/.data/pycache"
export PIP_CACHE_DIR="$ROOT/.data/pip-cache"
export PIP_ONLY_BINARY=cryptography  # needed by mcp; its newest release has no wheel for Intel Python on macOS
RESULTS=()
FAILED=0

find_promtool() {
  if [ -n "${PROMTOOL:-}" ]; then echo "$PROMTOOL"; return; fi
  if command -v promtool >/dev/null; then command -v promtool; return; fi
  local d=$ROOT
  while [ "$d" != / ]; do
    if [ -x "$d/.local-ci/tools/bin/promtool" ]; then echo "$d/.local-ci/tools/bin/promtool"; return; fi
    d=$(dirname "$d")
  done
}

stage_preflight() {
  if [ ! -x "$PY" ]; then
    echo "creating .venv from $BASE_PY"
    "$BASE_PY" -m venv "$ROOT/.venv" || return 1
  fi
  "$PY" -c 'import sys; assert sys.version_info >= (3, 10), sys.version; print(sys.version)' || return 1
  if ! "$PY" -c 'import sys, slo_compiler, pydantic, yaml, pytest, ruff
if sys.version_info >= (3, 11): import mcp.server.mcpserver' 2>/dev/null; then
    "$PY" -m pip install -q -e '.[dev]' || return 1
  fi
  local pt; pt=$(find_promtool)
  echo "promtool: ${pt:-not found}"
}

stage_static() {
  "$PY" -m ruff check src tests docs || return 1
  if command -v shellcheck >/dev/null; then shellcheck ci/*.sh; else echo "shellcheck not installed; skipped"; fi
}

stage_unit() {
  "$PY" -m pytest -q -p no:cacheprovider
}

stage_promtool() {
  local pt; pt=$(find_promtool)
  if [ -z "$pt" ]; then echo "SKIP: promtool not found (PATH, \$PROMTOOL or .local-ci/tools/bin)"; return 0; fi
  "$pt" --version | head -1
  "$PY" -m slo_compiler compile examples/streamlab.yaml examples/fast-page.yaml examples/held-page.yaml -o "$OUT/compiled" >/dev/null || return 1
  "$PY" -m slo_compiler test "$OUT/compiled" --promtool "$pt"
}

stage_mutation() {
  local pt; pt=$(find_promtool)
  if [ -z "$pt" ]; then echo "SKIP: promtool not found"; return 0; fi
  PROMTOOL="$pt" "$ROOT/ci/mutation.sh" "$PY" "$OUT/mutation"
}

for s in "${RUN_STAGES[@]}"; do
  if ! declare -F "stage_$s" >/dev/null; then echo "unknown stage: $s" >&2; exit 64; fi
  printf '== %s\n' "$s"
  start=$(date +%s)
  stage_"$s" >"$OUT/$s.log" 2>&1
  rc=$?
  dur=$(( $(date +%s) - start ))
  status=pass
  if [ $rc -eq 0 ] && grep -q '^SKIP:' "$OUT/$s.log"; then status=skip; fi
  if [ $rc -ne 0 ]; then status=fail; FAILED=1; fi
  tail -n 3 "$OUT/$s.log" | sed 's/^/   /'
  printf '   -> %s (%ss)\n' "$status" "$dur"
  RESULTS+=("$s|$status|$dur")
  [ $rc -ne 0 ] && break
done

{
  echo "# slo-compiler CI $RUN_ID"
  echo
  echo "| stage | result | seconds |"
  echo "|---|---|---|"
  for r in "${RESULTS[@]}"; do IFS='|' read -r n st d <<<"$r"; echo "| $n | $st | $d |"; done
} >"$OUT/report.md"
{
  printf '{"run":"%s","ok":%s,"stages":[' "$RUN_ID" "$([ $FAILED = 0 ] && echo true || echo false)"
  sep=""
  for r in "${RESULTS[@]}"; do IFS='|' read -r n st d <<<"$r"; printf '%s{"name":"%s","result":"%s","seconds":%s}' "$sep" "$n" "$st" "$d"; sep=","; done
  printf ']}\n'
} >"$OUT/report.json"
echo "report: $OUT/report.md"
exit $FAILED
