"""No production pages or credentials. Redis integration uses an isolated test DB."""
import asyncio
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import main
import coordinator
from test_runner import snapshot


class Scheduling(unittest.IsolatedAsyncioTestCase):
    def test_diagnostic_failure_does_not_block_runner(self):
        job = main.jobs(main.load_config())[0]
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "log") as log:
            (Path(tmp) / "popups").touch()
            main.report_popup(Path(tmp), job, dict(dialog=True, phrase="private", excerpt="secret"))
            self.assertIn("Không lưu được", str(log.call_args_list))
            self.assertNotIn("secret", str(log.call_args_list))
            self.assertNotIn("private", str(log.call_args_list))

    def test_timer_limits_and_persistence(self):
        for seconds in (1, 899, 900, 901, 1200, 3600, 86400):
            with self.subTest(seconds=seconds):
                item, entry = {}, {}
                main.observe(item, entry, snapshot(seconds), 0, 1000)
                main.observe(item, entry, snapshot(), 2, 1002)
                self.assertEqual(entry["due"], 1002 + seconds)
                self.assertEqual(item["wait"], 0)
        for invalid in (0, -1, True, "900", 86401):
            entry = {}
            main.observe({}, entry, snapshot(invalid), 0, 1000)
            self.assertEqual(entry["due"], 0)

    async def test_choose_yields_after_repeated_reloads(self):
        jobs = main.jobs(main.load_config())
        data = {job["key"]: {"due": 0} for job in jobs}
        first = jobs[0]
        entry = data[first["key"]]
        clock = [0]
        def status(*args, **kwargs):
            t = int(clock[0])
            return dict(snapshot(errors=t), reloads=t // 50,
                        step="Tải lại trang" if t % 50 < 4 else "Chọn tài khoản")
        async def sleep(seconds):
            clock[0] += seconds
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock())
        fake = Mock(monotonic=lambda: clock[0], time=lambda: 10000 + clock[0])
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "log"), \
                patch.object(main, "read", AsyncMock(side_effect=status)), \
                patch.object(main, "time", fake), patch.object(main, "asyncio", Mock(sleep=sleep)):
            await main.run_job(first, page, entry, Path(folder), Mock(), False, False)
        self.assertIn("nhường lượt", entry["step"])
        self.assertTrue(120 <= clock[0] < 150)
        self.assertEqual(entry["due"], 10120 + clock[0])
        self.assertEqual(main.eligible(jobs, data, {}, 1, 10000 + clock[0]), jobs[1:2])

    async def test_popup_releases_slot_without_sleep(self):
        jobs = main.jobs(main.load_config())
        popup = dict(snapshot(), step="Xác minh / Popup")
        for job in jobs:
            with self.subTest(key=job["key"]), tempfile.TemporaryDirectory() as folder:
                data = {j["key"]: {"due": 0} for j in jobs}
                entry = data[job["key"]]
                page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock())
                with patch.object(main, "read", AsyncMock(return_value=popup)), \
                        patch.object(main, "asyncio", Mock(sleep=AsyncMock(side_effect=AssertionError))), \
                        patch.object(main, "log"):
                    start = main.time.time()
                    await main.run_job(job, page, entry, Path(folder), Mock(), False, False)
                self.assertIn("nhường lượt", entry["step"])
                self.assertGreaterEqual(entry["due"], start + 120)
                self.assertEqual(entry["ok"], 0)
                next_job, = main.eligible(jobs, data, {}, 1, start)
                self.assertNotEqual(next_job["key"], job["key"])

    async def test_popup_preserves_deadline_and_manual_mode(self):
        job = main.jobs(main.load_config())[0]
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock())
        popup = dict(snapshot(), step="Xác minh / Popup")
        for show in (False, True):
            with self.subTest(show=show), tempfile.TemporaryDirectory() as folder:
                reads = [popup, snapshot(1200), snapshot(), snapshot()] if show else [snapshot(1200), popup, snapshot()]
                entry = {}
                sleep = AsyncMock()
                with patch.object(main, "read", AsyncMock(side_effect=reads)), \
                        patch.object(main, "asyncio", Mock(sleep=sleep)), patch.object(main, "log"), \
                        patch.object(main, "time", Mock(time=lambda: 1000, monotonic=Mock(side_effect=[0, 1, 2, 8, 9]))):
                    await main.run_job(job, page, entry, Path(folder), Mock(), show, False)
                self.assertEqual(entry["due"], 2202)
                self.assertEqual(sleep.await_count, 2 if show else 1)

    async def test_pause_survives_restart(self):
        cfg = main.load_config()
        data = {j["key"]: dict(target=j["target"], paused=True, due=0) for j in main.jobs(cfg)}
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "launch", AsyncMock()) as launch:
            folder = Path(tmp)
            main.save(folder/"status.json", data)
            async def stop(_):
                (folder/"STOP").touch()
            with patch.object(main, "asyncio", Mock(sleep=stop, gather=asyncio.gather)):
                await main.run(None, cfg, folder)
            launch.assert_not_called()
            self.assertEqual(json.loads((folder/"status.json").read_text()), data)

    async def test_unreachable_schedule_does_not_start_browser(self):
        schedule = Mock(reserve=AsyncMock(side_effect=ConnectionError))
        with tempfile.TemporaryDirectory() as folder, patch.object(main, "launch", AsyncMock()) as launch:
            with self.assertRaisesRegex(RuntimeError, "lịch chung"):
                await main.run(None, main.load_config(), Path(folder), schedule=schedule)
            launch.assert_not_called()

    @unittest.skipUnless(os.getenv("TEST_REDIS_URL"), "requires disposable Redis")
    async def test_three_workers_one_owner(self):
        job = dict(key="test/" + uuid.uuid4().hex, target="example", service="follow")
        async with coordinator.connect(os.environ["TEST_REDIS_URL"]) as sched:
            results = await asyncio.gather(*(sched.reserve(job, 60) for _ in range(3)))
            leases = [lease for wait, lease in results if wait == 0]
            self.assertEqual(len(leases), 1)
            await sched.protect(leases[0], 1200)
            self.assertGreater(await sched.client.ttl(leases[0][0]), 1190)
            await sched.cooldown(leases[0], 1200)
            with self.assertRaises(RuntimeError):
                await sched.cooldown(leases[0], 10)
            wait, _ = await sched.reserve(job, 60)
            self.assertTrue(1198 <= wait <= 1200)


    async def test_shared_wait_skips_navigation(self):
        schedule = Mock(reserve=AsyncMock(return_value=(1200, None)))
        cfg = dict(main.load_config(), services=["follow"], sites=[main.SITES[0]])
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "launch", AsyncMock()) as launch:
            folder = Path(tmp)
            async def stop(_):
                (folder/"STOP").touch()
            with patch.object(main, "asyncio", Mock(sleep=stop, gather=asyncio.gather)):
                await main.run(None, cfg, folder, schedule=schedule)
            launch.assert_not_called()
            state = json.loads((folder/"status.json").read_text())
            self.assertGreater(next(iter(state.values()))["due"], main.time.time() + 1190)


class OfflineBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_first_unknown_timeout_reloads(self):
        cfg = dict(main.load_config(), sites=list(main.SITES), services=list(main.PATHS))
        with tempfile.TemporaryDirectory() as tmp:
            async with main.async_playwright() as pw:
                ctx = await main.launch(pw, cfg, Path(tmp), test=True)
                async def fixture(route):
                    if route.request.resource_type == "document":
                        await route.fulfill(content_type="text/html", body="<main>...</main>")
                    else:
                        await route.abort()
                await ctx.route("**/*", fixture)
                try:
                    for job in main.jobs(cfg):
                        with self.subTest(task=job["key"]):
                            page = await ctx.new_page()
                            try:
                                await page.goto(job["url"])
                                job["run"] = job["run"].replace("UNKNOWN_TIMEOUT_MS = 20_000", "UNKNOWN_TIMEOUT_MS = 100")
                                async with page.expect_navigation(timeout=9000):
                                    before = await main.read(page, job)
                                self.assertEqual(page.url, job["url"])
                                after = await main.read(page, job)
                                self.assertEqual(after["reloads"], before["reloads"] + 1)
                                self.assertEqual(after["errors"], before["errors"] + 1)
                                self.assertEqual(after["ok"], before["ok"])
                            finally:
                                await page.close()
                finally:
                    await ctx.close()

    async def test_account_and_timers(self):
        cfg = dict(main.load_config(), username="test.711")
        jobs = main.jobs(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            async with main.async_playwright() as pw:
                ctx = await main.launch(pw, cfg, Path(tmp), test=True)
                html = ""
                async def fixture(route):
                    if route.request.resource_type == "document" and route.request.url in {j["url"] for j in jobs}:
                        await route.fulfill(status=200, content_type="text/html", body=html)
                    else:
                        await route.abort()
                await ctx.route("**/*", fixture)
                try:
                    for j in jobs:
                        page = await ctx.new_page()
                        html = '<main>Your next free turn in 20:00</main>'
                        await page.goto(j["url"])
                        await main.read(page, j)
                        await page.wait_for_function("window.__autotikLiteRead?.(false)?.seconds === 1200", timeout=5000)
                        status = await main.read(page, j)
                        entry = {}
                        main.observe({}, entry, status, 0, 1000)
                        self.assertEqual(entry["due"], 2202)
                        await page.close()
                    html = "<main>Verify you are human</main>"
                    page = await asyncio.wait_for(ctx.new_page(), 10)
                    for j in jobs:
                        with self.subTest(prompt=j["key"]):
                            entry = {}
                            await asyncio.wait_for(main.run_job(
                                j, page, entry, Path(tmp), Mock(), False, True), 10)
                            self.assertIn("Xác minh / Popup, nhường lượt", entry["step"])
                            self.assertEqual(page.url, "about:blank")
                            path = Path(tmp) / "popups" / (j["key"].replace("/", "-") + ".json")
                            report = json.loads(path.read_text(encoding="utf8"))
                            self.assertIn("trên trang = verify you are human", report["reason"])
                            self.assertEqual(report["excerpt"], "")
                    self.assertEqual(len(list((Path(tmp)/"popups").glob("*.json"))), len(jobs))
                    for markup, expected, excerpt in [
                        ('<div role="dialog">Cookie consent user@example.org https://example.org/a 123</div>',
                         "cookie/đồng ý", "Cookie consent […] […] […]"),
                        ('<div role="alertdialog">Security check</div>',
                         "trong hộp thoại = security check", "Security check"),
                        ('<dialog open>Sign in<form><input value="private"></form></dialog>',
                         "Ẩn nội dung biểu mẫu", ""),
                        ('<div aria-modal="true">Verification code secret</div>',
                         "Có hộp thoại", ""),
                        ('<p>Checking your browser</p><div role="dialog">Hello</div>',
                         "trên trang = checking your browser", "Hello"),
                    ]:
                        html = markup
                        with self.subTest(dialog=markup), patch.object(main, "log") as log:
                            entry = {}
                            await asyncio.wait_for(main.run_job(
                                j, page, entry, Path(tmp), Mock(), False, True), 10)
                            self.assertIn("nhường lượt", entry["step"])
                            report = json.loads(path.read_text(encoding="utf8"))
                            self.assertIn(expected, report["reason"])
                            self.assertEqual(excerpt, report["excerpt"])
                            self.assertNotIn("example.org", str(log.call_args_list))
                            self.assertNotIn("private", str(log.call_args_list))
                            self.assertNotIn("secret", str(log.call_args_list))
                            self.assertNotIn("popup", json.loads((Path(tmp)/path.name).read_text(encoding="utf8")))
                    await asyncio.wait_for(page.close(), 10)
                    for j in [j for j in jobs if j["service"] == "follow"]:
                        page = await ctx.new_page()
                        # Exercise the actual userscript in an offline document.
                        cases = [
                            ('<button>@test.<span>711</span></button>', 1),
                            ('<div><span>@</span> <span>TEST.711</span><button>Select</button></div>', 1),
                            ('<button>test.711</button>', 1),
                            ('<button>@test.7112</button>', 0),
                            ('<button disabled>@test.711</button>', 0),
                            ('<button>@test.711 @other</button>', 0),
                            ('<button>@test.711</button><button>@test.711</button>', 0),
                            ('<button hidden>@test.711</button>', 0),
                        ]
                        for markup, expected in cases:
                            with self.subTest(job=j["key"], markup=markup):
                                html = '<h2>Choose your account</h2>' + markup
                                await page.goto(j["url"])
                                await page.evaluate("() => {window.clicks=0; document.onclick=()=>window.clicks++}")
                                await main.read(page, j)
                                await page.wait_for_function("window.__autotikLiteRead?.(false)?.step === 'Chọn tài khoản'", timeout=4000)
                                self.assertEqual(await page.evaluate("window.clicks"), expected)
                        await page.close()
                finally:
                    await ctx.close()
