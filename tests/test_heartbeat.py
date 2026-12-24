"""Offline checks for Northflank CMD liveness and scheduler integration."""
import asyncio
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import heartbeat
import main


class HeartbeatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "heartbeat"
        self.log = Mock()
        self.beat = heartbeat.Heartbeat(self.log, self.path)
        self.clock = Mock(monotonic=Mock(return_value=1000))
        clock_patch = patch.object(heartbeat, "time", self.clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def test_missing_corrupt_and_future(self):
        self.assertTrue(heartbeat.check(self.path))
        for value in (b"", b"broken", b"\xff", b"nan", b"inf", b"-1", b"1001"):
            with self.subTest(value=value):
                self.path.write_bytes(value)
                self.assertTrue(heartbeat.check(self.path))

    def test_deadline_and_recovery(self):
        self.beat.tick()
        self.clock.monotonic.return_value = 1090
        self.assertIsNone(heartbeat.check(self.path))
        self.clock.monotonic.return_value = 1090.1
        self.assertTrue(heartbeat.check(self.path))
        self.beat.tick()
        self.assertIsNone(heartbeat.check(self.path))
        self.beat.close()
        self.beat.close()
        self.assertTrue(heartbeat.check(self.path))

    def test_throttled_writes_and_logging(self):
        self.beat.tick()
        self.clock.monotonic.return_value = 1014
        self.beat.tick()
        self.assertEqual(float(self.path.read_text()), 1000)
        self.clock.monotonic.return_value = 1015
        self.beat.tick()
        self.assertEqual(float(self.path.read_text()), 1015)
        self.log.assert_called_once()

    def test_failed_replace_preserves_previous_stamp(self):
        self.beat.tick()
        self.log.reset_mock()
        with patch.object(heartbeat.os, "replace", side_effect=OSError):
            for now in (1015, 1030, 1100):
                self.clock.monotonic.return_value = now
                self.beat.tick()
        self.assertEqual(list(self.folder.iterdir()), [self.path])
        self.assertEqual(float(self.path.read_text()), 1000)
        self.assertTrue(heartbeat.check(self.path))
        self.log.assert_called_once()
        self.clock.monotonic.return_value = 1115
        self.beat.tick()
        self.assertIsNone(heartbeat.check(self.path))
        self.assertEqual(self.log.call_count, 2)

    async def test_long_wait_keeps_heartbeat_without_browser(self):
        cfg = main.load_config()
        data = {j["key"]: dict(target=j["target"], due=time.time()+3600)
                for j in main.jobs(cfg)}
        main.save(self.folder / "status.json", data)
        async def wait(_):
            self.assertIsNone(heartbeat.check(self.path))
            self.clock.monotonic.return_value += 5
            if self.clock.monotonic.return_value >= 1300:
                (self.folder / "STOP").touch()
        with patch.dict(os.environ, TG_BOT_TOKEN=""), patch.object(main, "launch") as launch, \
                patch.object(main, "asyncio", Mock(sleep=wait, gather=asyncio.gather)):
            await main.run(None, cfg, self.folder, heartbeat=self.beat)
        launch.assert_not_called()
        self.assertFalse(self.path.exists())

    async def test_cancel_removes_heartbeat(self):
        async def cancel(*args):
            self.assertIsNone(heartbeat.check(self.path))
            raise asyncio.CancelledError
        with patch.dict(os.environ, TG_BOT_TOKEN=""), patch.object(main, "launch", side_effect=cancel):
            with self.assertRaises(asyncio.CancelledError):
                await main.run(None, main.load_config(), self.folder, heartbeat=self.beat)
        self.assertFalse(self.path.exists())

    async def test_offline_mode_never_publishes(self):
        with patch.dict(os.environ, AUTOTIK_HEARTBEAT="1"), \
                patch.object(main, "async_playwright"), patch.object(main, "run", AsyncMock()) as run, \
                patch.object(main, "Heartbeat") as writer:
            await main.run_app(Mock(test=True, show=False), main.load_config())
        self.assertTrue(run.await_args.kwargs["test"])
        writer.assert_not_called()
