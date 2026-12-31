FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY jifeline_bridge/ ./jifeline_bridge/
USER 1000:1000
EXPOSE 8081
CMD ["uvicorn", "jifeline_bridge.app:app", "--host", "0.0.0.0", "--port", "8081", "--no-access-log", "--no-proxy-headers"]
