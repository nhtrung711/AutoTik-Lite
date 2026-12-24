"""Container-local scheduler heartbeat and standalone Northflank CMD probe."""
import os
from pathlib import Path
import sys
import tempfile
import time

PATH = Path("/tmp/autotik-heartbeat")
INTERVAL = 15
MAX_AGE = 90


class Heartbeat:
    def __init__(self, log, path=PATH):
        self.path = path
        self.log = log
        self.next_write = 0
        self.failed = False

    def tick(self):
        now = time.monotonic()
        if now < self.next_write:
            return
        first = self.next_write == 0
        self.next_write = now + INTERVAL
        try:
            # A probe must see either the old or the new timestamp, never half a write.
            temp = tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False)
            try:
                with temp:
                    temp.write(str(now).encode("ascii"))
                os.replace(temp.name, self.path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        except OSError as exc:
            if not self.failed:
                self.log("[Health] Không ghi được heartbeat:", type(exc).__name__)
            self.failed = True
        else:
            if first or self.failed:
                self.log("[Health] Heartbeat hoạt động")
            self.failed = False

    def close(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            self.log("[Health] Không xóa được heartbeat:", type(exc).__name__)


def check(path=PATH):
    try:
        stamp = float(path.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return "Missing or invalid heartbeat"
    age = time.monotonic() - stamp
    if not (stamp >= 0 and 0 <= age <= MAX_AGE):
        return "Stale or invalid heartbeat"
    return None


if __name__ == "__main__":
    error = check()
    if error:
        sys.exit(error)
    print("OK")
