FROM python:3.11-slim-bookworm

# ffmpeg gives us ffprobe, which the bot uses to read audio/subtitle/quality info
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /fwdbot
COPY requirements.txt .
RUN pip3 install -U pip && pip3 install -U -r requirements.txt

# Use THIS repo's code (the old start.sh cloned the upstream repo instead)
COPY . .
CMD ["/bin/bash", "/fwdbot/start.sh"]
