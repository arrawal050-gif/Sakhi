FROM python:3.11-slim

WORKDIR /app

COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt

COPY server_cloud.py user_profile.json chat_history.json tasks.json ./
COPY web ./web

RUN chmod -R 777 /app

EXPOSE 8765

CMD ["sh", "-c", "uvicorn server_cloud:app --host 0.0.0.0 --port ${PORT:-8765}"]
