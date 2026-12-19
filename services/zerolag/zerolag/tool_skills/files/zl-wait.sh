#!/usr/bin/env bash
# zl-wait.sh PATH FIELD 'VALUE …' [MINUTES]: waits through a 429 and a few 5xx answers, stops
# at once on any other refusal. To save a use token, use save-use-token.sh instead.
set -u
[ $# -ge 3 ] || { echo "Usage: bash zl-wait.sh PATH FIELD 'VALUE …' [MINUTES]" >&2; exit 2; }
for t in curl jq; do
  command -v "$t" >/dev/null || { echo "$t is needed. Install it, then run this again." >&2; exit 1; }
done
start=$(date +%s); minutes=${4:-5}; value=""; fails=0
err=$(mktemp) || exit 1; trap 'rm -f "$err"' EXIT
while :; do
  if body=$(bash "$(dirname "$0")/zl.sh" GET "$1" 2>"$err"); then
    fails=0; value=$(printf '%s' "$body" | jq -r "$2 // empty" 2>/dev/null)
    for want in $3; do [ "$value" = "$want" ] && { echo "$value"; exit 0; }; done
  else
    case "$(sed -n 's/^HTTP //p' "$err")" in
      429) ;;  # too many calls for now: wait, then try again
      5*|000|"") fails=$((fails + 1)) ;;  # Zerolag's trouble or no answer: a few tries
      *) fails=3 ;;  # a refusal (401, 404, …): stop now
    esac
    [ "$fails" -ge 3 ] && { printf '%s\n' "$body"; cat "$err"; } >&2 && exit 1
  fi
  waited=$(( $(date +%s) - start ))
  [ "$waited" -ge $(( minutes * 60 )) ] && { echo "Still ${value:-unknown}." >&2; exit 1; }
  if [ "$waited" -lt 60 ]; then sleep 10; else sleep 30; fi
done
