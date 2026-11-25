FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "webrouter[search,extract,research]>=0.12.0" fastapi uvicorn
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /app/data
ENV DOSSIER_DATA_DIR=/app/data
ENV PORT=8080
EXPOSE 8080
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
