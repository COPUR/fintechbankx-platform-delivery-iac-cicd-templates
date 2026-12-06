# PQC probe (stack- and environment-agnostic)

One container-packaged probe, one per-repo inventory (`.security/crypto-inventory.yaml`, schema `crypto-inventory/v1`), one policy file (`policy.yaml`), one CI entrypoint. Free tools only.

```
./pqc_probe.sh --inventory .security/crypto-inventory.yaml --out-dir pqc-out         # native OpenSSL >= 3.5, else the pinned container
docker build -t pqc-probe:local . && docker run --rm --add-host=host.docker.internal:host-gateway \
  -v "$PWD:/work:ro" -v "$PWD/pqc-out:/out" -w /work pqc-probe:local --rewrite-localhost host.docker.internal --out-dir /out
./pqc_probe.sh --host example.com:443                                                   # ad-hoc
./pqc_probe.sh --check-inventory --inventory .security/crypto-inventory.yaml            # completeness only
python3 -m unittest discover -s tests                                                   # 33 tests, recorded fixtures
```
Exit codes: 0 ok, 1 gate failure in a blocking phase (or `--enforce`), 2 inventory incomplete, 3 probe error.

Files: `pqc_probe.py` (probe, gate, report), `miniyaml.py` (stdlib YAML subset), `policy.yaml` + `POLICY.md`, `endpoints.yaml` (local-estate inventory), `crypto-inventory.schema.json`, `Dockerfile` (alpine:3.22 pinned by digest), `ROLLOUT.md` (per Kaneo project), `out/` (evidence).
CI: reusable workflow `.github/workflows/pqc-probe.yml` in the shared iac-cicd-templates repo (any other CI can call `pqc_probe.sh`).
