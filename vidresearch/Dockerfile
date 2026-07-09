FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn

# Set WITH_WHISPER=1 at build time to bundle the local speech-to-text fallback
ARG WITH_WHISPER=0
RUN if [ "$WITH_WHISPER" = "1" ]; then pip install --no-cache-dir faster-whisper; fi

COPY . .

RUN useradd -m -u 1000 vidresearch && \
    mkdir -p /app/downloads /app/transcripts && \
    chown -R vidresearch:vidresearch /app
USER vidresearch

EXPOSE 8898

CMD ["gunicorn", "-b", "0.0.0.0:8898", "-w", "1", "--threads", "4", "--timeout", "600", "--access-logfile", "-", "app:app"]
