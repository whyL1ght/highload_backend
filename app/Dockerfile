FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
# 2 sync-ish workers x 8 threads: the service is I/O bound (Redis/DB)
CMD ["gunicorn", "-w", "2", "--threads", "8", "-b", "0.0.0.0:8000", "app:app"]
