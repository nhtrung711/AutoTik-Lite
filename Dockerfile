FROM python:3.12-slim
WORKDIR /app
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw TZ=Asia/Ho_Chi_Minh PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && python -m playwright install --with-deps chromium && useradd --create-home --uid 10001 runner && mkdir -p /app/data && chown runner /app/data
COPY main.py config.json ./
COPY scripts ./scripts
USER runner
RUN python main.py --test
CMD ["python", "main.py"]

