FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# Run as a non-root user
RUN useradd --create-home --uid 10001 appuser
USER appuser
# Inside the container we must listen on 0.0.0.0; Cloud Run puts HTTPS in front and is the only way in.
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips="*" --no-server-header
