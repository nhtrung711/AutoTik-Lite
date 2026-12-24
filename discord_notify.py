"""Discord webhook transport with separate state and backoff per channel."""
import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime


def enabled(key, default=True):
    value = os.getenv(key, "").strip().lower()
    return value in ("1", "true", "yes", "on") if value else default


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def configured(folder, log, save):
    url = os.getenv("DISCORD_WEBHOOK_URL", "").strip().rstrip("/")
    if not enabled("DISCORD_ENABLED", bool(url)):
        return None
    pattern = r"https://discord\.com/api/(?:v10/)?webhooks/[0-9]+/[A-Za-z0-9._-]+"
    if not re.fullmatch(pattern, url):
        log("[Discord] Thiếu hoặc sai URL webhook, bỏ qua Discord")
        return None
    primary = Webhook(url, folder, log, save)
    seen = {url.split("/")[-2]}
    for role in ("alerts", "daily", "logs"):
        key = f"DISCORD_{role.upper()}_WEBHOOK_URL"
        endpoint = os.getenv(key, "").strip().rstrip("/")
        if not endpoint:
            continue
        if not re.fullmatch(pattern, endpoint) or endpoint.split("/")[-2] in seen:
            log("[Discord]", key, "không hợp lệ hoặc trùng, bỏ qua")
            continue
        seen.add(endpoint.split("/")[-2])
        primary.channels[role] = Webhook(endpoint, folder, log, save, role)
    if primary.channels:
        log("[Discord] Kênh bổ sung", ", ".join(primary.channels))
    return primary


class Webhook:
    def __init__(self, url, folder, log, save, role="dashboard"):
        self.channels = {}
        self.lock = threading.Lock()
        self.role = role
        self.url = url
        self.log = log
        self.save = save
        self.path = folder / f"discord_{role}.json"
        self.scope = hashlib.sha256(url.encode()).hexdigest()
        self.mid = None
        self.retry_at = self.until = 0
        self.open = urllib.request.build_opener(NoRedirect()).open
        try:
            state = json.loads(self.path.read_text(encoding="utf8"))
            if state.get("scope") == self.scope:
                mid = state.get("message_id")
                if isinstance(mid, str) and re.fullmatch("[0-9]+", mid):
                    self.mid = mid
                until = float(state.get("until", 0))
                if math.isfinite(until) and until > time.time():
                    stamp = datetime.fromtimestamp(until).astimezone().isoformat()
                    self.until = until
                    self.retry_at = time.monotonic() + until - time.time()
                    log("[Discord] Khôi phục mốc thử lại", stamp)
        except FileNotFoundError:
            pass
        except (ValueError, AttributeError, TypeError, OSError, OverflowError):
            log("[Discord] Không đọc được trạng thái webhook")

    def persist(self):
        try:
            self.save(self.path, {"scope": self.scope, "message_id": self.mid, "until": self.until})
        except OSError:
            self.log("[Discord] Không lưu được trạng thái webhook")

    def pause(self, reason, seconds):
        self.retry_at = time.monotonic() + seconds
        self.until = time.time() + seconds
        self.persist()
        self.log("[Discord]", self.role, reason, "· thử lại từ",
                 datetime.fromtimestamp(self.until).astimezone().isoformat(timespec="seconds"))
        return False

    def send(self, text, color, *, alert=False, stopped=False, silent=False, embed=None):
        with self.lock:
            return self._send(text, color, alert, stopped, silent, embed)

    def _send(self, text, color, alert, stopped, silent, embed):
        if time.monotonic() < self.retry_at or (stopped and not self.mid):
            return False
        edit = self.mid and not alert
        endpoint = "/messages/" + self.mid if edit else "?wait=true"
        body = {"allowed_mentions": {"parse": []},
                "embeds": [embed or {"description": text[:4000], "color": color}]}
        if (silent or not alert) and not edit:
            body["flags"] = 4096  # SUPPRESS_NOTIFICATIONS
        request = urllib.request.Request(
            self.url + endpoint, method="PATCH" if edit else "POST",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
                                                     "User-Agent": "AutoTik-Lite/1.0"})
        try:
            with self.open(request, timeout=6) as response:
                mid = json.load(response)["id"]
                if not isinstance(mid, str) or not re.fullmatch("[0-9]+", mid):
                    raise ValueError
        except urllib.error.HTTPError as exc:
            try:
                error = json.load(exc)
                if not isinstance(error, dict):
                    error = {}
            except Exception:
                error = {}
            if edit and exc.code == 404 and error.get("code") == 10008:
                self.mid = None
                return self.pause("Tin đã bị xóa", 15)
            if exc.code == 429:
                try:
                    delay = float(error.get("retry_after", (exc.headers or {}).get("Retry-After")))
                    if not math.isfinite(delay) or delay <= 0:
                        raise ValueError
                    datetime.fromtimestamp(time.time() + delay + 2)
                except (TypeError, ValueError, OverflowError, OSError):
                    delay = 60
                return self.pause("HTTP 429", math.ceil(delay) + 1)
            return self.pause(f"HTTP {exc.code}", 300 if exc.code in (401, 403, 404) else 60)
        except Exception as exc:
            return self.pause(type(exc).__name__, 60)

        changed = not alert and mid != self.mid
        if changed:
            self.mid = mid
            self.log("[Discord] Đã tạo bảng")
        if self.retry_at:
            self.log("[Discord] Đã phục hồi")
            self.retry_at = self.until = 0
            changed = True
        if changed:
            self.persist()
        return True
