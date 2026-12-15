FROM python:3-alpine
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY api.py /app/api.py
USER nobody
EXPOSE 8000
CMD ["python3", "/app/api.py"]
