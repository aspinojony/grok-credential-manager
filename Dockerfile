FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY run.py .

ENV HOST=0.0.0.0 \
    PORT=8787 \
    DATA_DIR=/data \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 8787

# Mint/browser automation is not available in the slim image.
# Use host install for OAuth mint; container is for pool sync/refresh/UI.
CMD ["python", "run.py"]
