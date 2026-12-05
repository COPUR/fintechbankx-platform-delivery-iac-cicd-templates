#!/usr/bin/env bash
# Fails on hardcoded hosts/ports/origins and baked config outside tests and .env.example (Twelve-Factor III, VII, XI, XII, II).
# Allow a line only with an explicit non-empty reason comment: 12f-allow: <reason>
# Usage: twelve-factor-lint.sh [root] [--baseline <file>]
set -euo pipefail

ROOT="."
BASELINE=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --baseline)
      shift
      BASELINE="${1:?--baseline requires a file path}"
      ;;
    --baseline=*)
      BASELINE="${1#--baseline=}"
      ;;
    *)
      ROOT="$1"
      ;;
  esac
  shift
done

if [ -n "$BASELINE" ] && [ ! -f "$BASELINE" ] && [ -f "$ROOT/$BASELINE" ]; then
  BASELINE="$ROOT/$BASELINE"
fi
if [ -n "$BASELINE" ] && [ -f "$BASELINE" ]; then
  BASELINE="$(cd "$(dirname "$BASELINE")" && pwd)/$(basename "$BASELINE")"
fi

cd "$ROOT"

EXCL=(
  -g '!**/node_modules/**'
  -g '!**/dist/**'
  -g '!**/build/**'
  -g '!**/target/**'
  -g '!**/*test*/**'
  -g '!**/*.test.*'
  -g '!**/*.spec.*'
  -g '!**/e2e/**'
  -g '!**/features/**'
  -g '!**/*.md'
  -g '!**/.env.example'
  -g '!**/.12f-baseline*'
  -g '!**/docs/**'
  -g '!**/*.lock'
  -g '!**/package-lock.json'
  -g '!**/compose*.y*ml'
  -g '!**/docker-compose*.y*ml'
  -g '!**/.fbx-platform/**'
)

fail=0

is_baselined() {
  local rule="$1" entry="$2"
  [ -n "$BASELINE" ] && [ -f "$BASELINE" ] || return 1
  local rel="${entry#./}"
  local no_line
  no_line=$(echo "$rel" | sed -E 's/^([^:]+):[0-9]+:/\1:/')
  grep -Fqx "${rule}|${rel}" "$BASELINE" || grep -Fqx "${rule}|${no_line}" "$BASELINE"
}

check() { # name, regex
  local name="$1" pattern="$2"
  local raw filtered="" line
  raw=$(rg -n --no-heading -e "$pattern" "${EXCL[@]}" . 2>/dev/null | rg -v '12f-allow:[[:space:]]*[^[:space:]]' || true)
  if [ -n "$raw" ]; then
    while IFS= read -r line; do
      [ -z "$line" ] && continue
      if ! is_baselined "$name" "$line"; then
        filtered+="${line#./}"$'\n'
      fi
    done <<< "$raw"
  fi
  if [ -n "$filtered" ]; then
    echo "FAIL [$name]"
    printf '%s' "$filtered" | head -40
    fail=1
  else
    echo "PASS [$name]"
  fi
}

check "III/VII hardcoded localhost or loopback" '(localhost|127\.0\.0\.1)(:[0-9]{2,5})?'
check "III/VII hardcoded public ports in code" '(listen\(\s*[0-9]{3,5}\b|redirect\(["'"'"']https?://|:(3000|8000|8080|18000)\b)'
check "III baked backing-service URLs" '(mongodb|postgres(ql)?|redis|amqp|kafka)://[^$ "'"'"']+'
check "XI logs to files" '(createWriteStream\([^)]*\.log|logging\.FileHandler|RollingFileAppender)'
check "XII admin endpoints" '\.(get|post)\(["'"'"'][^"'"'"']*(migrate|seed|reset-db)'

compose_files=()
while IFS= read -r f; do
  [ -n "$f" ] && compose_files+=("$f")
done < <(find . -maxdepth 3 \( -name 'compose*.yml' -o -name 'compose*.yaml' -o -name 'docker-compose*.yml' -o -name 'docker-compose*.yaml' \) 2>/dev/null | sort)

if [ "${#compose_files[@]}" -gt 0 ]; then
  unpinned=$(rg -n --no-heading -e '^\s*image:\s*(\S+:latest\s*$|[^@:\s]+\s*$)' "${compose_files[@]}" 2>/dev/null | rg -v '12f-allow:[[:space:]]*[^[:space:]]' || true)
  if [ -n "$unpinned" ]; then
    echo "FAIL [II unpinned image]"
    printf '%s\n' "$unpinned" | head -20
    fail=1
  else
    echo "PASS [II pinned images]"
  fi
  no_mem=$(rg --files-without-match -e 'mem_limit|memory:' "${compose_files[@]}" 2>/dev/null || true)
  if [ -n "$no_mem" ]; then
    echo "FAIL [Mac safety: compose file without memory limits]"
    printf '%s\n' "$no_mem"
    fail=1
  fi
else
  echo "PASS [II pinned images]"
fi

if [ -f .env.example ] || is_baselined "CHECK" "ENV_EXAMPLE_MISSING"; then
  echo "PASS [III .env.example]"
else
  echo "FAIL [III missing .env.example]"
  fail=1
fi

exit "$fail"
