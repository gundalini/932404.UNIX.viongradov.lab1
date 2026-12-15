FROM python:3-alpine
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY proxy.py /app/proxy.py
USER nobody
EXPOSE 8080
CMD ["python3", "/app/proxy.py"]
