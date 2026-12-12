FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8092

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10002 appuser

COPY monitor.py .

USER appuser
EXPOSE 8092

CMD ["sh", "-c", "exec uvicorn monitor:app --host 0.0.0.0 --port ${PORT}"]