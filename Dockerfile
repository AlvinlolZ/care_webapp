FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
RUN useradd --create-home care && chown care /srv
USER care

EXPOSE 8000
# ponytail: one worker = one shared DB pool. Add --workers N if CPU-bound
# (each worker gets its own pool of up to 40 connections).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
