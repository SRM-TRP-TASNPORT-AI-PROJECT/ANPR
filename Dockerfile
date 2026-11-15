FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    ANPR_DB_PATH=/tmp/anpr.db \
    ANPR_RECOGNITION_BACKEND=mock

WORKDIR /app
COPY requirements.txt pyproject.toml LICENSE ./
COPY app ./app
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

# This is a demo container: /tmp is ephemeral and does not provide
# durable event storage. Replace the SQLite adapter before real use.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
