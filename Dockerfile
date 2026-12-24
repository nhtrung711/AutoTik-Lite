FROM python:3.12-slim

WORKDIR /app

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-patchright \
    TZ=Asia/Ho_Chi_Minh \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Cài đặt các thư viện hệ thống cần thiết cho Chromium (dùng bởi cả Playwright và Patchright)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libnspr4 \
        libnss3 \
        libdbus-1-3 \
        libatk1.0-0 \
        libatk-bridge2.0-0 \
        libcups2 \
        libxkbcommon0 \
        libatspi2.0-0 \
        libxcomposite1 \
        libxdamage1 \
        libxfixes3 \
        libxrandr2 \
        libgbm1 \
        libcairo2 \
        libpango-1.0-0 \
        libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

# Cài đặt Python packages (bao gồm patchright) và Chromium của Patchright
RUN pip install --no-cache-dir -r requirements.txt && \
    patchright install chromium

RUN useradd --create-home --uid 10001 runner && \
    mkdir -p /app/data && \
    chown runner /app/data

COPY main.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json ./
COPY scripts ./scripts

RUN chmod 755 scripts && \
    chmod 644 main.py discord_notify.py discord_channels.py coordinator.py heartbeat.py monitoring.py config.json scripts/*.js scripts/bundle.py

USER runner

# Kiểm thử ngoại tuyến để đảm bảo Patchright hoạt động (không cần màn hình)
RUN python main.py --test

ENV AUTOTIK_HEARTBEAT=1

CMD ["python", "main.py"]
