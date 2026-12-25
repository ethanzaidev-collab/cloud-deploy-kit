# syntax=docker/dockerfile:1
# The edge, the gate and the archiver. Same base and libraries, final images with only their own code.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS build
COPY requirements/services.lock /tmp/services.lock
RUN python -m venv --without-pip /venv \
 && pip --python /venv/bin/python install --no-cache-dir --no-deps --require-hashes --only-binary=:all: -r /tmp/services.lock
COPY images/minimal_rootfs.py /tmp/
RUN python /tmp/minimal_rootfs.py /venv && install -d -o 10001 -g 10001 /rootfs/srv/bucket

FROM scratch AS base
COPY --from=build /rootfs /
COPY --from=build /venv /venv
ENV PATH=/venv/bin:/usr/local/bin LANG=C.UTF-8 PYTHONPATH=/srv PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
WORKDIR /srv
COPY services/common /srv/common
USER 10001:10001

FROM base AS edge
COPY services/edge /srv/edge
EXPOSE 8000 9100
HEALTHCHECK --interval=5s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["python", "-m", "edge.app"]

FROM base AS archive
COPY services/archive /srv/archive
CMD ["python", "-m", "archive.run"]

FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS offline
ARG APP_REPO
ARG APP_COMMIT
# The application's own offline stand-in, from the same commit as the application image.
ADD ${APP_REPO}#${APP_COMMIT}:askdb /tmp/askdb
RUN install -d /askdb && install -m 644 /tmp/askdb/__init__.py /tmp/askdb/llm.py /askdb/

FROM base AS gate
COPY --from=offline /askdb /srv/askdb
COPY services/gate /srv/gate
EXPOSE 8080 9100
HEALTHCHECK --interval=5s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]
CMD ["python", "-m", "gate.app"]
