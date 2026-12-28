#!/bin/bash
# Show the logs on the summary page, which does not need a login
set -eo pipefail

for file in "$RUNNER_TEMP"/{build,install}.log ~/Library/Logs/"ESPARGOS Launcher.log"; do
  if [ -s "$file" ]; then echo "::error title=$(basename "$file")::$(tail -n 25 "$file" | tr -d '\r' | sed 's/%/%25/g' | awk '{printf "%s%%0A", $0}')"; fi
done
