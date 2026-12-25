FROM docker.io/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8090

WORKDIR /app

COPY api-gateway-mobile/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY api-gateway-mobile/main.py .
COPY gateway-shared/orchestration orchestration

RUN useradd --create-home --uid 10001 appuser
USER 10001

EXPOSE 8090

# El puerto sale de PORT (contrato 8.5); exec para que uvicorn reciba las señales.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
