FROM python:3-alpine
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY worker.py /app/worker.py
USER nobody
CMD ["python3", "/app/worker.py"]
