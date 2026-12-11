FROM node:22-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv libglib2.0-0 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

COPY atelier_agent/pi/package.json atelier_agent/pi/package-lock.json atelier_agent/pi/
RUN cd atelier_agent/pi && npm ci --ignore-scripts

COPY . .

ENV PATH="/opt/venv/bin:$PATH" \
    ATELIER_DATA_DIR=/data \
    PYTHONUNBUFFERED=1

CMD ["python", "bot.py"]
