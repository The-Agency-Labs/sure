#!/bin/bash
# Run on the finance VM after the desktop watcher copied downloads into the
# inbox: file them into raw (intake), then load what is new into Sure.
#   process-downloads.sh            intake + load
#   process-downloads.sh coverage   print each account's newest transaction date (JSON)
set -euo pipefail
cd "$(dirname "$0")"
. ./env.sh
if [ "${1:-}" = coverage ]; then
  exec docker compose run --rm --no-deps -T loader coverage
fi
mkdir -p "$FINANCE_DIR/inbox"
chown -R 2001:2000 "$FINANCE_DIR/inbox"   # scp writes as root
chmod 2770 "$FINANCE_DIR/inbox"
status=0
docker compose run --rm --no-deps -T intake intake || status=1
docker compose run --rm --no-deps -T loader load || status=1
exit $status
