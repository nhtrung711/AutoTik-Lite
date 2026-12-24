FROM python:3.12-slim

WORKDIR /app

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw \
    TZ=Asia/Ho_Chi_Minh \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:99

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libatomic1 \
        chromium \
        chromium-driver \
        xvfb \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt && \
    python -m playwright install --with-deps chromium

RUN useradd --create-home --uid 10001 runner && \
    mkdir -p /app/data && \
    chown runner /app/data

COPY main.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json ./
COPY scripts ./scripts

RUN chmod 755 scripts && \
    chmod 644 main.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json scripts/*.js scripts/bundle.py

USER runner

RUN python main.py --test

ENV AUTOTIK_HEARTBEAT=1

CMD ["xvfb-run", "-a", "python", "main.py"]
