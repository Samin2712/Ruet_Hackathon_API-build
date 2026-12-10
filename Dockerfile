FROM python:3.12-slim
WORKDIR /srv/night-watch
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home nightwatch
COPY app/ app/
COPY tests/golden/rules.jsonl tests/golden/rules.jsonl
USER nightwatch
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --timeout-keep-alive 30"]
