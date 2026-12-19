#!/usr/bin/env bash
# zl.sh METHOD PATH [JSON] [IDEMPOTENCY_KEY]: one call; the body, then HTTP status on stderr.
# Exits 1 on a 4xx, a 5xx or no answer. The token reaches curl on stdin, never its arguments.
set -u
[ $# -ge 2 ] || { echo "Usage: bash zl.sh METHOD PATH [JSON] [IDEMPOTENCY_KEY]" >&2; exit 2; }
: "${ZEROLAG_API:?Set ZEROLAG_API to {{api_base}}}"
: "${ZEROLAG_TOKEN:?Ask the person to set ZEROLAG_TOKEN in their shell.}"
args=(-s --connect-timeout 10 --max-time 60 -X "$1" -K - -H 'content-type: application/json')
[ -n "${3:-}" ] && args+=(-d "$3")
[ -n "${4:-}" ] && args+=(-H "Idempotency-Key: $4")
head=$(mktemp) || exit 1; trap 'rm -f "$head"' EXIT
out=$(printf 'header = "Authorization: Bearer %s"\n' "$ZEROLAG_TOKEN" | curl "${args[@]}" \
  -D "$head" -w '\n%{http_code}' "$ZEROLAG_API$2") || { echo "No answer from Zerolag: it timed out or couldn't be reached." >&2; exit 1; }
code=${out##*$'\n'}; printf '%s\n' "${out%$'\n'*}"; echo "HTTP $code" >&2
if [ "$code" = 429 ]; then  # how long to wait, from the Retry-After header
  wait=$(tr -d '\r' < "$head" | grep -i '^retry-after:' | tail -n 1 | cut -d: -f2 | tr -d ' ')
  [ -n "$wait" ] && echo "Retry-After: $wait seconds" >&2
fi
case "$code" in 2*) exit 0 ;; *) exit 1 ;; esac
