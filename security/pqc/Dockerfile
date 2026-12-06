# PQC probe image: pinned Alpine 3.22 (OpenSSL 3.5.x) + Python 3 (stdlib only). Build locally or in CI; never pushed to a paid registry.
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
RUN apk add --no-cache openssl python3 && openssl version | grep -E '^OpenSSL (3\.([5-9]|[1-9][0-9])|[4-9])\.'
WORKDIR /opt/pqc
COPY pqc_probe.py miniyaml.py policy.yaml /opt/pqc/
RUN adduser -D -u 10001 probe && mkdir /out && chown probe /out
USER probe
ENTRYPOINT ["python3", "/opt/pqc/pqc_probe.py"]
CMD ["--out-dir", "/out"]
