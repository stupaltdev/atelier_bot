FROM python:3.12-slim-bookworm

# Node >= 22.13 for the pi runtime (@punch-bot/cli)
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm

# OpenCV runtime libraries and the restricted shell's sandbox library and utilities.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libglib2.0-0 libgl1 \
      libseccomp2 bc binutils bsdextrautils ncal file \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY atelier_agent/pi/package.json atelier_agent/pi/package-lock.json ./atelier_agent/pi/
RUN cd atelier_agent/pi && npm ci --ignore-scripts

COPY . .

ENV PYTHONUNBUFFERED=1 \
    ATELIER_DATA_DIR=/data

CMD ["python", "bot.py"]
