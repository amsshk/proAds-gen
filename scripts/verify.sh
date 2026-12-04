#!/usr/bin/env bash
# Runs the four verification suites and records the evidence.
# Zero spend: GENERATION_MODE=fake throughout, no provider, no real bucket.
set -uo pipefail

LOG=/out/verify-$(date -u +%Y%m%dT%H%M%SZ).log
mkdir -p /out
exec > >(tee -a "$LOG") 2>&1

echo "=============================================================="
echo "proAds generation backend — local verification"
echo "started:  $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "mode:     GENERATION_MODE=${GENERATION_MODE}"
echo "=============================================================="

if [ "${GENERATION_MODE:-}" != "fake" ]; then
  echo "REFUSING TO RUN: GENERATION_MODE must be 'fake'. Got '${GENERATION_MODE:-unset}'."
  exit 2
fi
for v in KLING_API_TOKEN MINIMAX_API_TOKEN R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY; do
  if [ -n "${!v:-}" ]; then
    echo "REFUSING TO RUN: $v is set. A verification run must carry no real credentials."
    exit 2
  fi
done
echo "no real credentials present — safe to proceed"
echo

echo "--- dependencies (git and psql first, so the SHA below is real)"
apt-get -qq update >/dev/null 2>&1
apt-get -qq install -y postgresql-client git >/dev/null 2>&1

echo
echo "--- commit under test"
git config --global --add safe.directory /app 2>/dev/null
SHA=$(git rev-parse HEAD 2>/dev/null || echo "unknown")
echo "SHA:    $SHA"
echo "parent: $(git rev-parse HEAD^ 2>/dev/null || echo unknown)"
git log --oneline -3 2>/dev/null || true
echo

echo "--- python packages"
pip install -q --no-cache-dir -r /app/requirements.txt
pip freeze > /out/run-freeze.txt
echo "pinned deps installed; freeze written to /out/run-freeze.txt"
echo

echo "--- applying schema to a throwaway database"
psql "$DATABASE_URL" -q -f /app/schema.sql
echo "schema applied (exit $?)"
echo

FAILED=0
run () {
  local n="$1"; shift
  echo
  echo "=============================================================="
  echo "$n"
  echo "command: $*"
  echo "--------------------------------------------------------------"
  ( cd /app && "$@" )
  local code=$?
  echo "--------------------------------------------------------------"
  echo "exit code: $code"
  [ $code -ne 0 ] && FAILED=1
  return 0
}

run "1. database suite   (tests/test_suite.py)"  python3 tests/test_suite.py
run "2. client suite     (tests/test_client.py)" python3 tests/test_client.py
run "3. switch suite     (tests/test_switch.py)" python3 tests/test_switch.py
run "3b. kling client    (tests/test_kling_client.py)" python3 tests/test_kling_client.py
run "3c. director        (tests/test_director.py)" python3 tests/test_director.py
run "3e. wan client      (tests/test_wan_client.py)" python3 tests/test_wan_client.py
run "3d. API boundary    (tests/test_api.py)" python3 tests/test_api.py
run "4. worker under Temporal (tests/test_worker.py)" timeout 480 python3 tests/test_worker.py
run "4b. wan worker under Temporal (tests/test_worker_wan.py)" timeout 480 python3 tests/test_worker_wan.py

echo
echo "=============================================================="
echo "zero-spend evidence"
echo "GENERATION_MODE=$GENERATION_MODE"
echo "provider/storage credentials in env:"
env | grep -E '^(KLING|MINIMAX|R2_ACCESS|R2_SECRET)' || echo "  none"
echo "objects written by the fake S3:"
find "${FAKE_S3_ROOT:-/tmp/fake-r2}" -type f 2>/dev/null | sed 's/^/  /' || echo "  none"
echo
echo "commit:   $SHA"
echo "finished: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
if [ $FAILED -eq 0 ]; then
  echo "RESULT: all suites passed"
else
  echo "RESULT: at least one suite FAILED (see exit codes above)"
fi
echo "log:      $LOG"
echo "=============================================================="
exit $FAILED
