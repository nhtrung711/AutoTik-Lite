"""Presentation and optional Discord channels. No browser or scheduling controls."""
import asyncio
from datetime import datetime, timedelta
import json
import re
import time

import monitoring


def meter(percent, *, resource=False):
    n = min(10, max(0, int(percent / 10 + 0.5)))
    block = "🟩"
    if resource:
        block = "🟥" if percent >= 90 else "🟨" if percent >= 70 else "🟩"
    return block * n + "⬛" * (10 - n)


def resources(sample):
    cpu = re.search(r"CPU (\d+)%", sample)
    if cpu:
        sample = sample.replace(cpu[0], f"CPU  {meter(int(cpu[1]), resource=True)}  {cpu[1]}%")
    ram = re.search(r"RAM (\d+)/(\d+) MiB", sample)
    if ram and int(ram[2]):
        pct = round(100 * int(ram[1]) / int(ram[2]))
        sample = sample.replace(ram[0], f"RAM  {meter(pct, resource=True)}  {pct}%\n💾 {ram[1]}/{ram[2]} MiB")
    return sample.replace(" · RAM", "\nRAM").replace(" · Uptime", "\n⏱ Uptime")


def dashboard(board, name, text, color, stopped):
    # Reuse the status summary sent to Telegram, but lay out task data as native fields.
    summary = text.splitlines()[1]
    fields = []
    icons = {"follow": "👤", "likes": "❤️", "views": "👁️"}
    now = time.time()
    for job in board.queue:
        key, service = job["key"], job["service"]
        entry = board.data.get(key, {})
        label = service.upper() if len(board.sites) == 1 else key
        step = str(entry.get("step") or "Đợi chạy")[:80]
        if stopped:
            lines = ["🔴 Đã dừng"]
        elif key in board.active:
            lines = ["⏳ " + step]
            metric = str(entry.get("metric") or "")[:80]
            match = re.search(r"(\d{1,3})%", metric)
            if match:
                lines.append(meter(int(match[1])) + "  " + metric)
            elif metric:
                lines.append(metric)
            if entry.get("alert"):
                lines.append("⚠️ " + str(entry["alert"])[:80])
        elif entry.get("paused"):
            lines = ["⏸ Đã tạm dừng"]
        else:
            due = entry.get("due") or 0
            when = f"<t:{int(due)}:R>" if due > now else "Sắp chạy"
            icon = "🕒" if step in (*monitoring.WAIT_STEPS, "Đợi chạy") else "⚠️"
            lines = [f"{icon} {step} · {when}"]
            if entry.get("outcome"):
                lines.append(str(entry["outcome"])[:70])
        lines.append(f"✅ OK **{entry.get('ok', 0)}**　·　Lỗi bước **{entry.get('errors', 0)}**")
        fields.append({"name": f"{icons.get(service, '•')}  {label}", "value": "\n".join(lines)[:480]})
    if board.monitor:
        if not stopped:
            late = board.monitor.stalled()
            if late:
                summary += "\n⚠️ Chậm tiến độ · " + ", ".join(late)
        fields.append({"name": "🖥️  TÀI NGUYÊN", "value": resources(board.monitor.resources.sample())})
        fields.append({"name": "📊  HÔM NAY", "value": board.monitor.daily.summary().removeprefix("Hôm nay · ")})
    return {"title": f"{name}  ·  {', '.join(board.sites)}"[:240], "description": summary,
            "color": color, "fields": fields, "footer": {"text": "AutoTik Lite  •  Cập nhật"},
            "timestamp": datetime.now().astimezone().isoformat()}


def daily_text(day, row):
    lines = [f"📊 **Tổng kết {day}**"]
    totals = dict.fromkeys(monitoring.FIELDS, 0)
    for key, stats in sorted(row["jobs"].items()):
        lines.append(f"**{key}** · OK {stats['ok']} · Lỗi bước {stats['errors']} · Lượt lỗi {stats['failed']}")
        for field in totals:
            totals[field] += stats[field]
    lines.extend(["", f"**Tổng OK {totals['ok']}** · Lỗi bước {totals['errors']} · Lượt lỗi {totals['failed']}",
                  f"Popup chặn {totals['popup']} · Sau OK {totals['after_ok']} · Restart {row['restarts']}"])
    return "\n".join(lines)


class Channels:
    """Keep low-frequency notices independent of the dashboard cooldown."""
    def __init__(self, board, name, folder):
        self.board = board
        self.monitor = board.monitor
        self.primary = board.discord
        self.hooks = self.primary.channels
        self.name = name
        self.report_file = folder / "discord_report_sent.json"
        self.report_day = None
        self.hot = 0
        self.ram_warned = False
        self.failing = set()
        self.verifying = set()
        self.cf_sent = {}
        self.previous = None
        self.log_retry = 0
        self.stop = asyncio.Event()
        try:
            self.report_day = json.loads(self.report_file.read_text(encoding="utf8"))["day"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    async def post(self, role, message, color, silent=True):
        hook = self.hooks[role]
        if time.monotonic() < hook.retry_at:
            return False
        return await asyncio.to_thread(hook.send, f"**{self.name}**\n{message}", color,
                                       alert=True, silent=silent)

    async def report(self):
        day = (datetime.now().date() - timedelta(days=1)).isoformat()
        row = self.monitor.daily.days.get(day)
        if row is None or self.report_day == day:
            return
        if await self.post("daily", daily_text(day, row), 0x3498DB):
            self.report_day = day
            self.primary.log("[Discord] Đã gửi tổng kết", day)
            try:
                self.primary.save(self.report_file, {"day": day})
            except OSError:
                self.primary.log("[Discord] Không lưu được ngày báo cáo")

    async def events(self):
        state = (bool(self.primary.retry_at), tuple(sorted(self.board.active)))
        if state == self.previous or time.monotonic() < self.log_retry:
            return
        if self.previous is None:
            msg = "🟢 Khởi động · " + ", ".join(self.board.sites)
        elif state[0] != self.previous[0]:
            msg = "⚠️ Dashboard Discord đang chờ thử lại" if state[0] else "🟢 Dashboard Discord đã phục hồi"
        else:
            msg = "▶ Đang chạy · " + ", ".join(state[1]) if state[1] else "💤 Đang chờ lịch"
        if await self.post("logs", msg, 0x5865F2):
            self.previous = state
        else:
            self.log_retry = time.monotonic() + 60

    async def alerts(self):
        # Stall alerts use the same channel but retain the original deduplication.
        now = time.monotonic()
        if self.board.dashboard_blocked(now):
            await self.board.notify_stalls(now)
        sample = self.monitor.resources.sample()
        ratio = re.search(r"RAM (\d+)/(\d+) MiB", sample)
        messages = []
        if ratio and int(ratio[2]):
            pct = 100 * int(ratio[1]) / int(ratio[2])
            self.hot = min(3, self.hot + 1) if pct >= 90 else 0
            if pct < 85:
                self.ram_warned = False
        else:
            self.hot = 0  # An unavailable measurement breaks the consecutive streak.
        high = self.hot >= 3 and not self.ram_warned
        if high:
            messages.append(f"⚠️ RAM ≥ 90% trong 3 lần đo liên tiếp\n{sample}")
        failed = {k for k in self.monitor.since if self.board.data[k].get("outcome") == "Lượt lỗi"}
        self.failing.intersection_update(failed)
        if failed - self.failing:
            messages.append("⚠️ Lượt lỗi · " + ", ".join(sorted(failed - self.failing)))
        # Keep the flag between polls and during a recheck. Rearm after recovery.
        checks = {k for k in self.monitor.since if self.board.data[k].get("security_required")
                  and not self.board.data[k].get("cf_notice")}
        self.verifying.intersection_update(checks)
        if checks - self.verifying:
            messages.append("🔐 Web yêu cầu xác minh · " + ", ".join(sorted(checks - self.verifying))
                            + "\nKiểm tra trực tiếp trên website. Tác vụ sẽ kiểm tra lại sau 15 phút.")
        if messages and await self.post("alerts", "\n".join(messages), 0xED4245, silent=False):
            self.ram_warned |= high
            self.failing = failed
            self.verifying = checks

    async def cloudflare(self):
        # A fast notification loop is independent of the 30s resource sampling interval.
        notices = {k: self.board.data[k].get("cf_notice") for k in self.monitor.since}
        current = {k: v for k, v in notices.items() if v in ("manual", "timeout")}
        self.cf_sent = {k: v for k, v in self.cf_sent.items() if k in current}
        pending = {k: v for k, v in current.items() if k not in self.cf_sent
                   or (v == "manual" and self.cf_sent[k] == "timeout")}
        if not pending:
            return
        hook = self.hooks.get("alerts", self.primary)
        now = time.monotonic()
        if now < hook.retry_at:
            return
        if hook is self.primary and now < self.board.next_discord:
            return
        lines = [f"**{self.name}** · Cloudflare"]
        for key, mode in sorted(pending.items()):
            detail = "Cần xác minh thủ công" if mode == "manual" else "Chưa thấy xác minh hoàn tất sau 90 giây"
            lines.append(f"🔐 **{key}** · {detail}")
        lines.append("Kiểm tra trong chính trình duyệt đang chạy tác vụ. Không gửi mã xác minh qua Discord.")
        if hook is self.primary:
            self.board.next_discord = now + 15.0
        if await asyncio.to_thread(hook.send, "\n".join(lines), 0xFEE75C, alert=True):
            self.cf_sent.update(pending)

    async def loop(self, role):
        action = {"daily": self.report, "alerts": self.alerts, "logs": self.events,
                  "cloudflare": self.cloudflare}[role]
        while not self.stop.is_set():
            try:
                await action()
            except Exception as exc:
                self.primary.log("[Discord]", role, type(exc).__name__)
            delay = 3 if role == "cloudflare" else 30
            if role == "daily":
                now = datetime.now()
                midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                delay = min(delay, max(1, (midnight - now).total_seconds()))
            try:
                await asyncio.wait_for(self.stop.wait(), delay)
            except asyncio.TimeoutError:
                pass
        if role == "logs":
            await self.post("logs", "🔴 Dừng dịch vụ", 0x747F8D)
