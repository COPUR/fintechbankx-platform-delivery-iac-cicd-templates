#!/usr/bin/env bash
# Extends tdd-gate: PR must show a test commit at or before the first implementation commit,
# .feature edits must pair with executable tests/steps, and no stub step definitions are allowed.
# Usage: test-first-evidence.sh <base-sha> <head-sha>
set -euo pipefail

BASE="$1"
HEAD="$2"

IMPL='(^|/)(src/main|src/app|app|lib|nodejs/src|server|backend)/'
TEST='(^|/)(src/test|test|tests|__tests__|features|e2e)/|\.(test|spec)\.|\.feature$|Steps?\.(java|kt|ts|js|py)$'
EXEC_TEST='(^|/)(src/test|test|tests|__tests__|e2e)/|\.(test|spec)\.|Steps?\.(java|kt|ts|js|py)$'

first_impl=""
first_test=""
i=0
for c in $(git rev-list --reverse "$BASE..$HEAD"); do
  i=$((i + 1))
  files=$(git diff-tree --no-commit-id --name-only -r "$c")
  [ -z "$first_test" ] && echo "$files" | grep -Eq "$TEST" && first_test=$i
  [ -z "$first_impl" ] && echo "$files" | grep -Eq "$IMPL" && first_impl=$i
done

if [ -n "$first_impl" ] && { [ -z "$first_test" ] || [ "$first_test" -gt "$first_impl" ]; }; then
  echo "FAIL: implementation commit #$first_impl precedes any test commit (test-first evidence missing)"
  exit 1
fi

changed=$(git diff "$BASE..$HEAD" --name-only)
if echo "$changed" | grep -q '\.feature$'; then
  echo "$changed" | grep -Eq "$EXEC_TEST" || {
    echo "FAIL: .feature changed without step definitions/tests"
    exit 1
  }
fi

if git diff "$BASE..$HEAD" -U0 | grep -E '^\+[^+]' | grep -Eq 'PendingException|pending\(|assert True|NotImplemented|return true;\s*$|TODO.*step'; then
  echo "FAIL: stub step definitions added"
  exit 1
fi

echo "PASS: test-first evidence"
