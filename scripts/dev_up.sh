#!/usr/bin/env bash
# Bring the whole stack up in fake mode. Nothing here spends money.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "Starting proAds dev stack (fake provider, no spend)"
docker compose -f docker-compose.dev.yml up --build -d

echo "waiting for the API..."
for i in $(seq 1 60); do
  if curl -fsS http://localhost:8080/api/health >/dev/null 2>&1; then
    echo "API up"
    break
  fi
  sleep 2
done

cat <<'EOF'

  Studio UI        http://localhost:8081
  API health       http://localhost:8080/api/health
  Temporal UI      http://localhost:8233     (watch workflows run)
  Postgres         localhost:5433  user/pass postgres, db proads

  Seeded user      00000000-0000-0000-0000-000000000001  (5000 credits)

  Click Generate in the UI. The workflow runs for real -- holds,
  authorizations, ledger, settlement -- against a fake provider.

  Try the double click: press Generate twice fast. You should get ONE
  workflow and ONE hold. That is the invariant the whole design exists
  for, and it is visible in the Temporal UI.

  Logs     docker compose -f docker-compose.dev.yml logs -f worker api
  Stop     docker compose -f docker-compose.dev.yml down -v
EOF
