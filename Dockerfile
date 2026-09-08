FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# El bot no expone puerto; el MCP escucha en $PORT (default 8000).
EXPOSE 8000

CMD ["python", "run.py"]
