#!/bin/bash
set -u
# Score the paper A/B and hand it to the shared site publisher. Run by scripts/session.py.
# Mechanism and gotchas: ~/personal/automation/LAUNCHD.md

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${JOB_PYTHON:-/opt/local/bin/python3.13}"
OUT="$PROJECT_DIR/web/kalshi_mm_paper.json"
LOG="$PROJECT_DIR/logs/report.log"
mkdir -p "$PROJECT_DIR/logs" "$PROJECT_DIR/web"

notify() { /usr/bin/osascript -e "display notification \"$1\" with title \"prediction-mm\"" 2>/dev/null; }

{
    echo "=== $(date -u '+%Y-%m-%dT%H:%M:%SZ') report start ==="
    if ! env -u PYTHONPATH "$PY" "$PROJECT_DIR/scripts/ab_report.py" --output "$OUT" ${AB_DATE:+--date "$AB_DATE"}; then
        echo "report FAILED"; notify "paper A/B report failed - see logs/report.log"
    elif ! "$HOME/personal/automation/publish_site.sh" kalshi_mm_paper "$OUT" \
            "kalshi-mm paper A/B: $(date -u +%Y-%m-%d)" prediction-mm; then
        notify "paper A/B publish failed - see logs/report.log"
    fi
    echo "=== $(date -u '+%Y-%m-%dT%H:%M:%SZ') report end ==="
} >> "$LOG" 2>&1
exit 0
