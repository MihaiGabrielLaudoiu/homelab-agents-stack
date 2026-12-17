from __future__ import annotations

import argparse
import logging

from agentcore.agents.watchdog import run
from agentcore.config import Settings

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="detectar sin llamar al LLM ni a Telegram")
    parser.add_argument("--no-llm", action="store_true", help="detectar y no llamar al LLM")
    args = parser.parse_args()
    return run(Settings.from_env(), dry_run=args.dry_run, no_llm=args.no_llm)


if __name__ == "__main__":
    raise SystemExit(main())
