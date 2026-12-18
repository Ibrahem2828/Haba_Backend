FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 api
COPY config config
COPY shop shop
COPY manage.py cycle01.json cycle02.json cycle03.json ./
USER api
EXPOSE 8000
CMD ["gunicorn","config.wsgi:application","--bind=0.0.0.0:8000","--workers=3","--timeout=45","--error-logfile=-"]
