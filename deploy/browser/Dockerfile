FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99

# Small headed Chromium on Xvfb with CDP + x11vnc + noVNC.
# Chromium runs as uid 1000 (browser) with --no-sandbox: Docker's default
# seccomp profile blocks unprivileged CLONE_NEWUSER, so the Chromium sandbox
# cannot start; the container is confined to browser_net behind the
# DOCKER-USER firewall and only serves CDP/noVNC on loopback/tailnet.
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
     chromium \
     xvfb \
     x11vnc \
     novnc \
     websockify \
     socat \
     fonts-liberation \
     fonts-noto-color-emoji \
     ca-certificates \
     curl \
     procps \
     tini \
  && rm -rf /var/lib/apt/lists/* \
  && useradd --create-home --uid 1000 --shell /bin/bash browser

COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/entrypoint.sh

USER browser
WORKDIR /home/browser

EXPOSE 9222 6080
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
