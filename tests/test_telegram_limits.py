"""Simulate the Bot API, wall time, scheduler events and container restarts."""
import asyncio
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

import main


def limited(seconds):
    body = json.dumps({"parameters": {"retry_after": seconds}}).encode()
    return urllib.error.HTTPError("mock", 429, "", {}, io.BytesIO(body))


def accepted():
    return io.BytesIO(b'{"ok":true,"result":{"message_id":42}}')


class TelegramLimits(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "tg_cooldown.json"
        self.now = 1000
        self.wall = 1800000000
        self.clock = Mock(monotonic=lambda: self.now, time=lambda: self.wall)
        self.log = Mock()
        self.net = Mock(side_effect=AssertionError("offline only"))
        for p in (patch.dict(os.environ, TG_BOT_TOKEN="test-secret", TG_CHAT_ID="test-chat"),
                  patch.multiple(main, time=self.clock, log=self.log, _tg_blocked_until=0,
                                 _tg_next_write=0, _tg_wait_file=None),
                  patch("urllib.request.urlopen", self.net)):
            p.start()
            self.addCleanup(p.stop)
        main._tg_restore(self.root)
        self.data = {"site/views": {"step": "Chờ lượt tiếp theo", "due": self.wall + 900}}
        self.jobs = [{"key": "site/views", "service": "views"}]
        self.board = main.TelegramDashboard(self.root, ["site"], self.jobs, self.data)

    def advance(self, seconds):
        self.now += seconds
        self.wall += seconds

    async def test_10_hour_wait_restart_and_recovery(self):
        self.net.side_effect = [limited(36489), accepted(), accepted()]
        await self.board.push()
        self.assertEqual(self.board.delay(self.now), 36490)
        self.assertIn(main._tg_deadline(self.wall + 36490), str(self.log.call_args_list))
        self.assertFalse(self.board.state_path.exists())
        for secret in ("test-secret", "test-chat"):
            self.assertNotIn(secret, self.file.read_text() + str(self.log.call_args_list))
        self.wall += 7200
        self.now = 50  # A different monotonic clock after restart.
        main._tg_next_write = 0
        main._tg_restore(self.root)
        board = main.TelegramDashboard(self.root, ["site"], self.jobs, self.data)
        self.assertEqual(board.delay(self.now), 29290)
        self.advance(29289)
        await board.push()
        self.assertIsNone(main.send_telegram_sync("alert"))
        self.assertEqual(self.net.call_count, 1)
        self.advance(1)
        await board.push()
        self.assertEqual(board.msg_id, 42)
        self.assertTrue(board.state_path.exists())
        self.assertFalse(self.file.exists())
        self.advance(30)
        self.data["site/views"]["ok"] = 1
        await board.push()
        self.assertEqual(str(self.log.call_args_list).count("Đã phục hồi"), 1)
        self.assertTrue(self.net.call_args.args[0].full_url.endswith("/editMessageText"))

    async def test_repeated_429_and_network_failure_do_not_announce_success(self):
        self.net.side_effect = [limited(20), limited(300), urllib.error.URLError("offline"), accepted()]
        self.board.msg_id = 15
        self.board.last_check = self.now
        await self.board.push()
        self.assertEqual(self.board.delay(self.now), 21)
        self.advance(21)
        await self.board.push()
        self.assertEqual(json.loads(self.file.read_text())["until"], self.wall + 301)
        self.advance(301)
        await self.board.push()
        self.assertTrue(self.file.exists())
        self.assertNotIn("Đã phục hồi", str(self.log.call_args_list))
        self.advance(120)
        await self.board.push()
        self.assertFalse(self.file.exists())
        self.assertIn("Đã phục hồi", str(self.log.call_args_list))

    async def test_wake_storm_cannot_bypass_cadence(self):
        self.assertEqual(main.TG_MIN_GAP, 15)
        self.net.side_effect = [accepted(), accepted(), accepted()]
        board = self.board
        task = asyncio.create_task(board.loop())
        async def sent(n):
            for _ in range(200):
                if self.net.call_count == n and board.last_sent == self.now:
                    return
                await asyncio.sleep(.005)
            self.fail("dashboard did not update")
        try:
            await sent(1)
            self.assertEqual(board.delay(self.now), 120)
            board.start_job("site/views", self.data["site/views"])
            for i in range(1, 30):
                self.advance(1)
                board.ping()
                await asyncio.sleep(0)
                self.assertEqual(board.delay(self.now), 30 - i)
            self.assertEqual(self.net.call_count, 1)
            self.advance(1)
            board.ping()
            await sent(2)
            board.finish_job("site/views")
            self.assertEqual(board.delay(self.now), 30)
            self.advance(30)
            board.ping()
            await sent(3)
            self.assertEqual(board.delay(self.now), 120)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_countdown_and_resource_changes_only_refresh_on_heartbeat(self):
        monitor = Mock(retry_at=self.now + 600)
        monitor.stalled.return_value = []
        monitor.resources.sample.side_effect = ["CPU 1%", "CPU 9%", "CPU 0%"]
        monitor.daily.summary.return_value = "OK 1"
        self.board.monitor = monitor
        self.net.side_effect = [accepted(), accepted(), accepted()]
        await self.board.push()
        for seconds in (120, 120, 59):
            self.advance(seconds)
            await self.board.push()
        self.assertEqual(self.net.call_count, 1)
        self.advance(1)
        await self.board.push()
        payload = json.loads(self.net.call_args.args[0].data)
        self.assertIn("CPU 9%", payload["text"])
        self.assertIn("10p00s", payload["text"])
        self.advance(120)
        self.data["site/views"]["due"] += 50
        await self.board.push()
        self.assertEqual(self.net.call_count, 3)

    async def test_write_gap_for_alerts_edits_and_replacement(self):
        missing = urllib.error.HTTPError("mock", 400, "", {}, io.BytesIO(b"message to edit not found"))
        self.net.side_effect = [accepted(), missing, accepted()]
        self.assertEqual(main.send_telegram_sync("alert"), 42)
        self.board.msg_id = 3
        self.advance(14)
        await self.board.push()
        self.assertEqual(self.net.call_count, 1)
        self.advance(1)
        self.assertTrue(await self.board.push())
        self.assertEqual(self.board.delay(self.now), 15)
        self.assertIsNone(main.send_telegram_sync("error"))
        await self.board.push()
        self.assertEqual(self.net.call_count, 2)
        self.advance(15)
        await self.board.push()
        self.assertEqual(self.board.msg_id, 42)
        self.assertEqual(self.net.call_count, 3)

    async def test_shutdown_during_cooldown_never_waits_hours(self):
        self.board.msg_id = 41
        self.net.side_effect = [limited(36000)]
        await self.board.push()
        task = asyncio.create_task(self.board.loop())
        await asyncio.sleep(0)
        await asyncio.wait_for(self.board.shutdown(task), 1)
        self.assertEqual(self.net.call_count, 1)
        self.assertTrue(self.file.exists())

    async def test_failed_persistence_and_invalid_retry_after(self):
        self.net.side_effect = [limited("bad")]
        with patch.object(main, "save", side_effect=OSError("test-secret")):
            await self.board.push()
        self.assertEqual(self.board.delay(self.now), 61)
        self.assertIn("vẫn chờ trong RAM", str(self.log.call_args_list))
        self.assertNotIn("test-secret", str(self.log.call_args_list))

    def test_corrupt_state_and_different_config(self):
        for body in ("[]", "{", "{}", '{"until":NaN,"scope":"' + main._tg_scope() + '"}'):
            self.file.write_text(body)
            main._tg_restore(self.root)
            self.assertEqual(self.board.delay(self.now), 0)
        main._tg_defer("sendMessage", '{"parameters":{"retry_after":200}}')
        for key in ("TG_CHAT_ID", "TG_BOT_TOKEN"):
            with patch.dict(os.environ, {key: "different"}):
                main._tg_restore(self.root)
                self.assertEqual(self.board.delay(self.now), 0)
        main._tg_restore(self.root)
        self.assertEqual(self.board.delay(self.now), 201)

    async def test_expired_wait_restored_edit_existing_message(self):
        main._tg_defer("editMessageText", '{"parameters":{"retry_after":100}}')
        self.advance(200)
        main._tg_restore(self.root)
        self.board.msg_id = 77
        self.net.side_effect = [accepted()]
        await self.board.push()
        self.assertEqual(json.loads(self.net.call_args.args[0].data)["message_id"], 77)
        self.assertIn("Đã phục hồi", str(self.log.call_args_list))
        self.assertFalse(self.file.exists())
