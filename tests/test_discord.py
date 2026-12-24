"""Bot API and webhook transport are both mocked, including recovery."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

import discord_notify as dc
import main

URL = "https://discord.com/api/webhooks/123/test-only"


def reply(mid="42"):
    return io.BytesIO(json.dumps({"id": mid}).encode())


def error(status, **data):
    return urllib.error.HTTPError(URL, status, "", {}, io.BytesIO(json.dumps(data).encode()))


class DiscordTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1000
        self.clock = Mock(monotonic=lambda: self.now, time=lambda: self.now+1800000000)
        self.log = Mock()
        self.open = Mock(side_effect=AssertionError("unexpected webhook"))
        self.tg = Mock(return_value=("ok", {"result": {"message_id": 18}}))
        for p in (patch.dict(os.environ, DISCORD_WEBHOOK_URL=URL, DISCORD_ENABLED="1",
                             TG_ENABLED="1", TG_BOT_TOKEN="demo", TG_CHAT_ID="1"),
                  patch.multiple(main, time=self.clock, _tg_blocked_until=0, _tg_next_write=0,
                                 _tg_call_sync=self.tg, log=self.log),
                  patch.object(dc, "time", self.clock),
                  patch("urllib.request.build_opener", return_value=Mock(open=self.open))):
            p.start()
            self.addCleanup(p.stop)
        self.hook = dc.configured(self.folder, self.log, main.save)
        self.board = self.make()

    def make(self):
        return main.TelegramDashboard(self.folder, ["site"], [{"key":"site/views","service":"views"}],
                                      {"site/views":{"ok":1}}, discord=self.hook)

    async def test_discord_only_during_telegram_wait_and_restart(self):
        main._tg_blocked_until = self.now + 36000
        self.open.side_effect = [reply(), reply()]
        self.assertEqual(self.board.delay(self.now), 0)
        await self.board.push()
        req = self.open.call_args.args[0]
        self.assertEqual((req.method, req.full_url), ("POST", URL+"?wait=true"))
        data = json.loads(req.data)
        self.assertEqual(data["allowed_mentions"]["parse"], [])
        self.assertEqual(data["flags"], 4096)
        self.assertIn("Tổng OK: 1", data["embeds"][0]["description"])
        self.assertNotIn("test-only", self.hook.path.read_text())
        self.hook = dc.configured(self.folder, self.log, main.save)
        self.now += 30
        await self.make().push()
        req = self.open.call_args.args[0]
        self.assertEqual((req.method, req.full_url), ("PATCH", URL+"/messages/42"))
        self.tg.assert_not_called()

    async def test_rate_limit_fallback_persist_and_return(self):
        self.open.side_effect = [error(429, retry_after=60.3), reply()]
        await self.board.push()
        self.assertEqual(self.board.msg_id, 18)
        self.assertEqual(self.board.last_channel, "telegram")
        self.assertEqual(dc.configured(self.folder, self.log, main.save).retry_at, self.now+62)
        self.now += 30
        await self.board.push()
        self.assertEqual(self.open.call_count, 1)
        self.now += 32
        await self.board.push()
        self.assertEqual(self.board.last_channel, "discord")
        self.assertEqual(self.hook.mid, "42")
        self.assertEqual(self.tg.call_count, 1)
        self.assertEqual(self.hook.retry_at, 0)

    async def test_both_blocked_retry_earlier_channel(self):
        self.open.side_effect = [error(429, retry_after=91), reply()]
        main._tg_blocked_until = self.now + 36490
        await self.board.push()
        self.assertEqual(self.board.delay(self.now), 92)
        self.now += 92
        await self.board.push()
        self.assertEqual(self.hook.mid,"42")
        self.tg.assert_not_called()

    async def test_discord_disabled_keeps_telegram(self):
        os.environ["DISCORD_ENABLED"] = "false"
        self.hook = dc.configured(self.folder, self.log, main.save)
        self.assertIsNone(self.hook)
        await self.make().push()
        self.tg.assert_called_once()
        self.open.assert_not_called()

    async def test_telegram_disabled_during_error(self):
        os.environ["TG_ENABLED"] = "0"
        self.open.side_effect = [urllib.error.URLError(URL)]
        board = self.make()
        await board.push()
        self.assertEqual(board.delay(self.now),60)
        self.assertNotIn("test-only", str(self.log.call_args_list))
        self.tg.assert_not_called()

    async def test_all_off(self):
        os.environ.update(TG_ENABLED="0", DISCORD_ENABLED="0")
        self.hook = dc.configured(self.folder, self.log, main.save)
        await self.make().loop()
        self.tg.assert_not_called()
        self.open.assert_not_called()

    def test_invalid_urls_and_changed_hook(self):
        self.open.side_effect = [reply()]
        self.hook.send("ok", 123)
        for url in ("", URL.replace("https:", "http:"), URL+"?foo", URL.replace(".com", ".com.example")):
            os.environ["DISCORD_WEBHOOK_URL"] = url
            self.assertIsNone(dc.configured(self.folder, self.log, main.save))
        os.environ["DISCORD_WEBHOOK_URL"] = URL+"-new"
        self.assertIsNone(dc.configured(self.folder, self.log, main.save).mid)

    async def test_deleted_message_recreated(self):
        self.open.side_effect = [reply(), error(404, code=10008), reply("77")]
        await self.board.push()
        self.now += 30
        self.board.data["site/views"]["ok"] = 2
        await self.board.push()
        self.assertIsNone(self.hook.mid)
        self.now += 15
        await self.board.push()
        self.assertEqual(self.hook.mid, "77")
        self.assertEqual(self.open.call_args.args[0].method, "POST")

    async def test_alert_is_separate_and_not_silent(self):
        self.open.side_effect = [reply(), reply("99")]
        await self.board.push()
        self.now += 30
        self.board.monitor = Mock(retry_at=0, threshold=1800, notified=set(), since={"a":1})
        self.board.monitor.stalled.return_value = ["a"]
        await self.board.push()
        request = self.open.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertNotIn("flags", json.loads(request.data))
        self.assertEqual(self.hook.mid, "42")
        self.assertEqual(self.board.monitor.notified, {"a"})
        self.tg.assert_not_called()

    async def test_alert_fallback_and_no_secret_in_log(self):
        self.open.side_effect = [error(403)]
        self.board.monitor = Mock(retry_at=0, threshold=1800, notified=set(), since={"a":1})
        self.board.monitor.stalled.return_value = ["a"]
        await self.board.push()
        self.tg.assert_called_once()
        self.assertEqual(self.board.monitor.notified, {"a"})
        self.assertNotIn("test-only", str(self.log.call_args_list))

    async def test_stop_edits_existing_only(self):
        self.open.side_effect = [reply(), reply()]
        await self.board.push(stopped=True)
        self.open.assert_not_called()
        self.now += 30
        await self.board.push()
        self.now += 30
        await self.board.push(stopped=True)
        self.assertIn("Đã dừng", json.loads(self.open.call_args.args[0].data)["embeds"][0]["description"])
