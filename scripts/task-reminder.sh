#!/usr/bin/env bash
# Daily task checkout reminder (task-reminder.timer, runs as ubuntu).
set -euo pipefail
echo "https://butler.williamwibowo.com/tasks?context=goto" |
  "$(dirname "$0")/telegram-send.sh" "Task checkout: mark GoTo tasks you worked on today, then add any missing tasks."
