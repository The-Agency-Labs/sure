#!/bin/bash
# Fetch daily closes for a stand-in ("proxy") security through Sure and save
# them where the loader reads them: $STATE_DIR/prices/<SYMBOL>_<MIC>.json
#   proxy-prices.sh SYMBOL MIC [FROM_DATE]     e.g. proxy-prices.sh VFV XTSE 2025-11-01
# FROM_DATE defaults to 400 days ago (Sun Life shows 12 months of history).
set -euo pipefail
SYM=${1:?usage: proxy-prices.sh SYMBOL MIC [FROM_DATE]}; MIC=${2:?usage: proxy-prices.sh SYMBOL MIC [FROM_DATE]}
FROM=${3:-$(date -d '400 days ago' +%F)}
[[ $SYM =~ ^[A-Z0-9.-]{1,12}$ && $MIC =~ ^[A-Z]{4}$ && $FROM =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "bad arguments" >&2; exit 2; }
cd "$(dirname "$0")"
here=$(pwd)
. ./env.sh
out="$STATE_DIR/prices/${SYM}_${MIC}.json"
mkdir -p "$STATE_DIR/prices"
line=$(cd "$STACK_DIR" && docker compose exec -T web bin/rails runner /dev/stdin "$SYM" "$MIC" "$FROM" < "$here/proxy_prices.rb" 2>&1 | grep -E '^PRICES_(JSON|ERROR)' | tail -1)
case $line in
  PRICES_JSON*) tmp=$(mktemp "$out.XXXXXX"); printf '%s\n' "${line#PRICES_JSON }" > "$tmp"; chmod 0644 "$tmp"; mv "$tmp" "$out"
                python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); c=d["closes"]; print("%s: %d closes, %s to %s, %s" % (d["ticker"], len(c), min(c), max(c), d["currency"]))' "$out" ;;
  PRICES_ERROR*) echo "${line#PRICES_ERROR }" >&2; exit 1 ;;
  *) echo "no answer from Sure (is the web container up?)" >&2; exit 1 ;;
esac
