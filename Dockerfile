FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY serve.py storage.py sheets.py index.html ./
# The host sets PORT. MONGODB_URI and DASHBOARD_PASSWORD come from the host's environment settings.
CMD ["python", "serve.py"]
