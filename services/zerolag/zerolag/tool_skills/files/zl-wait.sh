#!/usr/bin/env bash
# zl-wait.sh PATH FIELD 'VALUE …' [MINUTES]. Never use it (or zl.sh) on a use-token request.
set -u
[ $# -ge 3 ] || { echo "Usage: bash zl-wait.sh PATH FIELD 'VALUE …' [MINUTES]" >&2; exit 2; }
start=$(date +%s); minutes=${4:-5}
while :; do
  value=$(bash "$(dirname "$0")/zl.sh" GET "$1" 2>/dev/null | jq -r "$2 // empty" 2>/dev/null)
  for want in $3; do [ "$value" = "$want" ] && { echo "$value"; exit 0; }; done
  waited=$(( $(date +%s) - start ))
  [ "$waited" -ge $(( minutes * 60 )) ] && { echo "Still ${value:-unknown}." >&2; exit 1; }
  if [ "$waited" -lt 60 ]; then sleep 10; else sleep 30; fi
done
