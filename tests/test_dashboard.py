"""Telegram transport is always mocked. Never use a real chat for these tests."""
import asyncio
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import Mock, patch

import main


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, TG_BOT_TOKEN=" fake ", TG_CHAT_ID=" 17 ", SERVICE_NAME="demo")
        env.start()
        self.addCleanup(env.stop)
        network = patch("urllib.request.urlopen", side_effect=AssertionError("unexpected request"))
        self.net = network.start()
        self.addCleanup(network.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.jobs = [{"key": "site/views", "service": "views"}]
        self.data = {"site/views": {"due": 0, "ok": 3}}
        rate = patch.multiple(main, _tg_blocked_until=0, _tg_next_write=0, _tg_wait_file=None)
        rate.start()
        self.addCleanup(rate.stop)
        main._tg_restore(self.folder)

    def board(self):
        return main.TelegramDashboard(self.folder, ["site"], self.jobs, self.data)

    async def test_missing_settings_cannot_spin(self):
        for key in ("TG_CHAT_ID", "TG_BOT_TOKEN"):
            for empty in ("", "   "):
                with self.subTest(key=key, value=empty), patch.dict(os.environ, {key: empty}), \
                        patch.object(main, "log") as log:
                    self.assertFalse(main.telegram_enabled())
                    self.assertNotIn("fake", str(log.call_args))
                    board = self.board()
                    board.ping()
                    await board.push()
                    self.assertFalse(board.wake.is_set())
                    await asyncio.wait_for(board.loop(), 1)
        self.net.assert_not_called()

    async def test_stable_content_and_heartbeat(self):
        board = self.board()
        self.assertEqual(board.chat_id, "17")
        now = Mock(monotonic=Mock(return_value=1000), time=Mock(return_value=5000))
        with patch.object(main, "time", now), patch.object(main, "_tg_call_sync",
                return_value=("ok", {"result":{"message_id":42}})) as api:
            await board.push()
            self.assertEqual(api.call_args.args[0], "sendMessage")
            self.assertTrue(api.call_args.args[1]["disable_notification"])
            now.monotonic.return_value += 60
            await board.push()
            self.assertEqual(api.call_count, 1)
            now.monotonic.return_value += main.TG_HEARTBEAT
            await board.push()
            self.assertEqual(api.call_count, 2)
            self.assertEqual(api.call_args.args[0], "editMessageText")
            self.data["site/views"]["ok"] = 4
            await board.push()
            self.assertIn("Tổng OK: 4", api.call_args.args[1]["text"])

    async def test_restore_and_recreate_deleted_message(self):
        with patch.object(main, "_tg_call_sync", side_effect=[
            ("ok", {"result":{"message_id":7}}), ("unchanged", None), ("missing", None),
            ("ok", {"result":{"message_id":8}})]) as api:
            await self.board().push()
            board = self.board()
            self.assertEqual(board.msg_id, 7)
            await board.push()
            board.start_job("site/views", self.data["site/views"])
            self.assertTrue(await board.push())
            self.assertIsNone(board.msg_id)
            await board.push()
            self.assertEqual(self.board().msg_id, 8)
            self.assertEqual([c.args[0] for c in api.call_args_list],
                             ["sendMessage","editMessageText","editMessageText","sendMessage"])
            with patch.dict(os.environ, TG_CHAT_ID="18"):
                self.assertIsNone(self.board().msg_id)

    async def test_stop_while_sending(self):
        board = self.board()
        entered, release = threading.Event(), threading.Event()
        calls = []
        def api(method, payload):
            calls.append((method,payload))
            if method == "sendMessage":
                entered.set()
                release.wait(3)
            return "ok", {"result":{"message_id":15}}
        with patch.object(main, "_tg_call_sync", side_effect=api):
            task = asyncio.create_task(board.loop())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stop = asyncio.create_task(board.shutdown(task))
                await asyncio.sleep(0)
                release.set()
                await asyncio.wait_for(stop, 3)
            finally:
                release.set()
                if not task.done():
                    await board.shutdown(task)
            self.assertEqual([call[0] for call in calls], ["sendMessage", "editMessageText"])
            self.assertIn("Đã dừng", calls[1][1]["text"])
            self.assertEqual(self.board().msg_id, 15)

    async def test_failed_save_and_stopped_missing_message(self):
        board = self.board()
        with patch.object(main, "save", side_effect=OSError("private")), patch.object(main, "log") as log, \
                patch.object(main, "_tg_call_sync", side_effect=[
                    ("ok", {"result":{"message_id":99}}), ("missing",None)]) as api:
            await board.push()
            self.assertIn("Không lưu được ID", str(log.call_args))
            self.assertNotIn("private", str(log.call_args))
            await board.push(stopped=True)
            self.assertEqual(api.call_count, 2)
            self.assertEqual(api.call_args.args[0], "editMessageText")

    @patch.object(main, "time")
    def test_telegram_errors_and_rate_limit(self, clock):
        clock.monotonic.side_effect = [100, 115, 130, 130, 131]
        clock.time.return_value = 1700000000
        def error(code, message, retry=10):
            body = json.dumps({"description":message,"parameters":{"retry_after":retry}}).encode()
            return urllib.error.HTTPError("https://localhost", code, "", {}, io.BytesIO(body))
        for msg, result in [("message is not modified","unchanged"),("message to edit not found","missing")]:
            self.net.side_effect = error(400,msg)
            self.assertEqual(main._tg_call_sync("editMessageText",{})[0],result)
        self.net.side_effect = error(429,"retry")
        self.assertEqual(main._tg_call_sync("editMessageText",{})[0],"retry")
        self.assertEqual(main._tg_call_sync("editMessageText",{})[0],"skip")
        self.assertEqual(self.net.call_count, 3)

    def test_failed_offline_command_never_sends(self):
        with patch.dict(os.environ, AUTOTIK_SITE="invalid.local"), \
                patch.object(sys, "argv", ["main.py", "--test"]), self.assertRaises(SystemExit) as err:
            runpy.run_path(str(main.ROOT / "main.py"), run_name="__main__")
        self.assertEqual(err.exception.code, 1)
        self.net.assert_not_called()

    async def test_stop_file_closes_one_dashboard_without_opening_browser(self):
        cfg = main.load_config()
        data = {j["key"]: dict(paused=True, due=0, target=j["target"]) for j in main.jobs(cfg)}
        main.save(self.folder / "status.json", data)
        events = []
        def record(method, payload):
            events.append((method, payload["text"]))
            if method == "sendMessage":
                (self.folder / "STOP").touch()
            return "ok", {"result": {"message_id": 9}}
        with patch.object(main, "_tg_call_sync", side_effect=record), patch.object(main, "launch") as launch:
            await asyncio.wait_for(main.run(None, cfg, self.folder), timeout=6)
        launch.assert_not_called()
        self.assertEqual([method for method, _ in events], ["sendMessage", "editMessageText"])
        self.assertIn("Đã dừng", events[-1][1])
        self.assertFalse((self.folder / "STOP").exists())
