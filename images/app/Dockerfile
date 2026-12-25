# syntax=docker/dockerfile:1
# The deployed application, unchanged, from its public repository at a fixed commit.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS build
ARG APP_REPO
ARG APP_COMMIT
ADD ${APP_REPO}#${APP_COMMIT} /src
COPY requirements/app.lock /tmp/app.lock
RUN python -m venv --without-pip /venv \
 && pip --python /venv/bin/python install --no-cache-dir --no-deps --require-hashes --only-binary=:all: -r /tmp/app.lock
WORKDIR /srv/app
RUN cp -r /src/app.py /src/askdb /src/semantic /src/scripts /src/.streamlit /src/LICENSE . \
 && /venv/bin/python scripts/build_sample_db.py > /dev/null \
 && rm -r scripts semantic/adventureworks* \
 && /venv/bin/python -m compileall -q askdb
COPY images/minimal_rootfs.py /tmp/
RUN python /tmp/minimal_rootfs.py /venv && install -d -o 10001 -g 10001 /rootfs/var/audit

FROM scratch
COPY --from=build /rootfs /
COPY --from=build /venv /venv
COPY --from=build /srv/app /srv/app
COPY images/app/public-access.yml /srv/public-access.yml
COPY images/app/observe.py /srv/observe.py
COPY services/common /srv/common
WORKDIR /srv/app
# The limiter inside the application counts per demo user, and all visitors share one, so a single
# visitor could use up everybody's allowance. The edge counts per source address instead.
# The numeric libraries start one thread per processor they see. Fixed, the image behaves the same on
# a large workstation and on half a processor in the cloud.
ENV OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHON_CPU_COUNT=2
# The database may use a gigabyte by default, which is all the memory the whole task has. The data is 2 MB.
ENV DUCKDB_MEMORY_LIMIT=256MB DUCKDB_TEMP_LIMIT=64MB
ENV PATH=/venv/bin:/usr/local/bin LANG=C.UTF-8 PYTHONPATH=/srv:/srv/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    ACCESS_POLICY=/srv/public-access.yml AUDIT_LOG=/var/audit/audit.jsonl ASKDB_RATE_LIMIT=off \
    LLM_PROVIDER=anthropic ANTHROPIC_BASE_URL=http://gate:8080 ANTHROPIC_API_KEY=held-by-the-gate \
    STREAMLIT_SERVER_PORT=8501 STREAMLIT_SERVER_ADDRESS=0.0.0.0 STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_CLIENT_SHOW_ERROR_DETAILS=none STREAMLIT_SERVER_ENABLE_AGENT_API=false
# Fargate gives a shared folder the owner and rights it has in the image, but only if it is declared here.
VOLUME ["/var/audit", "/tmp"]
USER 10001:10001
EXPOSE 8501 9101
HEALTHCHECK --interval=5s --timeout=3s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2)"]
CMD ["python", "/srv/observe.py", "app.py"]
