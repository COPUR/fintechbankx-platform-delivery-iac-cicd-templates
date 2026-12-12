#!/usr/bin/env bash
set -euo pipefail

TITLE="${TITLE:-}"
BRANCH="${BRANCH:-}"
STRICT="${STRICT:-false}"

re='(^|[^A-Za-z0-9])((PLT|DEN|MSF|ELMS|CON|OPF|FBX|CBDC|LEND|AGAP|ORCH|DNA)-[0-9]+|PLT-GH-[0-9]+|CBDC-ACC|MVP2-(MSF|CBDC|LEND|CON|OPF|DEN))([^A-Za-z0-9]|$)'

if printf '%s\n%s\n' "$TITLE" "$BRANCH" | grep -Eiq "$re"; then
  echo "card-key: OK"
  exit 0
fi

msg="No Kaneo card key (e.g. PLT-111, OPF-43, PLT-GH-3) in PR title or branch"
if [ "$STRICT" = "true" ]; then
  echo "::error::${msg}"
  exit 1
fi

echo "::warning::${msg}"
exit 0
