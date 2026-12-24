"""Local worker observations. No network requests, scheduler controls or browser actions."""
from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic, time

DAYS = 14
FIELDS = ("ok", "errors", "failed", "popup", "after_ok")
SNAPSHOT_BYTES = 64 * 1024
POPUP_BYTES = 4096
POPUP_TTL = 7 * 86400
WAIT_STEPS = ("Chờ lượt tiếp theo", "Chờ lịch chung")


def alert_seconds():
    try:
        minutes = int(os.getenv("TG_STALL_MINUTES", "30"))
    except ValueError:
        minutes = -1
    return (minutes if 0 <= minutes <= 1440 else 30) * 60


def today():
    return datetime.now().date().isoformat()


class LogBudget:
    """Bound UTF-8 output per worker even if a page emits repeated warnings."""

    def __init__(self):
        self.lock = Lock()
        self.times = deque()
        self.skipped = 0

    def line(self, text):
        with self.lock:
            return self._line(text)

    def _line(self, text):
        now = monotonic()
        while self.times and self.times[0] <= now - 60:
            self.times.popleft()
        if len(self.times) >= 120:
            self.skipped += 1
            return None
        self.times.append(now)
        if self.skipped:
            text = f"[Log] Đã gộp {self.skipped} dòng · " + text
            self.skipped = 0
        return text.replace("\r", " ").replace("\n", " ").encode("utf8", "replace")[:1024].decode("utf8", "ignore")


def diagnostic(path, data, log, limit=SNAPSHOT_BYTES):
    """Drop oldest history first. Never truncate JSON or modify the live state."""
    doc = dict(data)
    for k, value in doc.items():
        if isinstance(value, str):
            doc[k] = value[:512]
    history = doc.pop("history", None)
    if isinstance(history, list):
        doc["history"] = history[-100:]
    while True:
        blob = json.dumps(doc, ensure_ascii=False).encode("utf8", "replace")
        if len(blob) <= limit:
            break
        if not doc.get("history"):
            log("[Diag] Bỏ qua bản ghi quá lớn", path.name)
            return
        doc["history"].pop(0)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_bytes(blob)
        tmp.replace(path)
    except OSError as exc:
        log("[Diag] Không lưu được", path.name, type(exc).__name__)


def prune(folder, names, now, log):
    # Only our exact filenames. Never walk a profile, a volume or an arbitrary tree.
    for subdir, limit in (("popups", POPUP_BYTES), ("", SNAPSHOT_BYTES)):
        root = folder / subdir
        if root.is_symlink():
            continue
        for name in names:
            for suffix in (".json", ".tmp"):
                path = root / (name + suffix)
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    stat = path.stat()
                    if stat.st_size > limit or now - stat.st_mtime > POPUP_TTL:
                        path.unlink()
                except OSError as exc:
                    log("[Diag] Không dọn được", path.name, type(exc).__name__)


def private_group(root=Path("/sys/fs/cgroup"), proc=Path("/proc")):
    """Avoid host or parent totals when the runtime shares a cgroup namespace."""
    try:
        current = (proc / "self/cgroup").read_text().splitlines()
        v2 = next((s[3:] for s in current if s.startswith("0::")), None)
        if v2 is not None:
            if ".." in Path(v2).parts:
                return None
            root = root / v2.lstrip("/")
            groups = [root]
        else:
            groups = [root/"cpuacct", root/"memory"]
        for group in groups:
            # A zero denotes a task outside the visible PID namespace.
            pids = (group / "cgroup.procs").read_text().split()
            if not pids or "0" in pids or str(os.getpid()) not in pids:
                return None
        return root
    except (OSError, ValueError):
        return None


def worker_usage(proc=Path("/proc")):
    """Linux fallback. Count the worker, its descendants and reaped CPU time."""
    table = {}
    for path in proc.glob("[0-9]*/stat"):
        try:
            fields = path.read_bytes().rsplit(b") ", 1)[1].split()
            # fields start at state (#3), ppid (#4), CPU (#14..17), RSS (#24).
            table[int(path.parent.name)] = (int(fields[1]), sum(map(int, fields[11:15])), int(fields[21]))
        except (OSError, IndexError, ValueError):
            continue  # A browser child can exit between listing and reading.
    root = os.getpid()
    if root not in table:
        raise ValueError
    children = {}
    for pid, (parent, _, _) in table.items():
        children.setdefault(parent, []).append(pid)
    pending, seen = [root], set()
    ticks = pages = 0
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        ticks += table[pid][1]
        pages += table[pid][2]
        pending.extend(children.get(pid, []))
    return ticks / os.sysconf("SC_CLK_TCK"), pages * os.sysconf("SC_PAGE_SIZE")


class Resources:
    """Use container counters when isolated, otherwise explicitly label process RSS."""
    def __init__(self, root=None):
        self.root = private_group() if root is None else root
        self.started = monotonic()
        self.previous = None
        self.last = None
        self.cached = ""

    def read(self, name):
        return (self.root / name).read_text(encoding="ascii").strip()

    def cpu(self):
        if (self.root / "cpu.stat").exists():
            stat = dict(line.split() for line in self.read("cpu.stat").splitlines())
            usage = int(stat["usage_usec"]) / 1e6
            quota, period = self.read("cpu.max").split()
            return usage, 0 if quota == "max" else int(quota) / int(period)
        usage = int(self.read("cpuacct/cpuacct.usage")) / 1e9
        return usage, int(self.read("cpu/cpu.cfs_quota_us")) / int(self.read("cpu/cpu.cfs_period_us"))

    def sample(self):
        now = monotonic()
        if self.last is not None and now - self.last < 15:
            return self.cached
        cpu = ram = "—"
        try:
            if self.root is None:
                used, rss = worker_usage()
                quota = 0
                ram = f"{rss//1048576} MiB RSS"
            else:
                used, quota = self.cpu()
            if self.previous and used >= self.previous[1]:
                cores = (used - self.previous[1]) / (now - self.previous[0])
                cpu = f"{cores/quota:.0%}" if quota > 0 else f"{cores:.2f} vCPU"
            self.previous = now, used
        except (OSError, ValueError, KeyError, ZeroDivisionError, OverflowError):
            self.previous = None
        if self.root is not None:
            try:
                if (self.root / "memory.current").exists():
                    mem, limit = self.read("memory.current"), self.read("memory.max")
                else:
                    mem = self.read("memory/memory.usage_in_bytes")
                    limit = self.read("memory/memory.limit_in_bytes")
                ram = str(int(mem) // 1048576)
                if limit != "max" and 0 < int(limit) < 2**60:
                    ram += f"/{int(limit)//1048576}"
                ram += " MiB"
            except (OSError, ValueError):
                ram = "—"
        hours, minutes = divmod(int((now - self.started) // 60), 60)
        source = "Tiến trình · " if self.root is None and ram != "—" else ""
        self.cached = f"{source}CPU {cpu} · RAM {ram} · Uptime {hours}h{minutes:02}m"
        self.last = now
        return self.cached


class Daily:
    """Persist observed counter deltas, never whole cumulative totals."""
    def __init__(self, folder, log):
        self.path = folder / "daily.json"
        self.log = log
        self.days = {}
        self.write_failed = False
        try:
            if self.path.stat().st_size > 128 * 1024:
                raise ValueError
            raw = json.loads(self.path.read_text(encoding="utf8"))
            if not isinstance(raw, dict):
                raise ValueError
            for day, row in raw.items():
                if not isinstance(row, dict) or not isinstance(row.get("jobs"), dict):
                    raise ValueError
                if type(row.get("restarts")) is not int or len(row["jobs"]) > 6:
                    raise ValueError
                for stats in row["jobs"].values():
                    if not isinstance(stats, dict) or any(type(stats.get(k)) is not int or not 0 <= stats[k] < 10**18 for k in FIELDS):
                        raise ValueError
            self.days = raw
        except FileNotFoundError:
            pass
        except (ValueError, OSError, RecursionError):
            log("[Stats] Không đọc được daily.json, bắt đầu thống kê mới")
        restart = bool(self.days)
        self.current()["restarts"] += int(restart)
        self.flush()

    def current(self):
        day = today()
        row = self.days.setdefault(day, {"restarts": 0, "jobs": {}})
        if len(self.days) > DAYS:
            for old in sorted(k for k in self.days if k != day)[:len(self.days) - DAYS]:
                del self.days[old]
        return row

    def add(self, key, **counts):
        stats = self.current()["jobs"].setdefault(key, dict.fromkeys(FIELDS, 0))
        for name, n in counts.items():
            stats[name] += n
        self.flush()

    def flush(self):
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.days, ensure_ascii=False), encoding="utf8")
            tmp.replace(self.path)
            self.write_failed = False
        except OSError as exc:
            if not self.write_failed:
                self.log("[Stats] Không lưu được daily.json", type(exc).__name__)
            self.write_failed = True

    def summary(self):
        row = self.current()
        counts = {k: sum(s[k] for s in row["jobs"].values()) for k in FIELDS}
        return (f"Hôm nay · OK {counts['ok']} · Lỗi bước {counts['errors']} · Lượt lỗi {counts['failed']}\n"
                f"Popup chặn {counts['popup']} · Sau OK {counts['after_ok']} · Restart {row['restarts']}")


class Monitor:
    def __init__(self, folder, data, queue, log):
        self.daily = Daily(folder, log)
        self.log = log
        self.data = data
        self.resources = Resources()
        self.threshold = alert_seconds()
        self.since = {}
        self.notified = set()
        self.retry_at = 0
        self.highs = {}
        for job in queue:
            key = job["key"]
            entry = data[key]
            self.reset(key, entry.get("due", 0) if entry.get("step") in WAIT_STEPS else 0)

    def reset(self, key, due=0):
        self.since[key] = monotonic() + max(0, (due or 0) - time())
        self.highs[key] = {}
        self.notified.discard(key)

    def progress(self, key, step, pct):
        # Opening another tab, repeating a retry or returning to an old percentage
        # cannot postpone a warning indefinitely.
        if not step.startswith(("Đang quét", "Đang gửi", "Chọn tài khoản", "Chờ web xác nhận")):
            return
        if pct > self.highs[key].get(step, -1):
            self.highs[key][step] = pct
            self.since[key] = monotonic()
            self.notified.discard(key)

    def observe(self, item, status, step, progress):
        key = item["job"]["key"]
        self.progress(key, step, progress)
        counts = {}
        for field in ("ok", "errors"):
            value = status.get(field)
            if type(value) is not int:
                continue
            counters = item.setdefault("counters", {})
            prior = counters.get(field, value)
            counters[field] = value
            if value > prior:
                counts[field] = value - prior
        if counts:
            self.daily.add(key, **counts)
            if "errors" in counts:
                self.log(key, "Lỗi bước tạm thời", "+" + str(counts["errors"]))
            if "ok" in counts:
                self.reset(key)
                item["confirmed"] = True

    def finish(self, item, entry, reason):
        key = item["job"]["key"]
        if entry["paused"] or reason == "Đã dừng":
            self.reset(key)
            return
        if "due" in item:
            self.reset(key, entry["due"])
        if item.get("after_ok"):
            entry["outcome"] = "Popup sau xác nhận"
            self.daily.add(key, after_ok=1)
        elif item.get("confirmed"):
            entry["outcome"] = "Đã xác nhận"
        elif item.get("popup_seen") and "due" not in item:
            entry["outcome"] = "Popup chặn lượt"
            self.daily.add(key, popup=1)
        elif "due" not in item:
            entry["outcome"] = "Lượt lỗi"
            self.daily.add(key, failed=1)

    def stalled(self):
        if not self.threshold:
            return []
        now, wall = monotonic(), time()
        late = []
        for key, start in self.since.items():
            entry = self.data[key]
            if entry.get("paused"):
                self.reset(key)
            elif (entry.get("due") or 0) <= wall and now - start >= self.threshold:
                late.append(key)
        return late
