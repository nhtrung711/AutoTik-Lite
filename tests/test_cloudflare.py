"""All pages, including cross-origin widgets, are local Playwright fixtures."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import main
import monitoring
from test_runner import snapshot


WIDGET = "https://challenges.cloudflare.com/test-widget"
FRAME = f'<iframe src="{WIDGET}" width="310" height="65"></iframe>'


class Browser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(main.load_config(), username="test.711", sites=list(main.SITES),
                        video="https://www.tiktok.com/@test.711/video/1234567890123456789")
        pw = await main.async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.ctx = await main.launch(pw, self.cfg, Path(tmp.name), test=True)
        self.addAsyncCleanup(self.ctx.close)
        self.jobs = main.jobs(self.cfg)

        async def widget(route):
            await route.fulfill(content_type="text/html", body="<body>Verifying...</body>")
        await self.ctx.route(WIDGET, widget)

    async def fixture(self, job, extra=""):
        page = await self.ctx.new_page()
        await page.goto(job["url"])
        await page.clock.install()
        placeholder = "username" if job["service"] == "follow" else "TikTok video URL"
        await page.set_content(f"""
            <form onsubmit="event.preventDefault(); window.count++">
                <input placeholder="{placeholder}" value="{job['target']}">
                <button>Search</button>
            </form><section>{extra}</section><script>window.count=0</script>""")
        await main.read(page, job)
        await page.wait_for_function("window.__autotikLiteRead !== undefined")
        return page

    async def test_six_jobs_wait_then_resume_and_wait_again(self):
        self.assertEqual(len(self.jobs), 6)
        for job in self.jobs:
            with self.subTest(job=job["key"]):
                page = await self.fixture(job, FRAME)
                try:
                    await page.clock.run_for(3000)
                    status = await main.read(page, job)
                    self.assertEqual(status["cloudflare"], "waiting", status)
                    self.assertEqual(await page.evaluate("count"), 0)
                    frame = page.frame(url=WIDGET)
                    await frame.set_content("<body>Success!</body>")
                    await main.read(page, job)
                    await page.wait_for_function("window.count === 1", timeout=4000)
                    # Second challenge after submission must suspend the 45s search timeout.
                    await frame.set_content("<body>Verifying...</body>")
                    await main.read(page, job)
                    await page.clock.run_for(54000)
                    status = await main.read(page, job)
                    self.assertEqual(status["cloudflare"], "waiting")
                    self.assertEqual((status["errors"],status["reloads"]), (0,0))
                    await frame.set_content("<body>Success!</body>")
                    await main.read(page, job)
                    await page.clock.run_for(1800)
                    status = await main.read(page, job)
                    self.assertEqual(status["errors"], 0)
                    self.assertFalse(status["cloudflare"])
                    self.assertEqual(await page.evaluate("count"), 1)
                finally:
                    await page.close()

    async def test_manual_checkbox_untouched_and_transient_detach(self):
        job = self.jobs[0]
        page = await self.fixture(job, FRAME)
        frame = page.frame(url=WIDGET)
        await frame.set_content('<body><input type="checkbox"> Verify you are human</body>')
        await page.clock.run_for(1600)
        status = await main.read(page, job)
        self.assertEqual(status["cloudflare"], "manual", status)
        self.assertFalse(await frame.get_by_role("checkbox").is_checked())
        await page.locator("iframe").evaluate("el => el.remove()")
        await main.read(page, job)
        await page.clock.run_for(750)
        self.assertEqual(await page.evaluate("count"), 0)
        await page.locator("section").evaluate("(el, html) => el.innerHTML=html", FRAME)
        await page.clock.run_for(3000)
        self.assertEqual(await page.evaluate("count"), 0)
        await page.evaluate("document.body.innerHTML='<main>Your next free turn in 11:00</main>'")
        await main.read(page, job)
        await page.clock.run_for(2000)
        await main.read(page, job)
        await page.clock.run_for(2000)
        status = await main.read(page, job)
        self.assertEqual(status["seconds"], 660, status)
        self.assertEqual(status["ok"], 0)

    async def test_cloudflare_text_and_unrelated_embed(self):
        job = self.jobs[0]
        page = await self.fixture(job, '<main>Cloudflare · Verifying...</main><iframe></iframe>')
        await page.clock.run_for(3000)
        self.assertEqual((await main.read(page, job))["cloudflare"], "waiting")
        self.assertEqual(await page.evaluate("count"), 0)
        await page.locator("main").evaluate("(el) => el.textContent='Cloudflare · Verify you are human'")
        self.assertEqual((await main.read(page, job))["cloudflare"], "manual")
        await page.locator("main").evaluate("(el) => el.remove()")
        await page.clock.run_for(4500)
        self.assertEqual(await page.evaluate("count"), 1)

    async def test_multiple_widgets_require_all_success(self):
        page = await self.fixture(self.jobs[0], FRAME + FRAME)
        frames = [f for f in page.frames if f.url == WIDGET]
        self.assertEqual(len(frames), 2)
        await frames[0].set_content("<body>Success!</body>")
        self.assertEqual(await main.cloudflare_state(page), "waiting")
        await frames[1].set_content("<body>Verify you are human</body>")
        self.assertEqual(await main.cloudflare_state(page), "manual")
        await frames[1].set_content("<body>Success!</body>")
        self.assertEqual(await main.cloudflare_state(page), "success")

    async def test_hidden_widget_does_not_hold_form(self):
        job = self.jobs[1]
        page = await self.fixture(job, "<div hidden>" + FRAME + "</div>")
        await page.wait_for_function("window.count === 1", timeout=5000)
        self.assertFalse((await main.read(page, job))["cloudflare"])

    async def test_unknown_widget_status_is_not_success(self):
        page = await self.fixture(self.jobs[0], FRAME)
        frame = page.frame(url=WIDGET)
        for msg, expected in [("Please wait", "waiting"), ("Đang xác minh...", "waiting"),
                              ("Xác minh bạn là con người", "manual"),
                              ("Thành công!", "success"), ("Verification failed", "waiting")]:
            await frame.set_content(f"<body>{msg}</body>")
            self.assertEqual(await main.cloudflare_state(page), expected, msg)


class Scheduler(unittest.IsolatedAsyncioTestCase):
    async def turn(self, states, show=False):
        job = main.jobs(main.load_config())[0]
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock())
        entry = {}
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "log"), \
                patch.object(main, "read", AsyncMock(side_effect=states)), \
                patch.object(main.asyncio, "sleep", AsyncMock()), patch.object(main, "PAUSE", 0):
            monitor = monitoring.Monitor(Path(folder), {job["key"]:entry}, [job], Mock())
            await main.run_job(job, page, entry, Path(folder), Mock(), show, False, monitor=monitor)
        return entry

    async def test_manual_yields_and_rechecks(self):
        prompt = dict(snapshot(), step="Cloudflare cần xác minh", cloudflare="manual")
        start = main.time.time()
        entry = await self.turn([prompt, prompt])
        self.assertEqual(entry["cf_notice"], "manual")
        self.assertGreaterEqual(entry["due"], start+900)
        self.assertEqual(entry["outcome"], "Popup chặn lượt")
        self.assertEqual(entry["errors"], 0)

    async def test_timeout_does_not_claim_manual(self):
        wait = dict(snapshot(), step="Chờ Cloudflare", cloudflare="waiting")
        with patch.object(main, "CLOUDFLARE_WAIT", 0):
            entry = await self.turn([wait, wait])
        self.assertEqual(entry["cf_notice"], "timeout")
        self.assertEqual(entry["errors"], 0)

    async def test_manual_mode_continues_after_verification(self):
        manual = dict(snapshot(), step="Cloudflare cần xác minh", cloudflare="manual")
        entry = await self.turn([manual, snapshot(400), snapshot(399)], show=True)
        self.assertNotIn("cf_notice", entry)
        self.assertEqual(entry["step"], "Chờ lượt tiếp theo")

    async def test_keep_original_web_deadline(self):
        prompt = dict(snapshot(250), cloudflare="manual", step="Cloudflare cần xác minh")
        start = main.time.time()
        entry = await self.turn([prompt, snapshot(249)])
        self.assertNotIn("cf_notice", entry)
        self.assertAlmostEqual(entry["due"]-start, 252, delta=2)
