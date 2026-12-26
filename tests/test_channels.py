"""Four-channel integration tests with no network or actual credentials."""
import asyncio
from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

import discord_channels as ui
import discord_notify
import main
import monitoring

URL = "https://discord.com/api/webhooks/{}/demo"
ENV = {"DISCORD_ENABLED": "1", "TG_ENABLED": "0", "DISCORD_WEBHOOK_URL": URL.format(1),
       "DISCORD_ALERTS_WEBHOOK_URL": URL.format(2), "DISCORD_DAILY_WEBHOOK_URL": URL.format(3),
       "DISCORD_LOGS_WEBHOOK_URL": URL.format(4), "SERVICE_NAME": "worker-1"}


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.calls = []
        self.log = Mock()
        def request(req, timeout):
            role = req.full_url.split("/")[5]
            self.calls.append((role, req.method, json.loads(req.data)))
            return io.BytesIO(b'{"id":"123"}')
        for p in (patch.dict(os.environ, ENV),
                  patch("urllib.request.build_opener", side_effect=lambda *a: Mock(open=request)),
                  patch("urllib.request.urlopen", side_effect=AssertionError("network"))):
            p.start()
            self.addCleanup(p.stop)
        self.primary = discord_notify.configured(self.folder, self.log, main.save)
        self.jobs = [{"service": s, "key": "site/"+s} for s in main.PATHS]
        self.data = {j["key"]: {"step":"Chờ lượt tiếp theo", "due":4102444800} for j in self.jobs}
        self.monitor = monitoring.Monitor(self.folder, self.data, self.jobs, self.log)
        self.board = main.TelegramDashboard(self.folder, ["site"], self.jobs, self.data,
                                            self.monitor, self.primary)
        self.channels = ui.Channels(self.board, "worker-1", self.folder)

    async def test_embed_and_patch(self):
        self.board.active.add("site/views")
        self.data["site/views"].update(metric="70%", step="Đang gửi", ok=2)
        self.monitor.resources.sample = Mock(return_value="CPU 50% · RAM 390/488 MiB · Uptime 1h00m")
        await self.board.push()
        role, method, body = self.calls[0]
        self.assertEqual((role, method), ("1", "POST"))
        embed = body["embeds"][0]
        self.assertIn("worker-1", embed["title"])
        self.assertEqual(len(embed["fields"]), 5)
        self.assertIn("<t:4102444800:R>", embed["fields"][0]["value"])
        self.assertIn("🟩"*7+"⬛"*3, embed["fields"][2]["value"])
        self.assertIn("80%", embed["fields"][3]["value"])
        self.assertIn("Restart", embed["fields"][4]["value"])
        self.board.next_discord = 0
        await self.board.push(stopped=True)
        self.assertEqual(self.calls[-1][:2], ("1","PATCH"))

    async def test_independent_cooldowns_and_stall(self):
        self.primary.pause("HTTP 429", 500)
        self.monitor.stalled = Mock(return_value=["site/views"])
        await self.channels.alerts()
        await self.channels.alerts()
        await self.channels.events()
        self.assertEqual([c[0] for c in self.calls], ["2","4"])
        self.assertNotIn("flags", self.calls[0][2])
        self.assertEqual(self.calls[1][2]["flags"],4096)
        self.assertIsNone(self.primary.mid)

    async def test_security_alert_rearms_only_after_recovery(self):
        # Isolate this alert from unrelated RAM warnings on busy CI hosts.
        self.monitor.resources.sample = Mock(return_value="RAM 100/512 MiB")
        entry = self.data["site/views"]
        entry["security_required"] = True
        await self.channels.alerts()
        self.board.active.add("site/views")
        await self.channels.alerts()
        self.assertEqual(len(self.calls), 1)
        role, _, body = self.calls[0]
        self.assertEqual(role, "2")
        self.assertIn("Web yêu cầu xác minh", body["embeds"][0]["description"])
        self.assertNotIn("flags", body)
        entry.pop("security_required")
        await self.channels.alerts()
        entry["security_required"] = True
        await self.channels.alerts()
        self.assertEqual(len(self.calls), 2)

    async def test_cloudflare_alerts_once_and_rearm(self):
        entry = self.data["site/views"]
        entry.update(security_required=True, cf_notice="manual")
        await self.channels.cloudflare()
        await self.channels.alerts()
        await self.channels.cloudflare()
        self.assertEqual(len(self.calls), 1)
        role, _, body = self.calls[0]
        self.assertEqual(role, "2")
        self.assertIn("Cần xác minh thủ công", body["embeds"][0]["description"])
        self.assertNotIn("flags", body)
        entry.clear()
        await self.channels.cloudflare()
        entry["cf_notice"] = "manual"
        await self.channels.cloudflare()
        self.assertEqual(len(self.calls), 2)

    async def test_cloudflare_dashboard_fallback_and_backoff(self):
        self.primary.channels.pop("alerts")
        entry = self.data["site/views"]
        entry["cf_notice"] = "timeout"
        self.primary.pause("offline", 60)
        await self.channels.cloudflare()
        self.assertFalse(self.calls)
        self.primary.retry_at = 0
        await self.channels.cloudflare()
        self.assertEqual(self.calls[0][:2], ("1", "POST"))
        self.assertIn("90 giây", self.calls[0][2]["embeds"][0]["description"])
        self.assertIsNone(self.primary.mid)
        entry["cf_notice"] = "manual"
        self.board.next_discord = 0
        await self.channels.cloudflare()
        self.assertEqual(len(self.calls), 2)

    async def test_failed_round_dedup(self):
        self.data["site/likes"]["outcome"] = "Lượt lỗi"
        await self.channels.alerts()
        await self.channels.alerts()
        self.assertEqual(len(self.calls),1)
        self.assertIn("site/likes",self.calls[0][2]["embeds"][0]["description"])

    async def test_ram_threshold_and_rearm(self):
        self.monitor.resources.sample = Mock(side_effect=[f"RAM {n}/100 MiB" for n in (90,92,93,99,84,91,94,95)])
        for i in range(8):
            await self.channels.alerts()
            self.assertEqual(len(self.calls), int(i>=2)+int(i>=7))

    async def test_missing_sample_breaks_ram_streak(self):
        high = "RAM 96/100 MiB"
        self.monitor.resources.sample = Mock(side_effect=[high, high, "RAM —", high])
        for _ in range(4):
            await self.channels.alerts()
        self.assertFalse(self.calls)

    async def test_midnight_restart_and_totals(self):
        with patch("monitoring.today",return_value="2026-10-01"):
            self.monitor.daily.add("site/views",ok=5,errors=3,after_ok=1)
            self.monitor.daily.add("site/likes",ok=7,failed=2)
        with patch("discord_channels.datetime") as clock:
            clock.now.return_value=datetime(2026,10,2,0,0)
            await self.channels.report()
            await self.channels.report()
            await ui.Channels(self.board,"worker-1",self.folder).report()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.calls[0][0],"3")
        text=self.calls[0][2]["embeds"][0]["description"]
        for token in ("2026-10-01","Tổng OK 12","Lượt lỗi 2","Sau OK 1","worker-1"):
            self.assertIn(token,text)

    async def test_failed_report_is_not_marked_sent(self):
        with patch("discord_channels.datetime") as clock:
            clock.now.return_value=datetime(2026,10,2)
            await self.channels.report()
            self.assertEqual(self.calls,[])
            with patch("monitoring.today",return_value="2026-10-01"):
                self.monitor.daily.add("site/views", ok=3)
            daily=self.primary.channels["daily"]
            with patch.object(daily,"open", side_effect=urllib.error.URLError("offline")):
                await self.channels.report()
            self.assertFalse(self.channels.report_file.exists())
            self.assertTrue(daily.retry_at)
            self.assertEqual(self.primary.retry_at,0)
            daily.retry_at=0
            await self.channels.report()
            self.assertTrue(self.channels.report_file.exists())

    async def test_log_transitions_stop(self):
        await self.channels.events()
        await self.channels.events()
        self.primary.pause("offline",60)
        await self.channels.events()
        self.primary.retry_at=0
        await self.channels.events()
        self.channels.stop.set()
        await self.channels.loop("logs")
        self.assertEqual([c[0] for c in self.calls],["4"]*4)
        self.assertIn("phục hồi", self.calls[2][2]["embeds"][0]["description"])

    def test_no_fake_percent_for_rss(self):
        line="Tiến trình · CPU 0.1 vCPU · RAM 88 MiB RSS · Uptime 0h01m"
        self.assertNotIn("%", ui.resources(line))
        self.assertEqual(len(ui.meter(123)),10)

    def test_ignore_bad_and_duplicate_endpoints(self):
        with patch.dict(os.environ, DISCORD_ALERTS_WEBHOOK_URL=URL.format(1),
                        DISCORD_DAILY_WEBHOOK_URL="https://example.com/demo",
                        DISCORD_LOGS_WEBHOOK_URL=""):
            hook=discord_notify.configured(self.folder,self.log,main.save)
        self.assertEqual(hook.channels,{})
        self.assertNotIn("demo",str(self.log.call_args_list))

    async def test_all_channel_shutdown(self):
        tasks=[asyncio.create_task(self.channels.loop(k)) for k in self.primary.channels]
        await asyncio.sleep(.05)
        self.channels.stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks),2)
        self.assertEqual([c[0] for c in self.calls],["4","4"])
