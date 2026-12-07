#!/bin/bash
# Drive a scrape that is holding its session after a failed step
# (scrape.sh <bank> --hold MINUTES). One command per call:
#   hold.sh <bank> try '<step json>' ['<step json>' ...]   run steps on the live page
#   hold.sh <bank> resume [from-step]                      reload the script, carry on
#   hold.sh <bank> stop                                    end the run
# `try` prints the outcome: per step ok/error, target state, URL shape and the
# scrubbed snapshot. No page text beyond what the scrubber keeps.
set -euo pipefail
BANK=${1:?usage: hold.sh <bank> try|resume|stop ...}; CMD=${2:?usage: hold.sh <bank> try|resume|stop ...}; shift 2
[[ $BANK =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "bad bank name: $BANK" >&2; exit 2; }
cd "$(dirname "$0")"
. ./env.sh
dir="$STATE_DIR/bundles/.hold-$BANK"
[ -d "$dir" ] || { echo "no held session for $BANK (start one with: scrape.sh $BANK --hold 20)" >&2; exit 1; }
case $CMD in
  try)    [ $# -gt 0 ] || { echo "try needs at least one step" >&2; exit 2; }
          body=$(python3 -c 'import json,sys; print(json.dumps({"try": [json.loads(a) for a in sys.argv[1:]]}))' "$@") ;;
  resume) body=$(python3 -c 'import json,sys; d={"resume": True}; d.update({"from": int(sys.argv[1])} if len(sys.argv) > 1 else {}); print(json.dumps(d))' "$@") ;;
  stop)   body='{"stop": true}' ;;
  *)      echo "unknown command: $CMD" >&2; exit 2 ;;
esac
rm -f "$dir/result.json"
tmp=$(mktemp "$dir/.cmd.XXXXXX"); printf '%s\n' "$body" > "$tmp"; chmod 0644 "$tmp"; mv "$tmp" "$dir/command.json"
[ "$CMD" = try ] || { echo "sent $CMD"; exit 0; }
for _ in $(seq 1 120); do [ -s "$dir/result.json" ] && { cat "$dir/result.json"; exit 0; }; sleep 1; done
echo "no result after 120 s (is the run still holding? journalctl -u ingest-scrape-$BANK)" >&2; exit 1
