#!/usr/bin/env bash
# Mutation check: break the generated availability rules on purpose and make sure the
# generated promtool tests catch every break. Usage: ci/mutation.sh <python> <workdir>
set -uo pipefail
PY=$1; WORK=$2
SLO=streamlab-api-availability
rm -rf "$WORK"; mkdir -p "$WORK"
"$PY" -m slo_compiler compile examples/streamlab.yaml -o "$WORK/base" >/dev/null || exit 1
MUTATIONS=(
  's/> 0.0144$/> 0.0288/'                         # page 1h/5m threshold too high
  's/> 0.006$/> 0.003/'                           # page 6h/30m threshold too low
  's/> 0.003$/> 0.006/'                           # ticket 1d/2h threshold too high
  's/> 0.001$/> 0.002/'                           # ticket 3d/6h threshold too high
  's/ratio_rate5m{slo/ratio_rate30m{slo/'         # wrong short window on the 1h pair
  's/ratio_rate2h{slo/ratio_rate6h{slo/'          # wrong short window on the 1d pair
  's/status=~"5.."}\[1h\]/status=~"4.."}[1h]/'    # wrong error selector
  's/for: 2m/for: 10m/'                           # page waits too long
)
run_one() {
  local i=$1 mut=$2 dir="$WORK/m$1"
  cp -r "$WORK/base" "$dir"
  sed -i.bak "$mut" "$dir/rules/$SLO.rules.yml"
  if cmp -s "$WORK/base/rules/$SLO.rules.yml" "$dir/rules/$SLO.rules.yml"; then echo "NO-MATCH $mut"; return 1; fi
  rm -f "$dir/tests/streamlab-api-latency.test.yml"
  if (cd "$dir/tests" && "$PROMTOOL" test rules "$SLO.test.yml" >/dev/null 2>&1); then
    echo "SURVIVED $mut"; return 1
  fi
  echo "caught   $mut"
}
fails=0; pids=(); i=0
for m in "${MUTATIONS[@]}"; do
  run_one "$i" "$m" >"$WORK/r$i" & pids+=($!); i=$((i + 1))
  if [ ${#pids[@]} -ge 4 ]; then wait "${pids[0]}" || fails=$((fails + 1)); pids=("${pids[@]:1}"); fi
done
for p in "${pids[@]}"; do wait "$p" || fails=$((fails + 1)); done
cat "$WORK"/r*
echo "$fails of ${#MUTATIONS[@]} mutations survived"
[ "$fails" = 0 ]
