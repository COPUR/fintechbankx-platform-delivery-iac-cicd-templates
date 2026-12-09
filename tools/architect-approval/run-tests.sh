#!/usr/bin/env bash
# Runs the unit, functional and integration suites with branch coverage; fails under 86 % (strictly above 85 %).
# No omit list: the only measured source is approval_gate.py and all of it counts.
set -euo pipefail
cd "$(dirname "$0")"
venv="${AAG_VENV:-${RUNNER_TEMP:-/tmp}/aag-venv}"
python3 -m venv "$venv"
"$venv/bin/pip" install --quiet --disable-pip-version-check -r requirements-dev.txt
export PYTHONDONTWRITEBYTECODE=1
"$venv/bin/coverage" erase
for suite in unit functional integration; do
  echo "[architect-approval] $suite"
  "$venv/bin/coverage" run --append --branch --source=approval_gate -m unittest -v "tests.test_${suite}" 2>&1 | tail -n 3
done
"$venv/bin/coverage" report -m --fail-under=86
