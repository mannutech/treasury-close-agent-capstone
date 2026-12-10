# The hosted demo (demo/app.py): per-visitor sandboxes of the close, and approach B live
# through the LLM gateway (a separate service, gateway/Dockerfile). This image never holds
# a model API key; it gets only the gateway URL and token, and passes the token to the
# agent worker process alone.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DEMO_WORKDIR=/tmp/demo
RUN pip install --no-cache-dir pydantic==2.14.4 pypdf==7.2.0 reportlab==5.1.2 openai==3.65.0
COPY agent agent
COPY backbone backbone
COPY data data
COPY demo demo
COPY gateway/__init__.py gateway/otel.py gateway/
COPY policy policy
COPY tools tools
COPY runs/final/final_report.md runs/final/final_report.md
RUN useradd --create-home app
USER app
EXPOSE 8000
CMD ["python", "-m", "demo.app"]
