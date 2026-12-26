"""Regression tests for legitimate Turnstile timing grace, settle window, popup safety, and Discord fallback."""
import asyncio
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord_channels
import discord_notify
import main
import monitoring
from test_runner import snapshot


class CloudflareTimingAndSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pw = await main.async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.cfg = dict(main.load_config(), username="test.711", sites=list(main.SITES),
                        video="https://www.tiktok.com/@test.711/video/1234567890123456789")
        self.ctx = await main.launch(pw, self.cfg, Path(tmp.name), test=True)
        self.addAsyncCleanup(self.ctx.close)

    async def test_turnstile_script_grace_waits_before_first_search_on_all_six_forms(self):
        jobs = main.jobs(self.cfg)
        self.assertEqual(len(jobs), 6)
        for job in jobs:
            with self.subTest(job=job["key"]):
                page = await self.ctx.new_page()
                try:
                    await page.goto(job["url"])
                    await page.clock.install()
                    placeholder = "username" if job["service"] == "follow" else "TikTok video URL"
                    # Stub script tag without actually loading external network.
                    await page.set_content(f"""
                        <script type="text/plain" src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>
                        <form onsubmit="event.preventDefault(); window.count++">
                            <input placeholder="{placeholder}" value="{job['target']}">
                            <button>Search</button>
                        </form><script>window.count=0</script>""")
                    await main.read(page, job)
                    await asyncio.sleep(0.2)
                    await page.clock.run_for(1200)
                    self.assertEqual(await page.evaluate("count"), 0, "Should wait for Turnstile script grace")
                    status = await main.read(page, job)
                    self.assertEqual(status["step"], "Chờ Cloudflare")
                    await page.clock.run_for(2800)
                    self.assertEqual(await page.evaluate("count"), 1, "Should proceed after 2.5s grace")
                finally:
                    await page.close()

    async def test_follow_dismiss_popup_never_clicks_dialog_allow_or_not_now(self):
        job = main.jobs(dict(self.cfg, services=["follow"], sites=["tikfollowers.com"]))[0]
        page = await self.ctx.new_page()
        try:
            await page.goto(job["url"])
            await page.clock.install()
            await page.set_content("""
                <main>Unlock more content · View a short ad</main>
                <div role="dialog" style="display:block;width:300px;height:120px">
                    <button onclick="window.clicked.push('Allow')">Allow</button>
                    <button onclick="window.clicked.push('Other')">Other</button>
                </div>
                <script>window.clicked=[]</script>""")
            await main.read(page, job)
            await asyncio.sleep(0.2)
            await page.clock.run_for(1500)
            self.assertEqual(await page.evaluate("clicked"), [])
        finally:
            await page.close()

    async def test_follow_dismiss_popup_clicks_explicit_close_for_english_ad(self):
        job = main.jobs(dict(self.cfg, services=["follow"], sites=["tikfollowers.com"]))[0]
        page = await self.ctx.new_page()
        try:
            await page.goto(job["url"])
            await page.clock.install()
            await page.set_content("""
                <main>Unlock more content · View a short ad</main>
                <button aria-label="Close" onclick="window.popupClosed=true;this.remove()">X</button>
                <script>window.popupClosed=false</script>""")
            await main.read(page, job)
            await asyncio.sleep(0.2)
            await page.clock.run_for(1500)
            self.assertTrue(await page.evaluate("popupClosed"))
        finally:
            await page.close()

    async def test_bridge_respects_normal_mode_on_views(self):
        with patch.dict(os.environ, AUTOTIK_WEB_MODE="normal"):
            job = main.jobs(dict(self.cfg, services=["views"], sites=["tikfollowers.com"]))[0]
        page = await self.ctx.new_page()
        try:
            await page.goto(job["url"])
            await page.clock.install()
            await page.set_content("""
                <style>@keyframes spin { from { opacity: 0.5; } to { opacity: 1; } }
                #anim { width: 20px; height: 20px; animation: spin 1s linear infinite; }</style>
                <main>Send again in 12:59</main><div id="anim"></div>""")
            await main.read(page, job)
            await page.clock.run_for(500)
            await main.read(page, job)
            states = await page.evaluate("document.getAnimations().map(a => a.playState)")
            self.assertTrue(states and all(s == "running" for s in states), states)
        finally:
            await page.close()

    async def test_cf_success_not_treated_as_timeout(self):
        job = main.jobs(dict(self.cfg, services=["follow"], sites=["tikfollowers.com"]))[0]
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock())
        entry = {}
        states = [
            dict(snapshot(), step="Tìm tài khoản", cloudflare="success"),
            dict(snapshot(300), step="Chờ lượt tiếp theo", cloudflare="success"),
            dict(snapshot(299), step="Chờ lượt tiếp theo", cloudflare="success"),
        ]
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "CLOUDFLARE_WAIT", 0), \
                patch.object(main, "log"), patch.object(main, "read", AsyncMock(side_effect=states)), \
                patch.object(main.asyncio, "sleep", AsyncMock()), patch.object(main, "PAUSE", 0):
            monitor = monitoring.Monitor(Path(folder), {job["key"]: entry}, [job], Mock())
            await main.run_job(job, page, entry, Path(folder), Mock(), False, False, monitor=monitor)
        self.assertNotIn("cf_notice", entry)
        self.assertEqual(entry["step"], "Chờ lượt tiếp theo")

    async def test_cf_settle_window_avoids_instant_900s_on_transient_text(self):
        job = main.jobs(dict(self.cfg, services=["likes"], sites=["tikfollowers.com"]))[0]
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock())
        entry = {}
        popup = {"dialog": False, "phrase": "security check", "securityRequired": True, "location": "page"}
        states = [
            dict(snapshot(), step="Chờ Cloudflare", cloudflare="waiting"),
            dict(snapshot(), step="Xác minh / Popup", cloudflare="", popup=popup),
            dict(snapshot(400), step="Chờ lượt tiếp theo", cloudflare=""),
            dict(snapshot(399), step="Chờ lượt tiếp theo", cloudflare=""),
        ]
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "CLOUDFLARE_SETTLE", 3.0), \
                patch.object(main, "log"), patch.object(main, "read", AsyncMock(side_effect=states)), \
                patch.object(main.asyncio, "sleep", AsyncMock()), patch.object(main, "PAUSE", 0):
            monitor = monitoring.Monitor(Path(folder), {job["key"]: entry}, [job], Mock())
            await main.run_job(job, page, entry, Path(folder), Mock(), False, False, monitor=monitor)
        self.assertNotIn("security_required", entry)
        self.assertEqual(entry["step"], "Chờ lượt tiếp theo")

    async def test_cf_settle_window_still_yields_when_security_persists(self):
        job = main.jobs(dict(self.cfg, services=["likes"], sites=["tikfollowers.com"]))[0]
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock())
        entry = {}
        popup = {"dialog": False, "phrase": "security check", "securityRequired": True, "location": "page"}
        states = [
            dict(snapshot(), step="Chờ Cloudflare", cloudflare="waiting"),
            dict(snapshot(), step="Xác minh / Popup", cloudflare="", popup=popup),
            dict(snapshot(), step="Xác minh / Popup", cloudflare="", popup=popup),
        ]
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "CLOUDFLARE_SETTLE", 0), \
                patch.object(main, "log"), patch.object(main, "read", AsyncMock(side_effect=states)), \
                patch.object(main.asyncio, "sleep", AsyncMock()), patch.object(main, "PAUSE", 0):
            monitor = monitoring.Monitor(Path(folder), {job["key"]: entry}, [job], Mock())
            await main.run_job(job, page, entry, Path(folder), Mock(), False, False, monitor=monitor)
        self.assertTrue(entry.get("security_required"))
        self.assertEqual(entry["step"], "Web yêu cầu xác minh")

    async def test_transient_error_preserves_security_flags(self):
        job = main.jobs(dict(self.cfg, services=["follow"], sites=["tikfollowers.com"]))[0]
        page = Mock(is_closed=Mock(return_value=False),
                    goto=AsyncMock(side_effect=main.BrowserError("net::ERR_PROXY_CONNECTION_FAILED")),
                    close=AsyncMock())
        entry = {"security_required": True, "cf_notice": "manual", "step": "Cloudflare cần xác minh"}
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "log"):
            monitor = monitoring.Monitor(Path(folder), {job["key"]: entry}, [job], Mock())
            await main.run_job(job, page, entry, Path(folder), Mock(), False, False, monitor=monitor)
        self.assertTrue(entry.get("security_required"))
        self.assertEqual(entry.get("cf_notice"), "manual")


class ProxyCheckAndDiscordGapTests(unittest.IsolatedAsyncioTestCase):
    def test_check_proxy_uses_tailscale_default_loopback(self):
        seen = {}

        class FakeOpener:
            def open(self, req, timeout=10):
                seen["called"] = True
                raise ConnectionRefusedError("down")

        with patch.dict(os.environ, {"AUTOTIK_TS_ENABLED": "1", "AUTOTIK_TS_HTTP_PORT": "1156"}, clear=True), \
                patch.object(main.urllib.request, "build_opener", return_value=FakeOpener()), \
                patch.object(main.urllib.request, "urlopen", side_effect=OSError("skip")):
            rc = main.check_proxy()
        self.assertEqual(rc, 1)
        self.assertTrue(seen.get("called"))

    async def test_cloudflare_fallback_respects_next_discord_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            hook = discord_notify.Webhook(
                "https://discord.com/api/webhooks/1/tok", folder, lambda *a: None, main.save
            )
            calls = []
            hook.send = lambda *a, **kw: calls.append((a, kw)) or True
            data = {"site/views": {"target": "t", "due": 0, "cf_notice": "timeout"}}
            queue = [{"key": "site/views", "service": "views"}]
            mon = monitoring.Monitor(folder, data, queue, lambda *a: None)
            board = main.TelegramDashboard(folder, ["site"], queue, data, mon, hook)
            ch = discord_channels.Channels(board, "svc", folder)
            board.next_discord = time.monotonic() + 30
            await ch.cloudflare()
            self.assertEqual(calls, [])
            board.next_discord = 0
            await ch.cloudflare()
            self.assertEqual(len(calls), 1)
            self.assertGreater(board.next_discord, time.monotonic())
