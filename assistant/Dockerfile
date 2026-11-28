FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py auth.py ./
COPY app ./app
ENV HOST=0.0.0.0 PORT=8000 ASSISTANT_DB=/data/assistant.db
VOLUME /data
EXPOSE 8000
CMD ["python", "server.py"]
