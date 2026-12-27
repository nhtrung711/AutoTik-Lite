FROM docker.io/tailscale/tailscale:stable AS tailscale

FROM python:3.12-slim

WORKDIR /app

ENV AUTOTIK_BROWSER_ENGINE=seleniumbase \
    TZ=Asia/Ho_Chi_Minh \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && \
    apt-get install -y --no-install-recommends libatomic1 ca-certificates chromium chromium-driver fonts-liberation && \
    rm -rf /var/lib/apt/lists/*

COPY --from=tailscale /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
RUN tailscale version && tailscaled --version

COPY requirements-server.txt .

RUN --mount=type=secret,id=pip_ca \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi; \
    pip install --no-cache-dir -r requirements-server.txt && pip check

RUN useradd --create-home --uid 10001 runner && \
    mkdir -p /app/data /app/downloaded_files && \
    chown runner /app/data /app/downloaded_files

# Use the matched Debian driver offline, even when SeleniumBase detects Chromium.
ENV SE_OFFLINE=true
RUN ln -s /usr/bin/chromedriver "$(python -c 'import seleniumbase.drivers as d;print(d.__path__[0])')/chromedriver"
COPY --chmod=755 chromium.sh /usr/local/bin/chromium
COPY sb_runtime.py main.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json entrypoint.sh ./
COPY scripts ./scripts

RUN chmod 755 scripts entrypoint.sh && chmod 644 sb_runtime.py main.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json scripts/*.js scripts/bundle.py

USER runner

RUN --network=none python main.py --test
COPY --chmod=644 tik.py tests/test_tik.py ./
RUN --network=none AUTOTIK_SITE=tikfollowers.com python tik.py --test && \
    AUTOTIK_SITE=tikfames.com python tik.py --test && python test_tik.py

ENV AUTOTIK_HEARTBEAT=1

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "tik.py"]
