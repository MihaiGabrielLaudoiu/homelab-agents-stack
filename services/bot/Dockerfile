FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
  && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-spa openssh-client poppler-utils ffmpeg \
  && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --shell /bin/bash agent

COPY core/ /app/core/
RUN pip install "/app/core[dev]"

COPY services/bot/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

COPY services/ /app/services/

CMD ["python", "-m", "agentcore.smoke"]
