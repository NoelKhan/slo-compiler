#!/usr/bin/env bash
# Mutation check: break the generated rules on purpose and make sure the generated promtool
# tests catch every break. Usage: ci/mutation.sh <python> <workdir>
set -uo pipefail
PY=$1; WORK=$2
rm -rf "$WORK"; mkdir -p "$WORK"
"$PY" -m slo_compiler compile examples/streamlab.yaml -o "$WORK/base-streamlab" >/dev/null || exit 1
"$PY" -m slo_compiler compile examples/fast-page.yaml -o "$WORK/base-fast-page" >/dev/null || exit 1
"$PY" -m slo_compiler compile examples/held-page.yaml -o "$WORK/base-held-page" >/dev/null || exit 1
WORKBOOK=(
  's/> 0.0144$/> 0.0288/'                         # page 1h/5m threshold too high
  's/> 0.006$/> 0.003/'                           # page 6h/30m threshold too low
  's/> 0.003$/> 0.006/'                           # ticket 1d/2h threshold too high
  's/> 0.001$/> 0.002/'                           # ticket 3d/6h threshold too high
  's/ratio_rate5m{slo/ratio_rate30m{slo/'         # wrong short window on the 1h pair
  's/ratio_rate2h{slo/ratio_rate6h{slo/'          # wrong short window on the 1d pair
  's/status=~"5.."}\[1h\]/status=~"4.."}[1h]/'    # wrong error selector
  's/for: 2m/for: 10m/'                           # page waits too long
)
# The optional fast page tier (alerting.fastPage), on examples/fast-page.yaml
FAST=(
  's/> 0.2$/> 0.28/'                              # threshold too high
  's/> 0.2$/> 0.144/'                             # threshold too low: the 1h/5m pair's own
  's/ratio_rate15m{slo/ratio_rate1h{slo/'         # long window too long
  's/ratio_rate15m{slo/ratio_rate5m{slo/'         # long window too short
  '/> 0.2$/s/ratio_rate5m{slo/ratio_rate15m{slo/' # no short window: the page outlives the fault
  's/>= 10$/>= 0/'                                # no minimum-event guard
  's/>= 10$/>= 20/'                               # guard too high
  's/increase(chat_stream_breaks/increase(chat_requests/' # guard counts requests, not bad events
  '/increase(/s/\[15m\]/[1h]/'                    # guard counts over the wrong window
  's/> 0.144$/> 0.18/'                            # the 1h/5m pair is still tested beside the tier
)
# The optional hold on the page (alerting.pageKeepFiringFor), on examples/held-page.yaml
HELD=(
  '/keep_firing_for/d'                            # no hold: a dip clears the page
  's/keep_firing_for: 5m/keep_firing_for: 2m/'    # hold too short
  's/keep_firing_for: 5m/keep_firing_for: 10m/'   # hold too long: the page outlives the fault
)
run_one() {
  local i=$1 base=$2 slo=$3 mut=$4 dir="$WORK/m$1"
  cp -r "$WORK/$base" "$dir"
  sed -i.bak "$mut" "$dir/rules/$slo.rules.yml"
  if cmp -s "$WORK/$base/rules/$slo.rules.yml" "$dir/rules/$slo.rules.yml"; then echo "NO-MATCH $mut"; return 1; fi
  if (cd "$dir/tests" && "$PROMTOOL" test rules "$slo.test.yml" >/dev/null 2>&1); then
    echo "SURVIVED $mut"; return 1
  fi
  echo "caught   $mut"
}
fails=0; pids=(); i=0
start() {
  run_one "$i" "$@" >"$WORK/r$(printf %02d "$i")" & pids+=($!); i=$((i + 1))
  if [ ${#pids[@]} -ge 4 ]; then wait "${pids[0]}" || fails=$((fails + 1)); pids=("${pids[@]:1}"); fi
}
for m in "${WORKBOOK[@]}"; do start base-streamlab streamlab-api-availability "$m"; done
for m in "${FAST[@]}"; do start base-fast-page chat-stream-completion "$m"; done
for m in "${HELD[@]}"; do start base-held-page chat-stream-completion-held "$m"; done
for p in "${pids[@]}"; do wait "$p" || fails=$((fails + 1)); done
cat "$WORK"/r*
echo "$fails of $i mutations survived"
[ "$fails" = 0 ]
