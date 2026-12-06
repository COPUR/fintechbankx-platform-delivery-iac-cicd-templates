#!/usr/bin/env bash
# Environment-agnostic entrypoint for the PQC probe. Works in any CI (plain shell) and on a laptop.
#   pqc_probe.sh [pqc_probe.py args...]     e.g. --inventory .security/crypto-inventory.yaml --out-dir pqc-out
# Engine: native openssl >= 3.5 when present (PQC_ENGINE=native), otherwise the pinned container (PQC_ENGINE=docker).
#   PQC_ENGINE=auto|native|docker (default auto)   PQC_OPENSSL=/path/to/openssl   PQC_IMAGE=pqc-probe:local
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE="${PQC_ENGINE:-auto}"
OSSL="${PQC_OPENSSL:-}"
native_ok() {
  local b ver
  for b in ${OSSL:-} /opt/homebrew/opt/openssl@3.5/bin/openssl /opt/homebrew/opt/openssl@3.6/bin/openssl openssl; do
    [ -n "$b" ] && command -v "$b" >/dev/null 2>&1 || continue
    ver="$("$b" version | awk '{print $2}')"
    case "$ver" in 3.[5-9]*|3.[1-9][0-9]*|[4-9].*|[1-9][0-9].*) OSSL="$b"; return 0;; esac
  done
  return 1
}
if [ "$ENGINE" != docker ] && command -v python3 >/dev/null 2>&1 && native_ok; then
  exec python3 "$HERE/pqc_probe.py" --openssl "$OSSL" --out-dir "${PQC_OUT:-pqc-out}" "$@"
fi
[ "$ENGINE" = native ] && { echo "pqc_probe: no OpenSSL >= 3.5 / python3 on this host (PQC_ENGINE=native)" >&2; exit 3; }
command -v docker >/dev/null || { echo "pqc_probe: need OpenSSL >= 3.5 or docker" >&2; exit 3; }
IMAGE="${PQC_IMAGE:-pqc-probe:local}"
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -q -t "$IMAGE" "$HERE" >/dev/null
OUT="${PQC_OUT:-$PWD/pqc-out}"; mkdir -p "$OUT"
# repo files (inventory) are mounted read-only; localhost targets are reachable as host.docker.internal
exec docker run --rm --memory=256m --cpus=1 --add-host=host.docker.internal:host-gateway -v "$PWD:/work:ro" -v "$OUT:/out" -w /work "$IMAGE" \
  --rewrite-localhost host.docker.internal --out-dir /out "$@"
