"""Offline parity tests for the PC notification and countdown behavior."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import main


class ModeTests(unittest.TestCase):
    def test_modes(self):
        with patch.dict(os.environ, AUTOTIK_WEB_MODE=""):
            self.assertEqual(main.web_mode(), "ultra")
            self.assertEqual(main.web_mode(True), "normal")
        with patch.dict(os.environ, AUTOTIK_WEB_MODE="other"):
            with self.assertRaises(ValueError):
                main.web_mode()


class DesktopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pw = await main.async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.cfg = dict(main.load_config(), services=list(main.PATHS), sites=list(main.SITES))
        self.ctx = await main.launch(pw, self.cfg, Path(tmp.name), test=True)
        self.addAsyncCleanup(self.ctx.close)

    async def fixture(self, job, html):
        page = await self.ctx.new_page()
        await page.goto(job["url"])
        await page.clock.install()
        await page.set_content(html)
        await main.read(page, job)
        # Web Locks run asynchronously, outside the simulated page clock.
        # Wait for the app to observe the disabled button before advancing time.
        if "data-notify-ask" in html:
            await page.wait_for_function(
                "() => window.__autotikLiteRead(false, '').step === 'Chờ popup'",
                timeout=5000,
            )
        await page.clock.run_for(1200)
        return page

    async def test_notification_and_clock(self):
        with patch.dict(os.environ, AUTOTIK_WEB_MODE="ultra"):
            jobs = main.jobs(dict(self.cfg, services=["follow", "likes"]))
        self.assertEqual(len(jobs), 4)
        for job in jobs:
            with self.subTest(job=job["key"]):
                page = await self.fixture(job, """
                    <main>Send again in <b data-countdown>12:59</b></main>
                    <dialog open data-notify-ask><h2>Want a heads-up?</h2>
                    <button data-ask-go>Allow</button>
                    <button disabled data-ask-no data-ask-for="ready">Not now</button></dialog>
                    <script>window.clicked=[];document.onclick=e=>{
                      clicked.push(e.target.textContent);e.target.closest('dialog').close()
                    }</script>""")
                self.assertEqual(await page.evaluate("clicked"), [])
                await page.evaluate("document.querySelector('[data-ask-no]').disabled=false")
                await page.clock.run_for(1900)
                self.assertEqual(await page.evaluate("clicked"), ["Not now"])
                self.assertEqual((await main.read(page, job))["seconds"], 779)
                await page.evaluate("document.querySelector('b').textContent='12:58'")
                await page.clock.run_for(1000)
                self.assertEqual((await main.read(page, job))["seconds"], 778)
                await page.evaluate("document.querySelector('b').outerHTML='<b data-countdown>00:04</b>'")
                await page.clock.run_for(1100)
                self.assertEqual((await main.read(page, job))["seconds"], 4)
                await page.evaluate("""() => {
                    const dialog=document.querySelector('dialog');
                    dialog.removeAttribute('data-notify-ask'); dialog.showModal()
                }""")
                await page.clock.run_for(1300)
                self.assertEqual((await main.read(page, job))["step"], "Xác minh / Popup")
                self.assertEqual(await page.evaluate("clicked"), ["Not now"])
                await page.close()

    async def test_effects_and_views(self):
        for mode in ("normal", "light", "ultra"):
            with patch.dict(os.environ, AUTOTIK_WEB_MODE=mode):
                jobs = main.jobs(dict(self.cfg, services=list(main.PATHS)))
            for job in jobs[::2]:
                with self.subTest(mode=mode, job=job["key"]):
                    page = await self.fixture(job, """<main>Send again in 12:59</main>
                        <canvas aria-hidden="true" style="transition: opacity 5s"></canvas>""")
                    style = await page.evaluate("""() => {
                        const s=getComputedStyle(document.querySelector('canvas'));
                        return [s.visibility,s.transitionDuration]
                    }""")
                    expected = "normal" if job["service"] == "views" else mode
                    self.assertEqual(style, ["hidden" if expected == "ultra" else "visible",
                                             "5s" if expected == "normal" else "0.001s"])
                    await page.close()
