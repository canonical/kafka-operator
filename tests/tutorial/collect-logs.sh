#!/bin/bash
# Collect diagnostics from the tutorial test VM after a failed stage.
#
# Usage: collect-logs.sh <dest-dir>
#
# Full output (Juju status and debug-log of every model, memory report, system
# info) is written to <dest-dir>, which Spread fetches as a task artifact.
# A condensed version is printed to stdout, so it appears in the Spread log.
# Nothing here may fail the debug script, so every command tolerates errors.

set -u

DEST="${1:?usage: $0 <dest-dir>}"
TAIL_LINES="${TUTORIAL_DEBUG_LOG_TAIL:-5000}"
HERE="$(dirname "$(readlink -f "$0")")"

export HOME=/root
mkdir -p "$DEST"

section() {
    echo
    echo "=== $* ==="
}

{
    echo "Collected at $(date -u +%Y-%m-%dT%H:%M:%SZ) for stage ${SPREAD_TASK:-unknown}"
} > "$DEST/info.txt"

section "Memory report"
bash "$HERE/memory-monitor.sh" report > "$DEST/memory-report.txt" 2>&1 || true
cat "$DEST/memory-report.txt"

section "System"
{
    free -m
    df -h /
    echo
    echo "--- OOM events ---"
    dmesg 2>/dev/null | grep -i -E "out of memory|oom-kill" | tail -n 20
} > "$DEST/system.txt" 2>&1 || true
cat "$DEST/system.txt"

models=$(timeout 60 juju models --format yaml 2>/dev/null | awk '/short-name:/ {print $2}')
if [[ -z "$models" ]]; then
    section "Juju"
    echo "No Juju models found (or the controller is unreachable)."
fi

for model in $models; do
    status_file="$DEST/juju-status-$model.txt"
    log_file="$DEST/juju-debug-log-$model.txt"

    timeout 120 juju status -m "$model" --relations --storage > "$status_file" 2>&1 || true
    timeout 300 juju debug-log -m "$model" --replay --no-tail > "$log_file" 2>&1 || true

    section "juju status --relations (model: $model)"
    cat "$status_file"

    section "juju debug-log, last $TAIL_LINES lines (model: $model; full log in the artifact)"
    tail -n "$TAIL_LINES" "$log_file"
done

section "Artifacts"
echo "Full logs saved in the VM to: $DEST"
ls -l "$DEST" 2>/dev/null || true
exit 0
