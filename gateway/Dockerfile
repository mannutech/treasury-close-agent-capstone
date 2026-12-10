# The LLM gateway: the only image that ever holds the model API key.
# Stdlib only. It contains nothing but the gateway itself (no agent, tools or data).
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY gateway/__init__.py gateway/app.py gateway/otel.py gateway/pins.json gateway/
RUN useradd --create-home gw
USER gw
EXPOSE 8080
CMD ["python", "-m", "gateway.app"]
