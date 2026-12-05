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

command -v python3 >/dev/null 2>&1 || {
  echo "::error::python3 is required for twelve-factor-lint.sh" >&2
  exit 1
}

cd "$ROOT"

PYTHONDONTWRITEBYTECODE=1 python3 - "$BASELINE" <<'PY'
import fnmatch
import os
import re
import sys

baseline_path = sys.argv[1] if len(sys.argv) > 1 else ""
baseline = set()
if baseline_path and os.path.isfile(baseline_path):
    with open(baseline_path, encoding="utf-8", errors="replace") as fh:
        baseline = {line.rstrip("\r\n") for line in fh if line.strip()}

ALLOW_RE = re.compile(r"12f-allow:\s*\S")
EXCLUDED_DIRS = {".git", "node_modules", "dist", "build", "target", "e2e", "features", "docs", ".fbx-platform"}
COMPOSE_PATTERNS = ("compose*.yml", "compose*.yaml", "docker-compose*.yml", "docker-compose*.yaml")

def is_compose(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in COMPOSE_PATTERNS)

def is_excluded_file(rel: str, name: str) -> bool:
    if is_compose(name) or name in (".env.example", "package-lock.json"):
        return True
    if name.startswith(".12f-baseline") or name.endswith((".md", ".lock")):
        return True
    if ".test." in name or ".spec." in name:
        return True
    parts = rel.split("/")[:-1]
    return any(part in EXCLUDED_DIRS or "test" in part.lower() for part in parts)

def is_baselined(rule: str, rel: str, lineno: int | None, text: str) -> bool:
    if not baseline:
        return False
    if lineno is not None and f"{rule}|{rel}:{lineno}:{text}" in baseline:
        return True
    if f"{rule}|{rel}:{text}" in baseline:
        return True
    return False

code_files = []
compose_files = []

for dirpath, dirnames, filenames in os.walk(".", followlinks=False):
    dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS and not d.startswith(".git"))
    rel_dir = "" if dirpath == "." else dirpath[2:].replace(os.sep, "/")
    depth = 0 if not rel_dir else len(rel_dir.split("/"))
    for name in sorted(filenames):
        rel = f"{rel_dir}/{name}" if rel_dir else name
        if depth <= 2 and is_compose(name) and not any(p in EXCLUDED_DIRS for p in rel.split("/")[:-1]):
            compose_files.append(rel)
        if not is_excluded_file(rel, name):
            code_files.append(rel)

CHECKS = [
    ("III/VII hardcoded localhost or loopback", re.compile(r"(localhost|127\.0\.0\.1)(:[0-9]{2,5})?")),
    ("III/VII hardcoded public ports in code", re.compile(r"(listen\(\s*[0-9]{3,5}\b|redirect\([\"']https?://|:(3000|8000|8080|18000)\b)")),
    ("III baked backing-service URLs", re.compile(r"(mongodb|postgres(?:ql)?|redis|amqp|kafka)://[^$ \"']+")),
    ("XI logs to files", re.compile(r"(createWriteStream\([^)]*\.log|logging\.FileHandler|RollingFileAppender)")),
    ("XII admin endpoints", re.compile(r"\.(get|post)\([\"'][^\"']*(migrate|seed|reset-db)")),
]

file_lines: dict[str, list[str]] = {}
for rel in code_files:
    try:
        with open(rel, "rb") as fh:
            raw = fh.read()
        if b"\x00" in raw:
            continue
        file_lines[rel] = raw.decode("utf-8", errors="replace").splitlines()
    except OSError:
        continue

fail = 0
for rule, regex in CHECKS:
    hits = []
    for rel, lines in file_lines.items():
        for idx, line in enumerate(lines, 1):
            if regex.search(line) and not ALLOW_RE.search(line):
                if not is_baselined(rule, rel, idx, line):
                    hits.append(f"{rel}:{idx}:{line}")
    if hits:
        print(f"FAIL [{rule}]")
        for hit in hits[:40]:
            print(hit)
        fail = 1
    else:
        print(f"PASS [{rule}]")

UNPINNED_RE = re.compile(r"^\s*image:\s*(\S+:latest\s*$|[^@:\s]+\s*$)")
MEM_RE = re.compile(r"mem_limit|memory:")
unpinned_hits = []
no_mem_hits = []

for rel in compose_files:
    try:
        with open(rel, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        continue
    for idx, line in enumerate(lines, 1):
        if UNPINNED_RE.search(line) and not ALLOW_RE.search(line):
            if not is_baselined("II unpinned image", rel, idx, line):
                unpinned_hits.append(f"{rel}:{idx}:{line}")
    if not any(MEM_RE.search(line) for line in lines):
        if "CHECK|COMPOSE_NO_MEM|" + rel not in baseline:
            no_mem_hits.append(rel)

if unpinned_hits:
    print("FAIL [II unpinned image]")
    for hit in unpinned_hits[:20]:
        print(hit)
    fail = 1
else:
    print("PASS [II pinned images]")

if no_mem_hits:
    print("FAIL [Mac safety: compose file without memory limits]")
    for rel in no_mem_hits:
        print(rel)
    fail = 1

if os.path.isfile(".env.example") or "CHECK|ENV_EXAMPLE_MISSING" in baseline:
    print("PASS [III .env.example]")
else:
    print("FAIL [III missing .env.example]")
    fail = 1

sys.exit(fail)
PY
