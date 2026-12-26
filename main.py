"""AutoTik Lite. Python 3.10+, Playwright. Không cần tiện ích trình duyệt."""
import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import signal
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from datetime import datetime
from contextlib import contextmanager, suppress, asynccontextmanager

from coordinator import connect
from heartbeat import Heartbeat
import monitoring
import discord_notify
import discord_channels
from scripts.bundle import assemble
# Docker uses SeleniumBase. Local Windows and the original test suite use Playwright.
def engine():
    name = os.getenv("AUTOTIK_BROWSER_ENGINE", "playwright").strip().lower()
    if name not in ("playwright", "seleniumbase"):
        raise ValueError("AUTOTIK_BROWSER_ENGINE không hợp lệ")
    return name


def async_playwright():
    from playwright.async_api import async_playwright as start
    return start()


try:
    from playwright.async_api import Error as BrowserError
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise

    class BrowserError(Exception):
        pass


@asynccontextmanager
async def browser_engine():
    if engine() == "seleniumbase":
        from sb_runtime import Browser
        log("Browser engine: SeleniumBase / Chromium")
        yield Browser
    else:
        async with async_playwright() as pw:
            yield pw


ROOT = Path(__file__).resolve().parent
SITES = ("tikfollowers.com", "tikfames.com")
PATHS = {
    "follow": ("free-tiktok-followers", "free-tiktok-fans"),
    "likes": ("free-tiktok-like", "free-tiktok-likes"),
    "views": ("free-tiktok-video-views", "free-tiktok-video-views"),
}
PAUSE = 5
IDLE_LIMIT = 120
SECURITY_RECHECK = 15 * 60
CLOUDFLARE_WAIT = 90
CLOUDFLARE_SETTLE = 3.0
MAX_TURN_RELOADS = 3
HARD_LIMIT = 720
READ_LIMIT = 15
MAX_WAIT_SECONDS = 24 * 3600
CHOOSE_LIMIT = 120
FIELDS = ("step", "metric", "ok", "errors", "last", "alert", "info", "reloads")
TG_ACTIVE_INTERVAL = 30.0
TG_IDLE_INTERVAL = 120.0
TG_MIN_GAP = 15.0
TG_HEARTBEAT = 300.0
TG_STOP_TIMEOUT = TG_MIN_GAP + 8.0
_tg_blocked_until = 0.0
_tg_next_write = 0.0
_tg_wait_file = None

AD_DOMAINS_SAFE = (
    "popads.net", "popcash.net", "propellerads.com", "monetag.com",
    "hilltopads.net", "adsterra.com", "exoclick.com", "trafficjunky.net",
    "clickadu.com", "acscdn.com", "onclkds.com", "onclickperformance.com",
    "pushame.com", "propu.sh", "notifpush.com", "taboola.com", "outbrain.com",
    "mgid.com", "revcontent.com", "adskeeper.com", "profitablegatecpm.com",
    "highperformanceformat.com", "topcreativeformat.com", "effectivegatecpm.com",
)
AD_DOMAINS_STRICT = AD_DOMAINS_SAFE + (
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "adservice.google.com", "fundingchoicesmessages.google.com",
    "adtrafficquality.google", "pubmatic.com", "criteo.com",
    "rubiconproject.com", "openx.net", "adnxs.com", "casalemedia.com",
)

_log_budget = monitoring.LogBudget()


def log(*items):
    line = _log_budget.line(" ".join(map(str, items)))
    if line is not None:
        print(datetime.now().strftime("%H:%M:%S"), line, flush=True)

def _adblock_mode():
    mode = (os.getenv("AUTOTIK_ADBLOCK") or "safe").strip().lower()
    if mode in ("0", "off", "false", "no"):
        return "off"
    return "strict" if mode == "strict" else "safe"

def ad_domains():
    mode = _adblock_mode()
    if mode == "off":
        return ()
    return AD_DOMAINS_STRICT if mode == "strict" else AD_DOMAINS_SAFE


async def filter_page(page, domains):
    # Block in Chromium before DNS/proxy resolution. Avoid routing every request
    # through Python: Playwright routing disables the HTTP cache for all pages.
    session = await page.context.new_cdp_session(page)
    await session.send("Network.enable")
    patterns = [{"urlPattern": f"*://{prefix}{domain}:*/*", "block": True}
                for domain in domains for prefix in ("", "*.")]
    # Older Edge versions only support the URL glob list.
    globs = [f"{scheme}://{prefix}{domain}{port}/*" for domain in domains
             for scheme in ("http", "https") for prefix in ("", "*.") for port in ("", ":*")]
    await session.send("Network.setBlockedURLs", {"urlPatterns": patterns, "urls": globs})


def blocked_domain(url, domains):
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return None
        host = (parsed.hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    return next((d for d in domains if host == d or host.endswith("." + d)), None)


async def check_popup(page, domains):
    # Check again after awaiting opener: the popup may have navigated since then.
    if not blocked_domain(page.url, domains):
        return
    with suppress(BrowserError):
        if await page.opener() is None or page.is_closed():
            return
        domain = blocked_domain(page.url, domains)
        if domain:
            await page.close()
            log("[ADBLOCK] Đóng tab quảng cáo:", domain)


def watch_popups(ctx, domains):
    async def on_page(page):
        async def on_navigation(frame):
            if frame == page.main_frame:
                await check_popup(page, domains)
        page.on("framenavigated", on_navigation)
        await check_popup(page, domains)
        with suppress(BrowserError):
            if not page.is_closed() and await page.opener() is not None:
                await filter_page(page, domains)
    ctx.on("page", on_page)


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
    # Keep credentials out of the cooldown file and logs.
    token = os.getenv("TG_BOT_TOKEN", "").strip()
    chat = os.getenv("TG_CHAT_ID", "").strip()
    return hashlib.sha256(f"{token}\0{chat}".encode()).hexdigest()


def _tg_deadline(epoch):
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def _tg_restore(folder):
    """Restore a wall-clock deadline once, then use monotonic time until exit."""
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
                    # Notice a new due date, not every tick of the countdown.
                    wait_str = str(round(due)) if rem > 0 else "Sắp chạy"
                normal_steps = ("Đợi chạy", "Chờ lượt tiếp theo", "Chờ lịch chung")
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
        # The scheduler can advance while an alert is in flight.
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
        # Leave the next dashboard edit to the rate-limited writer loop.
        self.ping()
        return True

    async def push(self, stopped=False):
        """Return True to schedule a follow-up at the next allowed write."""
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
            return True  # Recreate only after the minimum gap.
        # A stopped dashboard should only edit a known message, never create one.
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
        # Events can shorten an idle interval when work starts, never bypass it.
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
        # One writer owns alerts, edits, replacements and the final status.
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
                    self.last_check = None  # Alert or deleted message. The write gap still applies.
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


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

@contextmanager
def single_runner(folder):
    # Khoá theo thư mục dữ liệu, tự nhả khi tiến trình thoát.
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
    if not re.fullmatch(r"https://www\.tiktok\.com/@[a-zA-Z0-9_.]{1,24}/video/[0-9]{15,22}",cfg["video"]):
        raise ValueError("Cần link video TikTok đầy đủ, không kèm tham số.")
    if cfg["max_pages"] not in (1, 2) or cfg["browser"] not in ("chromium", "msedge"):
        raise ValueError("max_pages là 1 hoặc 2. browser là chromium hoặc msedge.")
    if not cfg["services"] or not cfg["sites"] or not set(cfg["services"]) <= PATHS.keys() or not set(cfg["sites"]) <= set(SITES):
        raise ValueError("Kiểm tra services và sites trong config.json.")
    # Mỗi tiến trình có thể chỉ chạy một trong các website đã bật.
    site = (os.getenv("AUTOTIK_SITE") or "").strip().lower()
    if site:
        if site not in cfg["sites"]:
            raise ValueError("AUTOTIK_SITE phải là một tên miền đã bật trong config.json: "
                             + ", ".join(cfg["sites"]))
        cfg["sites"] = [site]
    return cfg

# Chèn bộ đọc trong phạm vi của userscript, không gửi dữ liệu tới máy chủ khác.
BRIDGE = r"""
    // Chỉ ngừng hoạt ảnh CSS lặp vô hạn ở chế độ nền. Giữ nguyên
    // chuyển cảnh hữu hạn, bộ đếm, hình ảnh và các điều khiển.
    let lastMotionStep;
    let popupInfo = null;
    // Capture at detection time, before a transient dialog disappears.
    function capturePopupInfo(modal, pattern, text) {
        popupInfo = null;
        try {
            const match = pattern.exec(text)?.[0]?.toLowerCase() || '';
            const message = modal ? read(modal) : '';
            const inside = pattern.exec(message)?.[0]?.toLowerCase();
            const sensitive = modal?.querySelector('input,textarea,[contenteditable],form');
            const excerpt = modal && !sensitive ? message.slice(0, 2048) : '';
            popupInfo = {
                dialog: !!modal,
                hint: /cookies?|consent|đồng ý/i.test(message) ? 'consent' :
                    /sign in|log in|đăng nhập/i.test(message) ? 'login' :
                    /advertisement|watch an ad|quảng cáo/i.test(message) ? 'ad' : '',
                phrase: inside || match,
                securityRequired: /please complete the security check\b/i.test(text),
                location: inside ? 'dialog' : match ? 'page' : 'none',
                form: !!sensitive,
                excerpt: /password|passcode|token|secret|otp|mật khẩu|mã xác thực|verification code/i.test(excerpt)
                    ? '' : excerpt.replace(/(?:https?:\/\/|www\.)\S+|\S*@\S+|\S*\d\S*|\S{24,}/gi, '[…]')
                        .replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, '').slice(0, 180)
            };
        } catch { /* Diagnostics must never block yielding the page. */ }
    }
    Object.defineProperty(window,'__autotikLiteRead',{value: (saveNow, verificationState) => {
        if (!saveNow) {
            sampleCloudflare(verificationState || '');
            if (active && !idle()) {
                const waiting = !!cfPause;
                if (holdCloudflare() || waiting) schedule(500);
            }
        }
        if(saveNow){accountTime();flush();}
        if (liteMode && __autoTikWebMode !== 'normal' &&
            !saveNow && lastMotionStep !== currentStep) {
            lastMotionStep = currentStep;
            for (const animation of document.getAnimations()) {
                if (animation instanceof CSSAnimation && animation.playState === 'running' &&
                    animation.effect?.getTiming().iterations === Infinity &&
                    !animation.effect?.target?.closest?.('form,dialog,[role="dialog"],a,button')) animation.pause();
            }
        }
        const wait = currentStatus.match(/^Chờ lượt tiếp theo · ([0-9]+):([0-9]{2})$/);
        return {step:stepNode.textContent,metric:metricNode.textContent,
            cloudflare: cfPause?.state || '',
            popup: currentStep === 'Xác minh / Popup' ? popupInfo : null,
            info:currentStatus, alert:errorNode.textContent,
            seconds: wait && !idle() ? Number(wait[1])*60+Number(wait[2]) : null,
            paused: idle(),ok:report.total.ok,errors:report.total.errors,
            last:report.total.last,reloads:report.total.reloads,
            warning:logs.slice().reverse().find(x=>x.type==='warn'||x.type==='err')?.text,
            history:saveNow?report.events.slice(-100):null};
    }});
"""
def source(service, cfg):
    src = assemble(service)
    marker = "    if (document.body) start();"
    if src.count(marker)!=1:
        raise ValueError("Phiên bản script chưa tương thích: "+service)
    if service == "follow":
        old, new = "validName(prefs.user) ? prefs.user : DEFAULT_USER", json.dumps(cfg["username"])
    else:
        old, new = "parseVideo(prefs.video) || parseVideo(DEFAULT_VIDEO)", "parseVideo("+json.dumps(cfg["video"])+")"
    if src.count(old)!=1:
        raise ValueError("Không tìm thấy cấu hình trong "+service)
    return src.replace(old,new).replace(marker,BRIDGE+marker)

def web_mode(show=False):
    mode = (os.getenv("AUTOTIK_WEB_MODE") or "").strip().lower()
    if mode and mode not in ("normal", "light", "ultra"):
        raise ValueError("AUTOTIK_WEB_MODE phải là normal, light hoặc ultra")
    return mode or ("normal" if show else "ultra")


def proxy_config():
    """Return browser-only proxy settings. Never leak host, IP or credentials in errors/logs."""
    raw = (os.getenv("AUTOTIK_PROXY_URL") or "").strip()
    user = os.getenv("AUTOTIK_PROXY_USER") or ""
    password = os.getenv("AUTOTIK_PROXY_PASS") or ""
    if not raw:
        if user or password:
            raise ValueError("Đã đặt AUTOTIK_PROXY_USER/PASS nhưng thiếu AUTOTIK_PROXY_URL")
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise ValueError("AUTOTIK_PROXY_URL chứa ký tự không hợp lệ")
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("AUTOTIK_PROXY_URL không hợp lệ") from None
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError("AUTOTIK_PROXY_URL chỉ hỗ trợ http, https, socks5 hoặc socks5h")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Không nhúng user/pass vào AUTOTIK_PROXY_URL; dùng AUTOTIK_PROXY_USER và AUTOTIK_PROXY_PASS")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment or not host or port is None:
        raise ValueError("AUTOTIK_PROXY_URL phải có dạng scheme://host:port")
    if not 1 <= port <= 65535:
        raise ValueError("Cổng trong AUTOTIK_PROXY_URL phải nằm trong khoảng 1-65535")
    if bool(user) != bool(password):
        raise ValueError("Cần đặt cả AUTOTIK_PROXY_USER và AUTOTIK_PROXY_PASS")
    if scheme in ("socks5", "socks5h"):
        if user or password:
            raise ValueError("Chromium không hỗ trợ xác thực user/pass trực tiếp trên SOCKS5; dùng proxy HTTP/HTTPS")
        # Chromium resolves hostnames remotely over socks5://.
        scheme = "socks5"
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    cfg = {"server": f"{scheme}://{netloc}"}
    if user:
        cfg["username"] = user
        cfg["password"] = password
    bypass = (os.getenv("AUTOTIK_PROXY_BYPASS") or "").strip()
    if bypass:
        cfg["bypass"] = bypass
    return cfg


def redact_proxy_text(text):
    """Strip configured proxy host, IP or credentials from error strings before logging."""
    result = str(text or "")
    raw = (os.getenv("AUTOTIK_PROXY_URL") or "").strip()
    secrets_list = [os.getenv("AUTOTIK_PROXY_USER") or "", os.getenv("AUTOTIK_PROXY_PASS") or ""]
    if raw:
        secrets_list.append(raw)
        with suppress(ValueError):
            parsed = urlparse(raw)
            if parsed.hostname:
                secrets_list.append(parsed.hostname)
    for secret in sorted({s for s in secrets_list if len(s) >= 2}, key=len, reverse=True):
        result = result.replace(secret, "[ẩn]")
    return result


def check_proxy():
    """Probe egress via AUTOTIK_PROXY_URL (or loopback Tailscale port) without printing raw IP addresses."""
    cfg = proxy_config()
    if not cfg and discord_notify.enabled("AUTOTIK_TS_ENABLED", False):
        port_raw = (os.getenv("AUTOTIK_TS_HTTP_PORT") or "1056").strip()
        if port_raw.isdigit() and 1024 <= int(port_raw) <= 65535:
            cfg = {"server": f"http://127.0.0.1:{int(port_raw)}"}
    if not cfg:
        print("Proxy: tắt (chưa đặt AUTOTIK_PROXY_URL)", flush=True)
        return 1
    parsed = urlparse(cfg["server"])
    url = "https://api.ipify.org?format=json"
    try:
        direct_ip = None
        with suppress(Exception):
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "AutoTik-Lite/1.0"}), timeout=8) as r:
                direct_ip = json.loads(r.read().decode("utf8")).get("ip")
        if parsed.scheme in ("http", "https"):
            proxy_url = cfg["server"]
            if cfg.get("username"):
                from urllib.parse import quote
                user = quote(cfg["username"], safe="")
                pw = quote(cfg["password"], safe="")
                proxy_url = f"{parsed.scheme}://{user}:{pw}@{parsed.netloc}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
            with opener.open(urllib.request.Request(url, headers={"User-Agent": "AutoTik-Lite/1.0"}), timeout=10) as r:
                proxied_ip = json.loads(r.read().decode("utf8")).get("ip")
        else:
            async def probe_socks():
                if engine() == "seleniumbase":
                    from sb_runtime import Browser
                    with tempfile.TemporaryDirectory() as folder:
                        ctx = await Browser.launch(Path(folder), False, False, cfg, ())
                        try:
                            page = ctx.pages[0]
                            await page.goto(url, timeout=12000)
                            return json.loads(await ctx.call(ctx.driver.execute_script,
                                "return document.body.innerText")).get("ip")
                        finally:
                            await ctx.close()
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(headless=True, proxy=cfg)
                    try:
                        page = await browser.new_page()
                        await page.goto(url, timeout=12000)
                        return json.loads(await page.inner_text("body")).get("ip")
                    finally:
                        await browser.close()
            proxied_ip = asyncio.run(probe_socks())
        if not isinstance(proxied_ip, str) or not proxied_ip.strip():
            raise ValueError("Phản hồi IP không hợp lệ")
        digest = hashlib.sha256(proxied_ip.strip().encode("utf8")).hexdigest()[:12]
        diff = "KHÔNG XÁC ĐỊNH" if not direct_ip else ("CÓ" if proxied_ip.strip() != direct_ip.strip() else "KHÔNG")
        print(f"Proxy: OK ({parsed.scheme} · ẩn địa chỉ) · Khác IP trực tiếp: {diff} · Hash IP: {digest}", flush=True)
        return 0
    except Exception as exc:
        print(f"Proxy: LỖI KẾT NỐI ({type(exc).__name__})", flush=True)
        return 1


def jobs(cfg, show=False):
    result=[]
    for service in PATHS:
        if service not in cfg["services"]:
            continue
        js=source(service,cfg)
        target=cfg["username" if service=="follow" else "video"]
        for i,host in enumerate(SITES):
            if host not in cfg["sites"]:
                continue
            path="/"+PATHS[service][i]
            url="https://"+host+path
            # Kiểm tra lại trong chính document trước khi thực thi, cả sau chuyển hướng.
            run="""verificationState => {
                if (location.origin !== %s || location.pathname.replace(/[/]$/, '') !== %s ||
                    document.readyState === 'loading' || !document.body) return null;
                if (!window.__autotikLiteRead) {
                    const __autoTikHeadless = %s;
                    const __autoTikWebMode = %s;
                    %s
                }
                return window.__autotikLiteRead?.(false, verificationState);
            }""" % (json.dumps("https://"+host),json.dumps(path),json.dumps(not show),json.dumps(web_mode(show)),js)
            result.append(dict(key=host+"/"+service,host=host,service=service,target=target,url=url,run=run))
    return result

def eligible(queue, data, busy, maximum, now):
    choices=[]
    for job in queue:
        key=job["key"]
        entry=data[key]
        if job["host"] not in busy and entry["due"]<=now and not entry.get("paused"):
            choices.append(job)
    choices.sort(key=lambda job:data[job["key"]]["due"])
    chosen=[]
    used=set(busy)
    for job in choices:
        if len(used)>=maximum:
            break
        if job["host"] not in used:
            used.add(job["host"])
            chosen.append(job)
    return chosen

async def launch(pw, cfg, folder, show=False, test=False):
    if isinstance(pw, type) and getattr(pw, "seleniumbase", False):
        if cfg["browser"] != "chromium":
            raise ValueError("Docker SeleniumBase cần browser=chromium")
        return await pw.launch(folder, show, test, None if test else proxy_config(),
                               () if test else ad_domains())
    opts = {"headless": not show, "accept_downloads":False, "service_workers":"block",
            "viewport":{"width":1280,"height":800}, "locale":"en-US", "timezone_id":"Asia/Ho_Chi_Minh"}
    if cfg["browser"]=="msedge":
        opts["channel"]="msedge"
    if not show:
        # Giữ bố cục desktop, giảm số pixel cần vẽ và số luồng đồ họa.
        opts.update(viewport={"width":1024,"height":640}, device_scale_factor=0.65,
                    reduced_motion="reduce",
                    args=["--num-raster-threads=1", "--js-flags=--optimize-for-size",
                          "--disable-smooth-scrolling", "--mute-audio", "--disable-gpu"])
    proxy = None if test else proxy_config()
    if proxy:
        opts["proxy"] = proxy
    domains = () if test else ad_domains()
    if domains:
        # Network.setBlockedURLs covers resources, not top-level navigations.
        # Apply the deny list to direct hostname lookups too.
        rules = ",".join(f"MAP {prefix}{domain} ~NOTFOUND"
                         for domain in domains for prefix in ("", "*."))
        opts.setdefault("args", []).append("--host-resolver-rules=" + rules)
    if test:
        opts["offline"]=True
    ctx=await pw.chromium.launch_persistent_context(str(folder/"browser"), **opts)
    if test:
        test_urls={j["url"] for j in jobs(cfg)}
        async def mock(route):
            req=route.request
            if req.resource_type=="document" and req.url in test_urls:
                await route.fulfill(status=200,content_type="text/html; charset=utf-8",body="<html><body><main>Give it a few minutes. Your next free turn in 12:54</main></body></html>")
            else:
                await route.abort()
        await ctx.route("**/*",mock)
    elif domains:
        watch_popups(ctx, domains)
        try:
            for page in ctx.pages:
                await filter_page(page, domains)
        except BrowserError:
            await ctx.close()
            raise
    return ctx

def check_location(page, job):
    if page.url.split("?")[0].split("#")[0].rstrip("/") != job["url"]:
        raise RuntimeError("Trang chuyển hướng ngoài địa chỉ đã chọn")


async def cloudflare_state(page):
    """Observe only user-visible Cloudflare UI. Never click or read challenge responses."""
    frames = getattr(page, "frames", ())
    if not isinstance(frames, (list, tuple)):
        return ""
    widgets = [f for f in frames if f.url.startswith("https://challenges.cloudflare.com/")]
    if not widgets:
        return ""

    async def inspect():
        states = set()
        for frame in widgets:
            owner = await frame.frame_element()
            try:
                if not await owner.evaluate("""el => {
                    const r = el.getBoundingClientRect();
                    return r.width > 5 && r.height > 5 &&
                        el.checkVisibility({opacityProperty:true, visibilityProperty:true});
                }"""):
                    continue
            finally:
                await owner.dispose()
            text = " ".join((await frame.locator("body").inner_text(timeout=700)).lower().split())
            if (await frame.get_by_role("checkbox").first.is_visible()
                    or re.search(r"verify (?:that )?you(?: are|'re) (?:a )?human|"
                                 r"xác minh bạn là (?:con )?người", text)):
                return "manual"
            if re.search(r"verifying|checking|đang xác minh|failed|expired|timed out|không thành công|thất bại", text):
                states.add("waiting")
            elif re.match(r"^(?:success(?:ful)?|(?:xác minh )?thành công)\b", text):
                states.add("success")
            else:
                states.add("waiting")
        if "waiting" in states:
            return "waiting"
        return "success" if states else ""

    try:
        return await asyncio.wait_for(inspect(), 2)
    except (BrowserError, asyncio.TimeoutError):
        # A frame can be replaced while we read it. An unreadable frame never means success.
        return "waiting"


async def read(page, job, final=False):
    check_location(page, job)
    if getattr(type(page), "read_status", None):
        return await asyncio.wait_for(page.read_status(job, final), 5 if final else READ_LIMIT)
    # set_default_timeout không giới hạn evaluate khi luồng JS bị treo.
    state = "" if final else await cloudflare_state(page)
    expr = "state => window.__autotikLiteRead?.(" + ("true" if final else "false") + ", state)"
    status = await asyncio.wait_for(page.evaluate(expr, state), 5 if final else READ_LIMIT)
    if status is None and not final:
        status = await asyncio.wait_for(page.evaluate(job["run"], state), READ_LIMIT)
    return status


def set_due(entry, due):
    entry["due"] = due
    entry["next"] = datetime.fromtimestamp(due).isoformat(timespec="seconds") if due else None


def observe(item, entry, status, now, wall):
    """Lưu giờ hẹn ngay khi thấy đồng hồ. Chỉ script có thể xác nhận biên nhận."""
    # Do not renew the idle timeout when the same steps repeat after a reload.
    step = status["step"]
    seen = item.setdefault("milestones", {})
    pct = re.search(r"(?<!\d)(\d{1,3})%", status.get("metric") or "")
    progress = min(100, int(pct[1])) if pct else 0
    if item.get("monitor"):
        item["monitor"].observe(item, status, step, progress)
    if step != "Tải lại trang" and progress > seen.get(step, -1):
        seen[step] = progress
        item["changed"] = now
    ok = status.get("ok") or 0
    if ok > item.get("best_ok", 0):
        item["changed"] = now
        item["best_ok"] = ok
    reloads = status.get("reloads")
    if isinstance(reloads, int):
        previous = item.get("last_reloads", reloads)
        item["last_reloads"] = reloads
        if reloads > previous:
            item["turn_reloads"] = item.get("turn_reloads", 0) + reloads - previous
    # Count time spent choosing across reloads, without counting scan time.
    if item.get("choosing"):
        item["choose_time"] = item.get("choose_time", 0) + now - item["observed"]
    item["observed"] = now
    item["choosing"] = status["step"] == "Chọn tài khoản"
    entry.update({k: status.get(k) for k in FIELDS})
    if status.get("paused"):
        entry["paused"] = True
    else:
        entry.pop("paused", None)
    sec = status.get("seconds")
    if type(sec) is int and 0 < sec <= MAX_WAIT_SECONDS:
        if "wait" not in item:
            item["wait"] = now
        # Đồng hồ có thể biến mất khi trang chuyển cảnh hoặc tải lại.
        item["due"] = max(item.get("due", 0), wall + sec + 2)
    set_due(entry, item.get("due", 0))
    key = (status.get("paused"), status["step"], status["ok"], status["errors"], status.get("reloads"), "wait" in item)
    if key != item.get("logged") or now - item["last_log"] >= 15:
        item.update(logged=key, last_log=now)
        return True
    return False


def expired(item, now, test):
    return (now - item["start"] >= (22 if test else HARD_LIMIT)
            or ("cf_start" not in item and now - item["changed"] >= IDLE_LIMIT))


def report_popup(folder, job, popup, after_ok=False):
    """Log only fixed labels and known phrases. Keep the excerpt in a bounded local file."""
    if not isinstance(popup, dict):
        log(job["key"], "[POPUP]", "Sau xác nhận · Không có chi tiết" if after_ok else "Không có chi tiết")
        return
    phrase = popup.get("phrase")
    if phrase not in ("verify you are human", "checking your browser", "security check",
                      "xác minh bạn là người", "xem thêm nội dung", "complete the captcha",
                      "confirm you are human"):
        phrase = ""
    dialog = bool(popup.get("dialog"))
    where = "trong hộp thoại" if dialog and popup.get("location") == "dialog" else "trên trang"
    reason = "Có hộp thoại" if dialog else "Không thấy hộp thoại"
    if phrase:
        reason += f" · Cụm chữ {where} = {phrase}"
    if dialog:
        for hint, name in (("consent", "cookie/đồng ý"), ("login", "đăng nhập"), ("ad", "quảng cáo")):
            if popup.get("hint") == hint:
                reason += f" · Có từ khóa {name}"
    if popup.get("securityRequired") is True:
        reason += " · Web yêu cầu xác minh (Please complete the security check)"
    if popup.get("form"):
        reason += " · Ẩn nội dung biểu mẫu"
    if after_ok:
        reason = "Sau xác nhận · " + reason
    log(job["key"], "[POPUP]", reason)
    if folder is None:
        return
    try:
        path = folder / "popups"
        path.mkdir(mode=0o700, exist_ok=True)
        excerpt = popup.get("excerpt")
        monitoring.diagnostic(path / (job["host"] + "-" + job["service"] + ".json"), {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "task": job["key"], "reason": reason,
            "excerpt": excerpt[:180] if dialog and not popup.get("form") and isinstance(excerpt, str) else "",
        }, log, monitoring.POPUP_BYTES)
    except OSError as exc:
        log(job["key"], "[POPUP] Không lưu được chi tiết", type(exc).__name__)


async def watch(item, entry, save_state, show, test):
    job, page = item["job"], item["page"]
    dashboard = item.get("dashboard")
    await page.goto(job["url"], wait_until="commit", timeout=25000)
    while not page.is_closed():
        try:
            status = await read(page, job)
        except BrowserError as exc:
            if not any(k in str(exc).lower() for k in ("context was destroyed", "navigat")):
                raise
            status = None
        now = time.monotonic()
        if status:
            before = item.get("turn_reloads", 0)
            changed = observe(item, entry, status, now, time.time())
            cf = status.get("cloudflare")
            cf_active = cf in ("waiting", "manual")
            if cf_active and "due" not in item and not item.get("confirmed"):
                item.pop("cf_settle_until", None)
                started = item.setdefault("cf_start", now)
                manual = cf == "manual"
                if manual or now - started >= CLOUDFLARE_WAIT:
                    notice = "manual" if manual else "timeout"
                    if entry.get("cf_notice") != notice:
                        entry["cf_notice"] = notice
                        changed = True
                    if not show:
                        item["security_required"] = True
                        item["popup_seen"] = True
            elif item.pop("cf_start", None) is not None:
                item["changed"] = now
                item["cf_settle_until"] = now + CLOUDFLARE_SETTLE
                entry.pop("cf_notice", None)
                entry.pop("security_required", None)
                changed = True
                log(job["key"], "[Cloudflare] Đã hết trạng thái chờ, chờ trang ổn định 3s")
            settling = (not show and not cf_active and "due" not in item
                        and not item.get("confirmed") and now < item.get("cf_settle_until", 0))
            if status["step"] == "Xác minh / Popup" and not settling:
                item["popup_seen"] = True
                if not item.get("popup_logged"):
                    item["after_ok"] = bool(item.get("confirmed"))
                    report_popup(item.get("folder"), job, status.get("popup"), item["after_ok"])
                    item["popup_logged"] = True
            elif status["step"] != "Xác minh / Popup":
                item["popup_logged"] = False
            if changed:
                if item.get("turn_reloads", 0) > before:
                    log(job["key"], "Đã tải lại trang · Tổng", status["reloads"],
                        "· Trong lượt", item["turn_reloads"])
                save_state()
                warning = status.get("warning") if status["alert"] else ""
                label = status["step"]
                if label == "Xác minh / Popup" and item.get("after_ok"):
                    label = "Popup sau xác nhận"
                log(job["key"], label, status["metric"], "· Xác nhận",
                    status["ok"], status["alert"], (warning or "")[:140])
                if dashboard:
                    dashboard.ping()
            if item.get("protect") and item.get("due", 0) > item.get("protected", 0):
                await item["protect"](item["due"] - time.time())
                item["protected"] = item["due"]
            if status["paused"] and not show:
                return "Đã dừng trong badge, mở chế độ xem để tiếp tục"
            if cf_active and not show:
                if "due" in item or item.get("confirmed"):
                    return "Chờ lượt tiếp theo" if "due" in item else "Đã xác nhận"
                if item.get("security_required"):
                    return "Cloudflare cần xác minh" if manual else "Chờ Cloudflare quá 90s"
            if not show and status["step"] == "Tìm kiếm quá hạn":
                return "Tìm kiếm quá 45s, nhường lượt"
            if not show and status["step"] == "Xác minh / Popup" and not settling:
                # Only an explicit verification request warrants a longer wait.
                popup = status.get("popup")
                if (isinstance(popup, dict) and popup.get("securityRequired") is True
                        and not item.get("confirmed") and "due" not in item):
                    item["security_required"] = True
                    return "Web yêu cầu xác minh"
                return "Xác minh / Popup, nhường lượt"
        if "wait" in item:
            if test or now - item["wait"] >= PAUSE:
                return "Chờ lượt tiếp theo"
        elif not show and item.get("turn_reloads", 0) >= MAX_TURN_RELOADS:
            return "Đã tải lại quá nhiều lần, nhường lượt"
        elif not show and item.get("choosing") and item.get("choose_time", 0) >= CHOOSE_LIMIT:
            return "Chọn tài khoản quá lâu, nhường lượt"
        elif expired(item, now, test):
            if test:
                raise AssertionError("Hết giờ kiểm tra " + job["key"])
            return "Quá thời gian tại bước " + entry.get("step", "mở trang") + ", nhường lượt"
        await asyncio.sleep(0.4 if test else 1.5)
    return "Trang đã đóng"


async def run_job(job, page, entry, folder, save_state, show, test, protect=None, dashboard=None, monitor=None):
    start = time.monotonic()
    item = dict(page=page, job=job, folder=folder, start=start, changed=start, last_log=0)
    item["monitor"] = monitor
    entry.pop("outcome", None)
    item["protect"] = protect
    item["dashboard"] = dashboard
    reason, delay = "Đã dừng", 0
    readable = True
    log(job["key"], "· Mở trang")
    if dashboard:
        dashboard.start_job(job["key"], entry)
    try:
        reason = await watch(item, entry, save_state, show, test)
        delay = SECURITY_RECHECK if item.get("security_required") else 120
    except (BrowserError, asyncio.TimeoutError, RuntimeError) as exc:
        if test:
            raise
        readable = False
        safe_err = redact_proxy_text(str(exc).split("\n")[0])[:140]
        reason = ("Trang không phản hồi khi đọc trạng thái" if isinstance(exc, asyncio.TimeoutError)
                  else "Lỗi trang " + safe_err)
        delay = 300 if isinstance(exc, RuntimeError) else 120
    finally:
        if readable and not page.is_closed():
            try:
                snap = await read(page, job, final=True)
                if snap:
                    observe(item, entry, snap, time.monotonic(), time.time())
                    snap.pop("popup", None)
                    monitoring.diagnostic(folder / (job["host"] + "-" + job["service"] + ".json"), snap, log)
            except (BrowserError, asyncio.TimeoutError, RuntimeError):
                readable = False
        paused = entry.get("paused", False)
        if "due" in item and not paused:
            reason = "Chờ lượt tiếp theo"
        if item.get("security_required") and not item.get("confirmed") and "due" not in item:
            entry["security_required"] = True
        elif readable and reason != "Đã dừng":
            entry.pop("security_required", None)
            if "cf_start" not in item or item.get("confirmed") or "due" in item:
                entry.pop("cf_notice", None)
        entry.update(step=reason, paused=paused)
        set_due(entry, item.get("due", time.time() + delay))
        if monitor:
            monitor.finish(item, entry, reason)
        save_state()
        remaining = max(0, round(entry["due"] - time.time()))
        label = (entry["outcome"] + " · " if entry.get("outcome") else "") + reason
        log(job["key"], label, "" if paused else f"· {remaining}s", "· Xác nhận", entry.get("ok", "—"))
        if dashboard:
            dashboard.finish_job(job["key"])
        if not page.is_closed():
            if readable:
                try:
                    await page.goto("about:blank", wait_until="commit", timeout=5000)
                except (BrowserError, RuntimeError):
                    readable = False
            if not readable:
                try:
                    await asyncio.wait_for(page.close(), 5)
                except (BrowserError, RuntimeError, asyncio.TimeoutError):
                    pass


class ScheduleError(Exception):
    """Abort the whole browser when a shared deadline cannot be secured."""


async def coordinated_job(schedule, lease, job, page, entry, folder, save_state, show, dashboard=None, monitor=None):
    # If the runner is cancelled, leave the reservation to expire on Redis.
    async def protect(seconds):
        try:
            await schedule.protect(lease, max(15, seconds))
        except Exception:
            raise ScheduleError("Không thể gia hạn lịch chung") from None

    await asyncio.wait_for(run_job(job, page, entry, folder, save_state, show, False, protect, dashboard, monitor),
                           HARD_LIMIT + 90)
    try:
        await schedule.cooldown(lease, max(15, entry["due"] - time.time()))
    except Exception:
        raise RuntimeError("Không lưu được lịch chung, dừng để tránh chạy trùng") from None


async def run(pw, cfg, folder, show=False, test=False, schedule=None, heartbeat=None, discord=None):
    queue = jobs(cfg, show)
    log("Likes / Followers · AUTOTIK_WEB_MODE =", web_mode(show))
    if not test:
        proxy = proxy_config()
        if proxy:
            log("Proxy trình duyệt: bật (" + urlparse(proxy["server"]).scheme + " · ẩn địa chỉ · fail-closed)")
        else:
            log("Proxy trình duyệt: tắt")
    log("Website:", ", ".join(cfg["sites"]), "·", len(queue), "tác vụ · AdBlock:", "off (test)" if test else _adblock_mode())
    state_file = folder / "status.json"
    data = json.loads(state_file.read_text(encoding="utf8")) if state_file.exists() else {}
    for j in queue:
        entry = data.get(j["key"], {})
        if entry.get("target") != j["target"]:
            data[j["key"]] = {"target": j["target"], "due": 0, "step": "Đợi chạy"}
        elif show:
            entry.pop("paused", None)

    def save_state():
        save(state_file, data)

    monitor = None if test else monitoring.Monitor(folder, data, queue, log)
    diagnostic_names = [f"{host}-{service}" for host in SITES for service in PATHS]
    next_cleanup = 0
    dashboard = None
    tg_task = None
    if not test and (discord or telegram_enabled()):
        dashboard = TelegramDashboard(folder, cfg["sites"], queue, data, monitor, discord)
        tg_task = asyncio.create_task(dashboard.loop())

    channels = None
    notices = []
    if dashboard and discord:
        channels = discord_channels.Channels(dashboard, _tg_service_name(), folder)
        notices = [asyncio.create_task(channels.loop(role)) for role in (*channels.hooks, "cloudflare")]
    busy = {}
    ctx = None
    peak = 0
    worker_pages = []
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
                if schedule is not None and not test:
                    try:
                        wait, lease = await schedule.reserve(job, HARD_LIMIT + 300)
                    except Exception:
                        raise RuntimeError("Không lấy được khóa lịch chung, dừng để tránh chạy trùng") from None
                    if wait:
                        entry = data[job["key"]]
                        entry["step"] = "Chờ lịch chung"
                        set_due(entry, time.time() + wait)
                        entry.pop("outcome", None)
                        monitor.reset(job["key"], entry["due"])
                        save_state()
                        log(job["key"], entry["step"], wait, "giây")
                        if dashboard:
                            dashboard.ping()
                        continue
                if ctx is None:
                    ctx = await launch(pw, cfg, folder, show, test)
                    worker_pages = list(ctx.pages)
                if getattr(type(ctx), "seleniumbase", False):
                    worker_pages = list(ctx.pages)
                used = {page for page, task in busy.values()}
                worker_pages = [p for p in worker_pages if not p.is_closed()]
                page = next((p for p in worker_pages if p not in used and p.url == "about:blank"), None)
                if page is None:
                    page = await ctx.new_page()
                    if not getattr(type(ctx), "seleniumbase", False) and not test and ad_domains():
                        await filter_page(page, ad_domains())
                    worker_pages.append(page)
                if not getattr(type(ctx), "seleniumbase", False):
                    page.set_default_timeout(12000)
                args = (job, page, data[job["key"]], folder, save_state, show)
                if lease is not None:
                    task = asyncio.create_task(coordinated_job(schedule, lease, *args, dashboard=dashboard, monitor=monitor))
                else:
                    task = asyncio.create_task(run_job(*args, test, dashboard=dashboard, monitor=monitor))
                busy[job["host"]] = (page, task)
                peak = max(peak, len(busy))
            if busy:
                await asyncio.wait([task for _, task in busy.values()], timeout=1,
                                   return_when=asyncio.FIRST_COMPLETED)
                for host, (_, task) in list(busy.items()):
                    if task.done():
                        del busy[host]
                        await task
                continue
            if ctx:
                await asyncio.wait_for(ctx.close(), 15)
                ctx = None
            if test:
                assert peak <= cfg["max_pages"]
                assert all(data[j["key"]]["ok"] == 0 for j in queue)
                restored = json.loads(state_file.read_text(encoding="utf8"))
                assert not eligible(queue, restored, {}, cfg["max_pages"], time.time())
                assert len(eligible(queue, restored, {}, 1, time.time() + 800)) == 1
                log("PASS", len(queue), "trang mô phỏng · tối đa", peak, "trang · không gửi yêu cầu thật")
                return
            pending = [data[j["key"]]["due"] for j in queue if not data[j["key"]].get("paused")]
            if not pending:
                # Stay stopped under Docker restart: unless-stopped.
                await asyncio.sleep(2)
                continue
            await asyncio.sleep(max(0, min(5, min(pending) - time.time())))
    finally:
        if heartbeat is not None:
            heartbeat.close()
        tasks = [task for _, task in busy.values()]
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
        if ctx:
            await asyncio.wait_for(ctx.close(), 15)


async def main(args):
    args.discord = None if args.test else discord_notify.configured(ROOT / "data", log, save)
    if args.discord:
        log("[Discord] Kênh chính · Telegram dự phòng", "bật" if telegram_enabled() else "tắt")
    if not args.test and telegram_enabled():
        _tg_restore(ROOT / "data")
    cfg=load_config()
    if sys.platform == "linux" and not args.test:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    await run_app(args, cfg)


async def run_app(args, cfg):
    if sys.platform == "linux" and not args.show:
        os.environ.setdefault("MALLOC_ARENA_MAX", "2")
    async with browser_engine() as pw:
        if args.test:
            with tempfile.TemporaryDirectory() as folder:
                await run(pw,cfg,Path(folder),test=True)
            return
        folder=ROOT/"data"
        folder.mkdir(exist_ok=True)
        with single_runner(folder):
            (folder/"STOP").unlink(missing_ok=True)
            log("AutoTik Lite · tối đa",cfg["max_pages"],"trang · Ctrl+C để dừng")
            async with connect(os.getenv("AUTOTIK_REDIS_URL")) as schedule:
                log("Lịch chung Redis" if schedule else "Lịch cục bộ, không đồng bộ giữa các máy")
                heartbeat = Heartbeat(log) if os.getenv("AUTOTIK_HEARTBEAT") == "1" else None
                await run(pw, cfg, folder, args.show, schedule=schedule, heartbeat=heartbeat, discord=args.discord)

if __name__=="__main__":
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    parser=argparse.ArgumentParser()
    parser.add_argument("--test",action="store_true",help="Kiểm tra bằng trang giả lập ngoại tuyến")
    parser.add_argument("--show",action="store_true",help="Hiện trình duyệt khi đến lịch chạy")
    parser.add_argument("--check-proxy",action="store_true",help="Kiểm tra kết nối proxy trình duyệt (không in IP thô)")
    args=parser.parse_args()
    if args.check_proxy:
        try:
            sys.exit(check_proxy())
        except ValueError as err:
            log("Không thể kiểm tra proxy:", err)
            sys.exit(1)
    try:
        asyncio.run(main(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("Đã dừng")
    except (BrowserError,ValueError,OSError,RuntimeError,KeyError,ScheduleError) as err:
        log("Không thể chạy:",err)
        message = f"❌ Tool dừng do lỗi: {type(err).__name__}. Xem log dịch vụ."
        hook = args.discord and args.discord.channels.get("alerts", args.discord)
        sent = not args.test and hook and hook.send(
            f"[{_tg_service_name()}] {message}", 0xED4245, alert=True)
        if not args.test and not sent and telegram_enabled() and time.monotonic() >= _tg_blocked_until:
            # The async writer has exited. Preserve the gap after its final edit.
            time.sleep(max(0, _tg_next_write - time.monotonic()))
            send_telegram_sync(message)
        sys.exit(1)
