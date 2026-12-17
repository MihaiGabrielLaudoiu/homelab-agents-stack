FROM debian:bookworm-slim

ENV HERMES_HOME=/home/hermes/.hermes \
    PATH="/home/hermes/.local/bin:${PATH}"

RUN apt-get update \
  && apt-get install -y --no-install-recommends git curl ca-certificates sudo procps \
       tesseract-ocr tesseract-ocr-spa openssh-client perl \
  && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --shell /bin/bash hermes \
  && echo "hermes ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers

USER hermes
WORKDIR /home/hermes

RUN curl -fsSL https://hermes-agent.nousresearch.com/install.sh -o /tmp/install.sh \
  && bash /tmp/install.sh --skip-browser --skip-computer-use \
  && rm /tmp/install.sh

# sync_back tar'd the whole remote ~/.hermes (tools/ + hermes-agent/, ~2.6GB) on every
# terminal-tool teardown over SSH, blowing past the 120s download timeout and retrying
# 3x (~6min dead) on every call. Only skills/credentials/cache are ever read back by
# _apply_staged_file (see iter_sync_files), so scope the tar to those subdirs.
COPY --chown=hermes:hermes patch-sync-back.pl /home/hermes/patch-sync-back.pl
RUN perl /home/hermes/patch-sync-back.pl && rm /home/hermes/patch-sync-back.pl

CMD ["sleep", "infinity"]
