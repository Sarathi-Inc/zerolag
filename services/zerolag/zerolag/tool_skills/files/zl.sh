#!/usr/bin/env bash
# zl.sh METHOD PATH [JSON] [IDEMPOTENCY_KEY]: one call; the body, then HTTP status on stderr.
set -u
[ $# -ge 2 ] || { echo "Usage: bash zl.sh METHOD PATH [JSON] [IDEMPOTENCY_KEY]" >&2; exit 2; }
: "${ZEROLAG_API:?Set ZEROLAG_API to {{api_base}}}"
: "${ZEROLAG_TOKEN:?Ask the person to set ZEROLAG_TOKEN in their shell.}"
args=(-s -X "$1" -H "Authorization: Bearer $ZEROLAG_TOKEN" -H 'content-type: application/json')
[ -n "${3:-}" ] && args+=(-d "$3")
[ -n "${4:-}" ] && args+=(-H "Idempotency-Key: $4")
out=$(curl "${args[@]}" -w '\n%{http_code}' "$ZEROLAG_API$2") || { echo "No answer." >&2; exit 1; }
printf '%s\n' "${out%$'\n'*}"
echo "HTTP ${out##*$'\n'}" >&2
