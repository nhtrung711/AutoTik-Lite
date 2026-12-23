"""Offline regression tests. Run with python -m unittest discover -s tests."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import main


def snapshot(seconds=None, ok=0, errors=0):
    return dict(step="Chờ lượt tiếp theo" if seconds else "Đang quét video",
                metric="15:00" if seconds else "29%", info="", paused=False,
                alert="", seconds=seconds, ok=ok, errors=errors, reloads=0, last=89)


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    def test_site_split(self):
        for host in main.SITES:
            with patch.dict(os.environ, AUTOTIK_SITE=host):
                queue = main.jobs(main.load_config())
                self.assertEqual({j["host"] for j in queue}, {host})
                self.assertEqual({j["service"] for j in queue}, set(main.PATHS))
        with patch.dict(os.environ, AUTOTIK_SITE="bad.invalid"):
            self.assertRaises(ValueError, main.load_config)

    def test_stalled_and_retrying(self):
        item = dict(start=0, changed=0)
        for n in range(11):
            main.observe(item, {}, snapshot(errors=n), n * 25, 1000 + n * 25)
            self.assertFalse(main.expired(item, n * 25, False))
        main.observe(item, {}, snapshot(errors=10), 370, 1370)
        self.assertTrue(main.expired(item, 370, False))
        self.assertTrue(main.expired(dict(start=0, changed=719), 720, False))

    def test_deadline_survives_missing_timer(self):
        item, entry = {}, {}
        main.observe(item, entry, snapshot(900), 238, 1238)
        self.assertEqual(entry["ok"], 0)
        self.assertEqual(entry["due"], 2140)
        self.assertTrue(main.observe(item, entry, snapshot(899, ok=1), 239, 1239))
        main.observe(item, entry, snapshot(ok=1), 242, 1242)
        self.assertEqual(entry["due"], 2140)
        self.assertEqual(entry["ok"], 1)

    async def test_final_receipt_and_restart(self):
        job = main.jobs(main.load_config())[0]
        page = Mock(url=job["url"], goto=AsyncMock(), is_closed=Mock(return_value=False))
        page.evaluate = AsyncMock(side_effect=[snapshot(900), snapshot(895, ok=1)])
        entry = {}
        with tempfile.TemporaryDirectory() as path, patch.object(main, "log") as log:
            folder = Path(path)
            def write():
                main.save(folder / "status.json", {job["key"]: entry})
            await main.run_job(job, page, entry, folder, write, False, True)
            restored = json.loads((folder / "status.json").read_text(encoding="utf8"))
            self.assertEqual(restored[job["key"]]["ok"], 1)
            self.assertIn(1, log.call_args.args)
            self.assertFalse(main.eligible([job], restored, {}, 1, main.time.time() + 240))

    async def test_unresponsive_renderer(self):
        job = main.jobs(main.load_config())[0]
        page = Mock(url=job["url"], goto=AsyncMock(), close=AsyncMock(),
                    is_closed=Mock(return_value=False))
        async def stuck(*args):
            await asyncio.sleep(60)
        page.evaluate = AsyncMock(side_effect=stuck)
        entry = {}
        with patch.object(main, "READ_LIMIT", .02), patch.object(main, "log"):
            await asyncio.wait_for(main.run_job(job, page, entry, None, Mock(), False, False), 2)
        page.close.assert_awaited_once()
        self.assertIn("không phản hồi", entry["step"])
        self.assertGreater(entry["due"], main.time.time() + 115)
