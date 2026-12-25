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

FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
# Nothing here installs packages at run time, so the installer goes too.
RUN pip uninstall -y pip > /dev/null 2>&1; useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && install -d -o 10001 -g 10001 /var/audit
COPY --from=build /venv /venv
COPY --from=build /srv/app /srv/app
COPY images/app/public-access.yml /srv/public-access.yml
WORKDIR /srv/app
# The limiter inside the application counts per demo user, and all visitors share one, so a single
# visitor could use up everybody's allowance. The edge counts per source address instead.
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp \
    ACCESS_POLICY=/srv/public-access.yml AUDIT_LOG=/var/audit/audit.jsonl ASKDB_RATE_LIMIT=off \
    LLM_PROVIDER=anthropic ANTHROPIC_BASE_URL=http://gate:8080 ANTHROPIC_API_KEY=held-by-the-gate \
    STREAMLIT_SERVER_PORT=8501 STREAMLIT_SERVER_ADDRESS=0.0.0.0 STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_CLIENT_SHOW_ERROR_DETAILS=none STREAMLIT_SERVER_ENABLE_AGENT_API=false
USER 10001:10001
EXPOSE 8501
HEALTHCHECK --interval=5s --timeout=3s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2)"]
CMD ["streamlit", "run", "app.py"]
