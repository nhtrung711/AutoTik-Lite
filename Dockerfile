FROM python:3.12-slim

WORKDIR /app

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw \
    TZ=Asia/Ho_Chi_Minh \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:99

# Cài xvfb + xauth (bắt buộc cho xvfb-run) + chromium + chromedriver cho cloudflare-skip
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libatomic1 \
        xvfb \
        xauth \
        chromium \
        chromium-driver \
    && rm -rf /var/lib/apt/lists/*

# Bọc Chromium để luôn thêm --no-sandbox --disable-dev-shm-usage khi chạy trong container
# (tránh lỗi: Connection closed while reading from the driver)
RUN if [ -x /usr/bin/chromium ]; then \
        mv /usr/bin/chromium /usr/bin/chromium.real && \
        printf '#!/bin/sh\nexec /usr/bin/chromium.real --no-sandbox --disable-dev-shm-usage --disable-gpu "$@"\n' > /usr/bin/chromium && \
        chmod +x /usr/bin/chromium; \
    fi && \
    ln -sf /usr/bin/chromium /usr/bin/google-chrome && \
    ln -sf /usr/bin/google-chrome /usr/bin/google-chrome-stable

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
