FROM python:3-alpine
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY broker.py /app/broker.py
USER nobody
EXPOSE 9100
CMD ["python3", "/app/broker.py"]
