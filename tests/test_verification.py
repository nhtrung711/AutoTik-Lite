"""Delayed responses on the six public forms, simulated entirely offline."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import main
import monitoring
from test_runner import snapshot


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_pending_on_all_six_forms(self):
        cfg = dict(main.load_config(), username="test.711",
                   video="https://www.tiktok.com/@test.711/video/1234567890123456789")
        jobs = main.jobs(cfg)
        self.assertEqual(len(jobs), 6)
        labels = {"follow": "Send My Followers", "likes": "Send the Likes", "views": "Boost My Views"}
        with tempfile.TemporaryDirectory() as folder:
            async with main.async_playwright() as pw:
                ctx = await main.launch(pw, cfg, Path(folder), test=True)
                try:
                    for job in jobs:
                        with self.subTest(job=job["key"]):
                            page = await ctx.new_page()
                            await page.goto(job["url"])
                            await page.clock.install()
                            placeholder = "username" if job["service"] == "follow" else "https://www.tiktok.com/@username/video/123..."
                            label = labels[job["service"]] if job["host"] == "tikfames.com" else ""
                            await page.set_content(f"""
                                <form onsubmit="event.preventDefault();window.count++">
                                  <input type="text" placeholder="{placeholder}" value="{job['target']}">
                                  <button type="submit">{label}</button>
                                </form><main></main><script>window.count=0</script>""")
                            await main.read(page, job)
                            await page.wait_for_function("window.count === 1", timeout=5000)
                            await page.clock.run_for(31000)
                            status = await main.read(page, job)
                            self.assertEqual(status["errors"], 0, status)
                            self.assertEqual(await page.evaluate("count"), 1, status)
                            await page.locator("main").evaluate(
                                "(el) => el.textContent='Please complete the security check.'")
                            await page.clock.run_for(3500)
                            status = await main.read(page, job)
                            self.assertEqual(status["step"], "Xác minh / Popup")
                            self.assertTrue(status["popup"]["securityRequired"])
                            self.assertFalse(status["popup"]["dialog"])
                            self.assertEqual(status["popup"]["excerpt"], "")
                            self.assertEqual(await page.evaluate("count"), 1)
                            await page.close()
                finally:
                    await ctx.close()

    async def test_delayed_response_before_timeout(self):
        cfg = main.load_config()
        with tempfile.TemporaryDirectory() as tmp:
            async with main.async_playwright() as pw:
                ctx = await main.launch(pw, cfg, Path(tmp), test=True)
                try:
                    job = main.jobs(cfg)[-1]
                    page = await ctx.new_page()
                    await page.goto(job["url"])
                    await page.clock.install()
                    await page.set_content("""<form onsubmit="event.preventDefault();window.count++">
                      <input placeholder="TikTok video URL"><button>Search</button></form>
                      <script>window.count=0</script>""")
                    await main.read(page, job)
                    await page.wait_for_function("window.count === 1", timeout=5000)
                    await page.clock.run_for(33000)
                    await page.evaluate("document.body.innerHTML='<main>Your next free turn in 10:00</main>'")
                    await page.clock.run_for(2000)
                    status = await main.read(page, job)
                    self.assertEqual(status["seconds"], 600, status)
                    self.assertEqual(status["errors"], 0)
                    self.assertEqual(await page.evaluate("count"), 1)
                finally:
                    await ctx.close()

    async def test_unanswered_form_yields_once(self):
        cfg = main.load_config()
        with tempfile.TemporaryDirectory() as tmp:
            async with main.async_playwright() as pw:
                ctx = await main.launch(pw, cfg, Path(tmp), test=True)
                try:
                    job = main.jobs(cfg)[0]
                    page = await ctx.new_page()
                    await page.goto(job["url"])
                    await page.clock.install()
                    await page.set_content("""<form onsubmit="event.preventDefault();window.count++">
                      <input placeholder="username"><button>Search</button></form>
                      <script>window.count=0</script>""")
                    await main.read(page, job)
                    await page.wait_for_function("window.count === 1", timeout=5000)
                    await page.clock.run_for(52000)
                    status = await main.read(page, job)
                    self.assertEqual(status["step"], "Tìm kiếm quá hạn", status)
                    self.assertEqual(status["errors"], 1)
                    self.assertEqual(await page.evaluate("count"), 1)
                finally:
                    await ctx.close()

    async def turn(self, states, entry):
        job = main.jobs(main.load_config())[0]
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock())
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "log"), \
                patch.object(main, "read", AsyncMock(side_effect=states)), \
                patch.object(main.asyncio, "sleep", AsyncMock()), patch.object(main.time, "time", return_value=1000):
            monitor = monitoring.Monitor(Path(folder), {job["key"]:entry}, [job], Mock())
            await main.run_job(job, page, entry, Path(folder), Mock(), False, False, monitor=monitor)
            self.assertEqual(page.goto.await_count, 2)

    async def test_security_wait_and_recovery(self):
        entry = {}
        prompt = dict(snapshot(), step="Xác minh / Popup", popup={"securityRequired":True})
        await self.turn([prompt, prompt], entry)
        self.assertTrue(entry["security_required"])
        self.assertEqual(entry["due"], 1900)
        self.assertEqual(entry["outcome"], "Popup chặn lượt")
        self.assertEqual(entry["ok"], 0)
        with patch.object(main, "PAUSE", 0):
            await self.turn([snapshot(500),snapshot(499)], entry)
        self.assertNotIn("security_required", entry)
        self.assertEqual(entry["due"], 1502)

    async def test_receipt_keeps_shorter_deadline(self):
        entry = {}
        prompt = dict(snapshot(ok=1), step="Xác minh / Popup", popup={"securityRequired":True})
        await self.turn([snapshot(),snapshot(240,ok=1),prompt,prompt], entry)
        self.assertNotIn("security_required", entry)
        self.assertEqual(entry["due"], 1242)
        self.assertEqual(entry["outcome"], "Popup sau xác nhận")
