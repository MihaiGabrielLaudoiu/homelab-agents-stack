from __future__ import annotations

from datetime import datetime, time

# Local-time windows where scheduled work must not run: daily reboot,
# Duplicati backup, and Watchtower updates.
SUPPRESSION_WINDOWS = (
    (time(1, 45), time(2, 30)),
    (time(2, 50), time(3, 30)),
    (time(4, 50), time(5, 30)),
)


def in_suppression(now: datetime) -> bool:
    current = now.time()
    return any(start <= current < end for start, end in SUPPRESSION_WINDOWS)
