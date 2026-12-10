# Minimal hosted demo: approach A plus the approval queue (demo/app.py).
# No model is called and no API key is needed.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DEMO_WORKDIR=/tmp/demo
# The demo needs only the close's runtime deps; openai is for approach B and is skipped.
RUN pip install --no-cache-dir pydantic==2.14.4 pypdf==7.2.0 reportlab==5.1.2
COPY backbone backbone
COPY data data
COPY demo demo
COPY policy policy
COPY tools tools
COPY runs/final/final_report.md runs/final/final_report.md
RUN useradd --create-home app
USER app
EXPOSE 8000
CMD ["python", "-m", "demo.app"]
