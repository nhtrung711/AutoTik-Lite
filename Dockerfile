FROM docker.io/tailscale/tailscale:stable AS tailscale

FROM python:3.12-slim

WORKDIR /app

ENV TZ=Asia/Ho_Chi_Minh \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TIK_HEADLESS=1 \
    TURNSTILE_SOLVER=browser

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        chromium chromium-driver xvfb xauth \
        libatomic1 ca-certificates fonts-liberation curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=tailscale /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
RUN tailscale version && tailscaled --version

# Bọc chromium để luôn thêm --no-sandbox khi chạy dưới UID thường
RUN mv /usr/bin/chromium /usr/bin/chromium.real && \
    printf '#!/bin/sh\nexec /usr/bin/chromium.real --no-sandbox --disable-dev-shm-usage --disable-gpu "$@"\n' > /usr/bin/chromium && \
    chmod +x /usr/bin/chromium && \
    ln -sf /usr/bin/chromium /usr/bin/google-chrome && \
    ln -sf /usr/bin/chromium /usr/bin/google-chrome-stable

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home --uid 10001 runner && \
    mkdir -p /app/data && \
    chown runner /app/data

COPY main.py tik_worker.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json entrypoint.sh ./
COPY scripts ./scripts

RUN chmod 755 scripts entrypoint.sh && \
    chmod 644 main.py tik_worker.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json scripts/*.js scripts/bundle.py

USER runner

RUN python main.py --test

ENV AUTOTIK_HEARTBEAT=1

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "main.py"]
