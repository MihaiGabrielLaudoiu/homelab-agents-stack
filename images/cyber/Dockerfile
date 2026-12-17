FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
     bash curl jq nmap dnsutils whois netcat-openbsd tcpdump yara ca-certificates \
  && rm -rf /var/lib/apt/lists/* \
  && useradd -m -u 1000 student

COPY services/cyber_runner/app.py /app/app.py

USER 1000
WORKDIR /app
CMD ["python", "/app/app.py"]
