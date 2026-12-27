"""AutoTik Lite (HTTP worker). Python 3.10+. Không dùng Playwright.
Dùng HTTP requests + Turnstile solver (nodriver/SeleniumBase/CapSolver).
"""
import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import signal
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from contextlib import contextmanager

from coordinator import connect
from heartbeat import Heartbeat
import monitoring
import discord_notify
import discord_channels

import tik_worker

ROOT = Path(__file__).resolve().parent

SITES = ("tikfollowers.com", "tikfames.com")
SERVICES = ("follow", "likes", "views", "shares", "favorites", "comments")
PATHS = {
    "follow":    ("free-tiktok-followers", "free-tiktok-fans"),
    "likes":     ("free-tiktok-like", "free-tiktok-likes"),
    "views":     ("free-tiktok-video-views", "free-tiktok-video-views"),
    "shares":    ("free-tiktok-video-shares", "free-tiktok-video-shares"),
    "favorites": ("free-tiktok-video-saves", "free-tiktok-favorites"),
    "comments":  ("free-tiktok-comments", "free-tiktok-video-comments"),
}
KIND_MAP = {
    "follow":    "followers",
    "likes":     "likes",
    "views":     "views",
    "shares":    "shares",
    "favorites": "favorites",
    "comments":  "comments",
}
SITE_MAP = {
    "tikfollowers.com": "tikfollowers",
    "tikfames.com":     "tikfames",
}

PAUSE = 5
SECURITY_RECHECK = 15 * 60
HARD_LIMIT = 180
MAX_WAIT_SECONDS = 24 * 3600
FIELDS = ("step", "metric", "ok", "errors", "last", "alert", "info", "reloads")

TG_ACTIVE_INTERVAL = 30.0
TG_IDLE_INTERVAL = 120.0
TG_MIN_GAP = 15.0
TG_HEARTBEAT = 300.0
TG_STOP_TIMEOUT = TG_MIN_GAP + 8.0
_tg_blocked_until = 0.0
_tg_next_write = 0.0
_tg_wait_file = None

_log_budget = monitoring.LogBudget()


def log(*items):
    line = _log_budget.line(" ".join(map(str, items)))
    if line is not None:
        print(datetime.now().strftime("%H:%M:%S"), line, flush=True)


# ================= Telegram helpers =================
def _tg_service_name():
    return (os.getenv("SERVICE_NAME", "").strip() or os.getenv("AUTOTIK_SITE", "").strip() or "AutoTik")[:80]


def telegram_enabled():
    if not discord_notify.enabled("TG_ENABLED"):
        return False
    token = os.getenv("TG_BOT_TOKEN", "")
    chat = os.getenv("TG_CHAT_ID", "")
    if token.strip() and chat.strip():
        return True
    if token or chat:
        log("[TG] Cấu hình thiếu hoặc trống, tắt Telegram cho phiên này")
    return False


def _tg_scope():
    token = os.getenv("TG_BOT_TOKEN", "").strip()
    chat = os.getenv("TG_CHAT_ID", "").strip()
    return hashlib.sha256(f"{token}\0{chat}".encode()).hexdigest()


def _tg_deadline(epoch):
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def _tg_restore(folder):
    global _tg_wait_file, _tg_blocked_until
    _tg_wait_file = folder / "tg_cooldown.json"
    _tg_blocked_until = 0.0
    try:
        state = json.loads(_tg_wait_file.read_text(encoding="utf8"))
        if not isinstance(state, dict):
            raise ValueError
        if state["scope"] != _tg_scope():
            return
        until = state["until"]
        if type(until) not in (float, int) or not math.isfinite(until) or until <= 0:
            raise ValueError
        stamp = _tg_deadline(until)
    except FileNotFoundError:
        return
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        log("[TG] Không đọc được tg_cooldown.json", type(exc).__name__)
        return
    remaining = max(0, until - time.time())
    _tg_blocked_until = time.monotonic() + remaining
    log("[TG] Khôi phục mốc chờ HTTP 429", stamp, "· còn", math.ceil(remaining), "giây")


def _tg_defer(method, body):
    global _tg_blocked_until
    try:
        retry = int(json.loads(body)["parameters"]["retry_after"])
        if retry < 1:
            raise ValueError
        until = time.time() + retry + 1
        stamp = _tg_deadline(until)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        retry = 60
        until = time.time() + retry + 1
        stamp = _tg_deadline(until)
    _tg_blocked_until = time.monotonic() + retry + 1
    log("[TG] HTTP 429", method, "· chờ", retry + 1, "giây · thử lại từ", stamp)
    if _tg_wait_file is not None:
        try:
            save(_tg_wait_file, {"scope": _tg_scope(), "until": until})
        except OSError as exc:
            log("[TG] Không lưu được tg_cooldown.json, vẫn chờ trong RAM", type(exc).__name__)


def _tg_recovered(method):
    global _tg_blocked_until
    if not _tg_blocked_until:
        return
    _tg_blocked_until = 0.0
    log("[TG] Đã phục hồi sau HTTP 429 ·", method)
    if _tg_wait_file is not None:
        try:
            _tg_wait_file.unlink(missing_ok=True)
        except OSError as exc:
            log("[TG] Không xóa được tg_cooldown.json", type(exc).__name__)


def _tg_call_sync(method, payload):
    global _tg_next_write
    token = (os.getenv("TG_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TG_CHAT_ID") or "").strip()
    now = time.monotonic()
    if not discord_notify.enabled("TG_ENABLED") or not token or not chat_id or now < _tg_blocked_until:
        return "skip", None
    writing = method in ("sendMessage", "editMessageText")
    if writing:
        if now < _tg_next_write:
            return "skip", None
        _tg_next_write = now + TG_MIN_GAP
    body = dict(payload, chat_id=chat_id)
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            if not result.get("ok"):
                log("[TG] Telegram từ chối", method)
                return "error", None
            if writing:
                _tg_recovered(method)
            return "ok", result
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        low = err_body.lower()
        if exc.code == 429:
            _tg_defer(method, err_body)
            return "retry", None
        if exc.code == 400 and "message is not modified" in low:
            _tg_recovered(method)
            return "unchanged", None
        if exc.code == 400 and any(k in low for k in (
            "message to edit not found", "message_id_invalid", "message can't be edited"
        )):
            return "missing", None
        log("[TG] Lỗi HTTP", exc.code)
        return "error", None
    except Exception as exc:
        log("[TG] Không gửi được:", type(exc).__name__)
        return "error", None


def send_telegram_sync(message, silent=False):
    status, res = _tg_call_sync("sendMessage", {
        "text": f"[{_tg_service_name()}] {message}",
        "disable_notification": silent,
    })
    if status == "ok":
        return (res or {}).get("result", {}).get("message_id")
    return None


def _progress_bar(metric):
    text = (metric or "").strip()
    match = re.search(r"(\d{1,3})%", text)
    if match:
        pct = max(0, min(100, int(match.group(1))))
        filled = round(pct / 10)
        return f"[{'█' * filled}{'░' * (10 - filled)}] {pct}%"
    return text


class TelegramDashboard:
    """One writer for Discord and its optional Telegram fallback."""

    def __init__(self, folder, sites, queue, data, monitor=None, discord=None):
        self.discord = discord
        self.next_discord = 0
        self.telegram = telegram_enabled()
        self.last_channel = None
        self.monitor = monitor
        self.state_path = folder / "tg_dashboard.json"
        self.sites = list(sites)
        self.queue = queue
        self.data = data
        self.active = set()
        self.chat_id = (os.getenv("TG_CHAT_ID") or "").strip()
        self.msg_id = self._load_msg_id()
        self.last_signature = None
        self.last_check = None
        self.was_active = False
        self.last_sent = 0.0
        self.stopping = False
        self.wake = asyncio.Event()

    def _load_msg_id(self):
        try:
            if self.state_path.exists():
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                if saved.get("chat_id") == self.chat_id and isinstance(saved.get("message_id"), int):
                    return saved["message_id"]
        except Exception:
            pass
        return None

    def _save_msg_id(self):
        try:
            save(self.state_path, {"chat_id": self.chat_id, "message_id": self.msg_id})
        except OSError as exc:
            log("[TG] Không lưu được ID bảng điều khiển:", type(exc).__name__)

    def start_job(self, key, entry):
        entry["step"] = "Mở trang"
        entry["metric"] = ""
        entry["alert"] = ""
        self.active.add(key)
        self.wake.set()

    def finish_job(self, key):
        self.active.discard(key)
        self.wake.set()

    def ping(self):
        self.wake.set()

    def render(self, stopped=False, *, signature=False):
        name = _tg_service_name()
        sites_str = ", ".join(self.sites)
        title = f"📊 [{name}]" if name == sites_str else f"📊 [{name}] · {sites_str}"
        total_ok = sum(
            self.data.get(j["key"], {}).get("ok", 0)
            for j in self.queue
            if isinstance(self.data.get(j["key"], {}).get("ok"), int)
        )
        if stopped:
            summary = f"🔴 Đã dừng · Tổng OK: {total_ok}"
        elif self.active:
            summary = f"🟢 Đang chạy ({len(self.active)}/{len(self.queue)}) · Tổng OK: {total_ok}"
        else:
            summary = f"💤 Đang chờ lịch · Tổng OK: {total_ok}"

        lines = [title, summary]
        if self.monitor:
            if not signature:
                lines.append(self.monitor.resources.sample())
            lines.append(self.monitor.daily.summary())
            late = self.monitor.stalled()
            if late and not stopped:
                lines.append("⚠️ Chậm tiến độ · " + ", ".join(late))
        lines.append("")
        now_wall = time.time()
        single_site = len(self.sites) == 1
        for job in self.queue:
            key = job["key"]
            label = job["service"] if single_site else key
            entry = self.data.get(key, {})
            ok = entry.get("ok") if isinstance(entry.get("ok"), int) else 0
            errors = entry.get("errors") if isinstance(entry.get("errors"), int) else 0
            step = (entry.get("step") or "Đợi chạy").strip()
            paused = bool(entry.get("paused"))

            if key in self.active:
                bar = _progress_bar(entry.get("metric"))
                lines.append(f"⏳ {label} · {step}")
                detail = f"{bar} · OK: {ok} · Lỗi bước: {errors}" if bar else f"OK: {ok} · Lỗi bước: {errors}"
                lines.append(f"   {detail}")
                if entry.get("alert"):
                    lines.append(f"   ⚠️ {str(entry['alert'])[:80]}")
            elif paused:
                lines.append(f"⏸ {label} · Đã tạm dừng")
                lines.append(f"   OK: {ok} · Lỗi bước: {errors}")
            else:
                due = entry.get("due") or 0
                rem = max(0, round(due - now_wall))
                wait_str = f"{rem // 60}p{rem % 60:02d}s" if rem > 0 else "Sắp chạy"
                if signature:
                    wait_str = str(round(due)) if rem > 0 else "Sắp chạy"
                normal_steps = ("Đợi chạy", "Chờ lượt tiếp theo", "Chờ lịch chung", "Cooldown")
                icon = "🕒" if step in normal_steps else "⚠️"
                lines.append(f"{icon} {label} · {step[:45]} ({wait_str})")
                lines.append(f"   OK: {ok} · Lỗi bước: {errors}")
                if entry.get("outcome"):
                    lines.append(f"   {entry['outcome']}")

        return "\n".join(lines)

    def dashboard_blocked(self, now):
        return (self.discord and self.discord.retry_at > now
                and (not self.telegram or now < _tg_blocked_until))

    async def notify_stalls(self, now):
        monitor = self.monitor
        if not monitor or now < monitor.retry_at:
            return
        late = [key for key in monitor.stalled() if key not in monitor.notified]
        if not late:
            return
        starts = {k: monitor.since[k] for k in late}
        message = (f"⚠️ Chưa có tiến triển mới ít nhất {monitor.threshold//60} phút"
                   + "\n" + "\n".join(late) + "\nKiểm tra Logs và Health trên Northflank.")
        monitor.retry_at = now + 60
        sent = False
        hook = self.discord.channels.get("alerts", self.discord) if self.discord else None
        if hook and now >= hook.retry_at:
            if hook is self.discord:
                self.next_discord = now + TG_MIN_GAP
            sent = await asyncio.to_thread(hook.send, f"[{_tg_service_name()}] {message}",
                                           0xED4245, alert=True)
        if not sent and self.telegram:
            sent = await asyncio.to_thread(send_telegram_sync, message)
        if sent:
            monitor.notified.update(k for k in late if monitor.since[k] == starts[k])
        self.ping()
        return True

    async def push(self, stopped=False):
        self.wake.clear()
        now = time.monotonic()
        primary = self.discord and now >= self.discord.retry_at
        if self.stopping and not stopped:
            return
        if primary:
            if now < self.next_discord:
                return
        elif not self.telegram or now < max(_tg_blocked_until, _tg_next_write):
            return
        if not stopped and (primary or not _tg_blocked_until) and await self.notify_stalls(now):
            return True
        signature = self.render(stopped=stopped, signature=True)
        channel = "discord" if primary else "telegram"
        retry = self.discord.retry_at if primary else _tg_blocked_until
        if (not retry and self.last_channel == channel and signature == self.last_signature
                and now - self.last_sent < TG_HEARTBEAT):
            return
        text = self.render(stopped=stopped) + "\n\nCập nhật: " + datetime.now().strftime("%H:%M:%S")
        if primary:
            warning = "⚠️" in text
            color = 0xED4245 if stopped else 0xFEE75C if warning else 0x57F287 if self.active else 0x3498DB
            self.next_discord = now + TG_MIN_GAP
            embed = discord_channels.dashboard(self, _tg_service_name(), text, color, stopped)
            if await asyncio.to_thread(self.discord.send, text, color, stopped=stopped, embed=embed):
                self.last_channel = "discord"
                self.last_signature, self.last_sent = signature, now
                return
            if not self.telegram:
                return
            if time.monotonic() < max(_tg_blocked_until, _tg_next_write):
                return True
            log("[TG] Dùng bảng dự phòng")
        if self.discord:
            text = "⚠️ Dự phòng · Discord chưa cập nhật\n" + text
        if self.msg_id is not None:
            status, _ = await asyncio.to_thread(_tg_call_sync, "editMessageText", {
                "message_id": self.msg_id, "text": text,
            })
            if status in ("ok", "unchanged"):
                self.last_channel = "telegram"
                self.last_signature, self.last_sent = signature, now
                return
            if status != "missing":
                return
            self.msg_id = None
            self.last_signature = None
            return True
        if stopped or self.stopping:
            return
        status, res = await asyncio.to_thread(_tg_call_sync, "sendMessage", {
            "text": text, "disable_notification": True,
        })
        if status == "ok":
            mid = (res or {}).get("result", {}).get("message_id")
            if isinstance(mid, int):
                self.msg_id = mid
                self._save_msg_id()
                self.last_channel = "telegram"
                self.last_signature, self.last_sent = signature, now

    def delay(self, now):
        dc = self.discord
        if dc and now >= dc.retry_at:
            if self.stopping:
                return max(0, self.next_discord - now) if dc.mid else 0
            if dc.retry_at:
                return max(0, self.next_discord - now)
            return self.refresh_delay(now, self.next_discord, 0)
        if dc and not self.telegram:
            return 0 if self.stopping else dc.retry_at - now
        if self.stopping:
            if self.msg_id is None or now < _tg_blocked_until:
                return 0
            return max(0, _tg_next_write - now)
        wait = self.refresh_delay(now, max(_tg_blocked_until, _tg_next_write), _tg_blocked_until)
        return min(wait, dc.retry_at - now) if dc else wait

    def refresh_delay(self, now, deadline, blocked_until):
        if self.last_check is not None and self.last_check >= blocked_until:
            interval = TG_ACTIVE_INTERVAL if self.active or self.was_active else TG_IDLE_INTERVAL
            refresh = self.last_check + interval
            if self.last_signature is not None and self.last_check < self.last_sent + TG_HEARTBEAT:
                refresh = min(refresh, self.last_sent + TG_HEARTBEAT)
            deadline = max(deadline, refresh)
        return max(0, deadline - now)

    async def loop(self):
        if not self.telegram and not self.discord:
            return
        while True:
            self.wake.clear()
            now = time.monotonic()
            delay = self.delay(now)
            if delay > 0:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                continue
            final = self.stopping
            self.last_check = now
            self.was_active = bool(self.active)
            try:
                if await self.push(stopped=final):
                    self.last_check = None
            except Exception as exc:
                log("[TG] Không cập nhật được bảng:", type(exc).__name__)
            if final:
                return

    async def shutdown(self, task):
        self.stopping = True
        self.wake.set()
        try:
            await asyncio.wait_for(task, TG_STOP_TIMEOUT)
        except asyncio.TimeoutError:
            log("[TG] Hết giờ đóng bảng điều khiển")


# ================= Persistence =================
def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


@contextmanager
def single_runner(folder):
    with (folder / "run.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Đã có bản khác chạy hoặc không khóa được thư mục data.") from exc
        yield


def load_config():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    if not re.fullmatch(r"(?=.{1,24}$)(?=.*[a-z0-9_])[a-z0-9_.]*[a-z0-9_]", cfg["username"]):
        raise ValueError("Kiểm tra username, viết thường và bỏ dấu @.")
    if not re.fullmatch(r"https://www\.tiktok\.com/@[a-zA-Z0-9_.]{1,24}/video/[0-9]{15,22}", cfg["video"]):
        raise ValueError("Cần link video TikTok đầy đủ, không kèm tham số.")
    mp = cfg.get("max_pages", 1)
    if not isinstance(mp, int) or mp < 1 or mp > 12:
        raise ValueError("max_pages phải là số nguyên từ 1 đến 12 (số worker HTTP song song).")
    if not cfg.get("services") or not cfg.get("sites") or not set(cfg["services"]) <= set(SERVICES) or not set(cfg["sites"]) <= set(SITES):
        raise ValueError("Kiểm tra services và sites trong config.json. Services hợp lệ: " + ", ".join(SERVICES))
    site = (os.getenv("AUTOTIK_SITE") or "").strip().lower()
    if site:
        if site not in cfg["sites"]:
            raise ValueError("AUTOTIK_SITE phải là một tên miền đã bật trong config.json: "
                             + ", ".join(cfg["sites"]))
        cfg["sites"] = [site]
    return cfg


# ================= Job scheduling =================
def jobs(cfg, show=False):
    result = []
    for service in cfg["services"]:
        kind = KIND_MAP.get(service)
        if not kind:
            continue
        is_video = kind != "followers"
        raw_target = cfg["video"] if is_video else cfg["username"]
        if is_video:
            target = tik_worker.clean_video_link(raw_target)
            if not tik_worker.extract_aweme_id(target):
                target = tik_worker.clean_video_link(tik_worker.resolve_short_url(target))
        else:
            target = tik_worker.clean_username(raw_target)
        for site in cfg["sites"]:
            site_key = SITE_MAP.get(site)
            if not site_key:
                continue
            key = f"{site}/{service}"
            result.append({
                "key": key,
                "site_key": site_key,
                "site": site,
                "kind": kind,
                "service": service,
                "target": target,
                "is_video": is_video,
            })
    return result


def eligible(queue, data, busy, maximum, now):
    choices = []
    for job in queue:
        key = job["key"]
        entry = data.get(key) or {}
        if key not in busy and entry.get("due", 0) <= now and not entry.get("paused"):
            choices.append(job)
    choices.sort(key=lambda job: data[job["key"]].get("due", 0))
    return choices[:maximum]


def set_due(entry, due):
    entry["due"] = due
    entry["next"] = datetime.fromtimestamp(due).isoformat(timespec="seconds") if due else None


# ================= HTTP worker =================
async def run_http_job(job, entry, folder, save_state, schedule=None, lease=None,
                       dashboard=None, monitor=None, test=False):
    start = time.monotonic()
    entry.pop("outcome", None)
    entry["step"] = "Đang gửi..."
    entry["alert"] = ""
    if dashboard:
        dashboard.start_job(job["key"], entry)
    save_state()

    log(job["key"], "· Gửi", job["kind"], "cho", job["target"][:40])

    if test:
        result = {"status": "success", "delivery": {"amount": 1}, "next_at": None}
    else:
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    tik_worker.run_once,
                    job["site_key"], job["kind"], job["target"], job["is_video"],
                ),
                timeout=HARD_LIMIT + 60,
            )
        except asyncio.TimeoutError:
            result = {"code": "timeout", "status": 0, "message": "worker quá thời gian"}
        except Exception as exc:
            result = {"code": "net_error", "status": 0, "message": str(exc)}

    code = result.get("code")
    status = result.get("status")
    delivery = result.get("delivery") or {}
    amount = int(delivery.get("amount") or 0)
    message = (result.get("message") or "")[:300]
    now = time.time()

    if status == "success" or (not code and result.get("next_at") is not None):
        entry["ok"] = int(entry.get("ok", 0)) + 1
        entry["last"] = int(entry.get("last", 0)) + amount
        entry["metric"] = f"+{amount}"
        entry["step"] = f"OK +{amount}"
        entry["info"] = message
        next_at = tik_worker.parse_iso(result.get("next_at"))
        wait = max(5.0, (next_at - now) if next_at else 15 * 60)
        entry["due"] = now + wait + 2
        log(job["key"], f"✅ OK +{amount} {job['kind']} · chờ {int(wait)}s")
    elif code == "cooldown":
        retry_at = tik_worker.parse_iso(result.get("retry_at"))
        try:
            wait = (retry_at - now) if retry_at else float(result.get("retry_in") or 60)
        except Exception:
            wait = 60.0
        wait = max(3.0, wait)
        entry["step"] = "Cooldown"
        entry["due"] = now + wait + 1
        entry["info"] = message
        log(job["key"], f"cooldown · chờ {int(wait)}s")
    elif code == "human_check":
        entry["errors"] = int(entry.get("errors", 0)) + 1
        entry["step"] = "Cần xác minh Turnstile"
        entry["alert"] = "human_check - không giải được Turnstile"
        entry["due"] = now + SECURITY_RECHECK
        log(job["key"], "⚠ human_check - không giải được Turnstile, chờ 15 phút")
    elif code == "unavailable":
        entry["step"] = "Server bận - backoff"
        entry["due"] = now + random.uniform(20, 45)
        entry["info"] = message
        log(job["key"], "server bận - backoff")
    elif code == "delivery_off":
        entry["step"] = "Tính năng tắt"
        entry["due"] = now + 180
        entry["info"] = message
        log(job["key"], "delivery_off - tính năng tạm tắt")
    elif code == "daily_limit":
        entry["step"] = "Hết lượt hôm nay"
        entry["due"] = now + 3600
        entry["info"] = message
        log(job["key"], "daily_limit - hết lượt hôm nay")
    elif code in ("not_found", "profile_not_found", "invalid_username", "invalid_url",
                  "invalid_parameter", "no_aweme_id"):
        entry["errors"] = int(entry.get("errors", 0)) + 1
        entry["step"] = "Không tìm thấy dữ liệu"
        entry["due"] = now + 300
        entry["info"] = message
        log(job["key"], f"không tìm thấy: {message[:80]}")
    elif code == "rate_limited" or status == 429:
        entry["step"] = "Rate limit"
        entry["due"] = now + random.uniform(10, 20)
        entry["info"] = message
        log(job["key"], "rate limit 429")
    elif code == "timeout":
        entry["errors"] = int(entry.get("errors", 0)) + 1
        entry["step"] = "Timeout"
        entry["due"] = now + 120
        entry["info"] = message
        log(job["key"], "timeout - thử lại sau 120s")
    else:
        entry["errors"] = int(entry.get("errors", 0)) + 1
        entry["step"] = f"Lỗi {code or status}"
        entry["alert"] = message[:140]
        entry["due"] = now + 120
        log(job["key"], f"lỗi: {code} {status} {message[:100]}")

    entry["info"] = message
    set_due(entry, entry["due"])
    save_state()

    # Báo monitor (dùng item tối giản; nếu monitoring.py không cần gì thêm sẽ bỏ qua lỗi)
    if monitor:
        try:
            fake_item = {
                "job": job, "folder": folder, "start": start,
                "changed": time.monotonic(), "last_log": 0,
                "milestones": {}, "best_ok": entry.get("ok", 0),
                "observed": time.monotonic(),
            }
            monitor.finish(fake_item, entry, entry["step"])
        except Exception:
            pass

    if dashboard:
        dashboard.finish_job(job["key"])

    # Trả cooldown cho Redis nếu có
    if schedule is not None and lease is not None:
        try:
            await schedule.cooldown(lease, max(15, entry["due"] - time.time()))
        except Exception:
            pass


# ================= Main run loop =================
async def run(cfg, folder, show=False, test=False, schedule=None, heartbeat=None, discord=None):
    queue = jobs(cfg, show)
    log("Website:", ", ".join(cfg["sites"]), "·", len(queue), "tác vụ")

    state_file = folder / "status.json"
    data = json.loads(state_file.read_text(encoding="utf8")) if state_file.exists() else {}
    for j in queue:
        entry = data.get(j["key"], {})
        if entry.get("target") != j["target"]:
            data[j["key"]] = {"target": j["target"], "due": 0, "step": "Đợi chạy", "reloads": 0}
        elif show:
            entry.pop("paused", None)

    def save_state():
        save(state_file, data)

    if test:
        # Test ngoại tuyến: không gọi mạng, chỉ kiểm tra dữ liệu và cấu hình
        save_state()
        assert len(queue) > 0, "queue rỗng"
        assert all(data[j["key"]].get("ok", 0) == 0 for j in queue)

        # 1) Đặt toàn bộ due về tương lai -> eligible phải rỗng
        future = time.time() + 3600
        for j in queue:
            set_due(data[j["key"]], future)
        save_state()
        restored = json.loads(state_file.read_text(encoding="utf8"))
        assert not eligible(queue, restored, {}, cfg["max_pages"], time.time()), \
            "eligible phải rỗng khi tất cả due ở tương lai"

        # 2) Đặt 1 job due về quá khứ -> eligible phải trả về đúng job đó
        first_key = queue[0]["key"]
        set_due(restored[first_key], time.time() - 1)
        got = eligible(queue, restored, {}, cfg["max_pages"], time.time())
        assert len(got) == 1 and got[0]["key"] == first_key, \
            "eligible phải trả về đúng 1 job đến hạn"

        log("PASS", len(queue), "tác vụ · tối đa", cfg["max_pages"], "worker · không gửi yêu cầu thật")
        return

    monitor = monitoring.Monitor(folder, data, queue, log)
    diagnostic_names = [f"{host}-{service}" for host in SITES for service in PATHS]
    next_cleanup = 0
    dashboard = None
    tg_task = None
    if discord or telegram_enabled():
        dashboard = TelegramDashboard(folder, cfg["sites"], queue, data, monitor, discord)
        tg_task = asyncio.create_task(dashboard.loop())

    channels = None
    notices = []
    if dashboard and discord:
        channels = discord_channels.Channels(dashboard, _tg_service_name(), folder)
        notices = [asyncio.create_task(channels.loop(role)) for role in (*channels.hooks, "cloudflare")]

    busy = {}  # key -> task

    try:
        while True:
            if heartbeat is not None:
                heartbeat.tick()
            if monitor and time.monotonic() >= next_cleanup:
                monitoring.prune(folder, diagnostic_names, time.time(), log)
                next_cleanup = time.monotonic() + 3600
            if (folder / "STOP").exists():
                (folder / "STOP").unlink()
                break

            for job in eligible(queue, data, busy, cfg["max_pages"], time.time()):
                lease = None
                if schedule is not None:
                    try:
                        wait, lease = await schedule.reserve(job, HARD_LIMIT + 300)
                    except Exception:
                        raise RuntimeError("Không lấy được khóa lịch chung, dừng để tránh chạy trùng") from None
                    if wait:
                        entry = data[job["key"]]
                        entry["step"] = "Chờ lịch chung"
                        set_due(entry, time.time() + wait)
                        entry.pop("outcome", None)
                        try:
                            monitor.reset(job["key"], entry["due"])
                        except Exception:
                            pass
                        save_state()
                        log(job["key"], entry["step"], int(wait), "giây")
                        if dashboard:
                            dashboard.ping()
                        continue

                task = asyncio.create_task(
                    run_http_job(job, data[job["key"]], folder, save_state,
                                 schedule=schedule, lease=lease,
                                 dashboard=dashboard, monitor=monitor, test=False)
                )
                busy[job["key"]] = task

            if busy:
                await asyncio.wait(list(busy.values()), timeout=1,
                                   return_when=asyncio.FIRST_COMPLETED)
                for key, task in list(busy.items()):
                    if task.done():
                        del busy[key]
                        try:
                            await task
                        except Exception as e:
                            log(f"[{key}] task lỗi:", e)
                continue

            pending = [data[j["key"]]["due"] for j in queue if not data[j["key"]].get("paused")]
            if not pending:
                await asyncio.sleep(2)
                continue
            await asyncio.sleep(max(0, min(5, min(pending) - time.time())))
    finally:
        if heartbeat is not None:
            heartbeat.close()
        tasks = list(busy.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if channels:
            channels.stop.set()
        if tg_task:
            await dashboard.shutdown(tg_task)
        if notices:
            _, pending = await asyncio.wait(notices, timeout=7)
            for task in pending:
                task.cancel()
            await asyncio.gather(*notices, return_exceptions=True)


# ================= Entry points =================
async def main(args):
    args.discord = None if args.test else discord_notify.configured(ROOT / "data", log, save)
    if args.discord:
        log("[Discord] Kênh chính · Telegram dự phòng", "bật" if telegram_enabled() else "tắt")
    if not args.test and telegram_enabled():
        _tg_restore(ROOT / "data")
    cfg = load_config()
    if sys.platform == "linux" and not args.test:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    await run_app(args, cfg)


async def run_app(args, cfg):
    if args.show:
        log("[--show] Bỏ qua: chế độ HTTP không có trình duyệt để hiển thị")
    if args.test:
        with tempfile.TemporaryDirectory() as folder:
            await run(cfg, Path(folder), test=True)
        return
    folder = ROOT / "data"
    folder.mkdir(exist_ok=True)
    with single_runner(folder):
        (folder / "STOP").unlink(missing_ok=True)
        log("AutoTik Lite (HTTP) · tối đa", cfg["max_pages"], "worker · Ctrl+C để dừng")
        async with connect(os.getenv("AUTOTIK_REDIS_URL")) as schedule:
            log("Lịch chung Redis" if schedule else "Lịch cục bộ, không đồng bộ giữa các máy")
            heartbeat = Heartbeat(log) if os.getenv("AUTOTIK_HEARTBEAT") == "1" else None
            await run(cfg, folder, args.show, schedule=schedule, heartbeat=heartbeat, discord=args.discord)


class ScheduleError(Exception):
    """Abort the whole app when a shared deadline cannot be secured."""


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true",
                        help="Kiểm tra cấu hình và queue ngoại tuyến (không gọi mạng)")
    parser.add_argument("--show", action="store_true",
                        help="Bỏ qua - chế độ HTTP không cần trình duyệt")
    args = parser.parse_args()
    try:
        asyncio.run(main(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("Đã dừng")
    except (ValueError, OSError, RuntimeError, KeyError, ScheduleError) as err:
        log("Không thể chạy:", err)
        message = f"❌ Tool dừng do lỗi: {type(err).__name__}. Xem log dịch vụ."
        hook = args.discord and args.discord.channels.get("alerts", args.discord)
        sent = not args.test and hook and hook.send(
            f"[{_tg_service_name()}] {message}", 0xED4245, alert=True)
        if not args.test and not sent and telegram_enabled() and time.monotonic() >= _tg_blocked_until:
            time.sleep(max(0, _tg_next_write - time.monotonic()))
            send_telegram_sync(message)
        sys.exit(1)
