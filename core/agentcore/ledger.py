from __future__ import annotations

import json
import os
from datetime import datetime, timezone


class Ledger:
    def __init__(self, path: str) -> None:
        self.path = path

    def append(self, record: dict) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def spent_today(self, now: datetime | None = None) -> float:
        if not os.path.exists(self.path):
            return 0.0
        day = (now or datetime.now(timezone.utc)).date().isoformat()
        total = 0.0
        with open(self.path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if str(record.get("ts", ""))[:10] == day:
                    total += float(record.get("cost_usd", 0.0))
        return total
