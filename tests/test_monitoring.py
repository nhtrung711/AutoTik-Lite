"""Telemetry tests use only temporary files, mock clocks and mocked Telegram."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import main
import monitoring as mon
from test_runner import snapshot


class WorkerMonitoring(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.log = Mock()
        self.now = 100
        for p in (patch.dict(os.environ, TG_CHAT_ID="1", TG_BOT_TOKEN="fake", TG_STALL_MINUTES="30"),
                  patch.object(mon, "monotonic", side_effect=lambda: self.now),
                  patch.object(mon, "time", side_effect=lambda: self.now + 10000),
                  patch("urllib.request.urlopen", side_effect=AssertionError("offline only"))):
            p.start()
            self.addCleanup(p.stop)
        self.job = main.jobs(main.load_config())[0]
        self.key = self.job["key"]
        self.entry = {"due": 0}
        self.data = {self.key: self.entry}
        self.monitor = mon.Monitor(self.folder, self.data, [self.job], self.log)
        self.board = main.TelegramDashboard(self.folder, [self.job["host"]], [self.job],
                                             self.data, self.monitor)

    def stats(self):
        return self.monitor.daily.current()["jobs"][self.key]

    def test_daily_rollover_restarts_and_retention(self):
        daily = self.monitor.daily
        self.assertEqual(daily.current()["restarts"], 0)
        daily.add(self.key, ok=1, errors=3)
        restored = mon.Daily(self.folder, self.log)
        self.assertEqual(restored.current()["restarts"], 1)
        self.assertEqual(restored.current()["jobs"][self.key]["ok"], 1)
        with patch.object(mon, "today", return_value="2099-01-01"):
            self.assertIn("OK 0", restored.summary())
            self.assertEqual(restored.current()["restarts"], 0)
            after_midnight = mon.Daily(self.folder, self.log)
            self.assertEqual(after_midnight.current()["restarts"], 1)
        for n in range(2, 20):
            with patch.object(mon, "today", return_value=f"2099-01-{n:02}"):
                after_midnight.add(self.key, ok=n)
        history = json.loads((self.folder/"daily.json").read_text())
        self.assertEqual(len(history), 14)
        self.assertNotIn("2099-01-05", history)
        self.assertEqual(history["2099-01-19"]["jobs"][self.key]["ok"], 19)

    def test_corrupt_or_read_only_statistics(self):
        path = self.folder/"daily.json"
        for raw in ("[", "null", '{"day":{"jobs":null}}', '{"day":{"jobs":{"key":1},"restarts":2}}'):
            path.write_text(raw)
            stats = mon.Daily(self.folder, self.log)
            self.assertIn("OK 0", stats.summary())
        with patch.object(Path, "replace", side_effect=OSError):
            stats.add(self.key, ok=1)
            self.assertTrue(stats.write_failed)
            self.assertIn("OK 1", stats.summary())
        stats.flush()
        self.assertFalse(stats.write_failed)

    def test_real_wait_and_paused_never_trigger(self):
        for step in mon.WAIT_STEPS:
            self.now = 100
            self.entry.update(step=step, due=20000, paused=False)
            check = mon.Monitor(self.folder, self.data, [self.job], self.log)
            self.now = 9500
            self.assertFalse(check.stalled())
            self.now = 11799
            self.assertFalse(check.stalled())
            self.now += 1
            self.assertEqual(check.stalled(), [self.key])
            self.entry["paused"] = True
            self.assertFalse(check.stalled())
            self.now += 5000
            self.assertFalse(check.stalled())

    def test_deadline_excludes_backoff_but_retries_do_not_erase_stalls(self):
        self.monitor.progress(self.key, "Đang quét video", 75)
        self.now += 1801
        self.monitor.progress(self.key, "Đang quét video", 5)
        self.monitor.progress(self.key, "Tải lại trang", 0)
        self.entry["due"] = self.now + 10010
        self.assertFalse(self.monitor.stalled())
        self.now += 10
        self.assertEqual(self.monitor.stalled(), [self.key])
        self.monitor.progress(self.key, "Đang quét video", 76)
        self.assertFalse(self.monitor.stalled())

    def test_threshold_config(self):
        for value, expected in (("",1800), ("-1",1800), ("0",0), ("60",3600), ("nan",1800)):
            with patch.dict(os.environ, TG_STALL_MINUTES=value):
                self.assertEqual(mon.alert_seconds(), expected)
        self.monitor.threshold = 0
        self.now += 9000
        self.assertFalse(self.monitor.stalled())

    async def test_group_alert_once_rearm_after_recovery(self):
        self.now += 1800
        with patch.object(main, "send_telegram_sync", return_value=14) as send:
            await self.board.notify_stalls(self.now)
            await self.board.notify_stalls(self.now+100)
            send.assert_called_once()
            self.assertIn(self.key, send.call_args.args[0])
            self.assertIn("Chậm tiến độ", self.board.render())
            self.monitor.reset(self.key)
            self.assertNotIn("Chậm tiến độ", self.board.render())
            self.now += 1801
            await self.board.notify_stalls(self.now)
            self.assertEqual(send.call_count, 2)

    async def test_failed_alert_backoff_and_shutdown(self):
        self.now += 1800
        with patch.object(main, "send_telegram_sync", side_effect=[None, 18]) as send:
            await self.board.notify_stalls(self.now)
            self.assertNotIn(self.key, self.monitor.notified)
            await self.board.notify_stalls(self.now + 59)
            self.assertEqual(send.call_count, 1)
            await self.board.notify_stalls(self.now + 60)
            self.assertIn(self.key, self.monitor.notified)
            self.monitor.notified.clear()
            await self.board.push(stopped=True)
            self.assertEqual(send.call_count, 2)

    async def test_no_duplicate_on_inflight_recovery(self):
        self.now += 1900
        def recover(_):
            self.monitor.reset(self.key)
            return 12
        with patch.object(main, "send_telegram_sync", side_effect=recover):
            await self.board.notify_stalls(self.now)
        self.assertNotIn(self.key, self.monitor.notified)

    async def run_turn(self, states):
        page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock())
        with patch.object(main, "read", AsyncMock(side_effect=states)), patch.object(main, "log"), \
                patch.object(main.asyncio, "sleep", AsyncMock()):
            await main.run_job(self.job, page, self.entry, self.folder, Mock(), False, False,
                               monitor=self.monitor)

    async def test_popup_after_receipt_keeps_schedule_and_counts_once(self):
        states = [snapshot(ok=12,errors=8), snapshot(ok=12,errors=10), snapshot(880,13,10)]
        popup = dict(snapshot(ok=13,errors=10), step="Xác minh / Popup", popup={"dialog":True})
        await self.run_turn(states+[popup,popup])
        self.assertEqual(self.stats(), dict(ok=1,errors=2,after_ok=1,popup=0,failed=0))
        self.assertIn("Popup sau xác nhận", self.entry["outcome"])
        self.assertGreater(self.entry["due"], main.time.time()+875)
        self.assertIn("Sau xác nhận", next((self.folder/"popups").glob("*.json")).read_text(encoding="utf8"))
        self.assertIn("Hôm nay · OK 1", self.board.render())

    async def test_old_total_is_not_a_receipt(self):
        popup = dict(snapshot(ok=13,errors=10), step="Xác minh / Popup")
        await self.run_turn([popup,popup])
        self.assertEqual(self.stats(), dict(ok=0,errors=0,after_ok=0,popup=1,failed=0))
        self.assertEqual(self.entry["outcome"], "Popup chặn lượt")

    async def test_timeout_and_late_receipt(self):
        await self.run_turn([asyncio.TimeoutError()])
        self.assertEqual(self.stats()["failed"], 1)
        self.assertEqual(self.entry["outcome"], "Lượt lỗi")
        with patch.object(main,"PAUSE",0):
            await self.run_turn([snapshot(900, ok=4), snapshot(898, ok=5)])
        self.assertEqual(self.entry["outcome"], "Đã xác nhận")
        self.assertEqual(self.stats()["failed"], 1)
        self.assertEqual(self.stats()["ok"], 1)

    def test_cgroup_v2_cpu_limit_memory_cache_and_uptime(self):
        sensor = mon.Resources(self.folder)
        for name, value in (("cpu.stat","usage_usec 100"),("cpu.max","20000 100000"),
                            ("memory.current","268435456"),("memory.max","536870912")):
            (self.folder/name).write_text(value)
        self.assertIn("RAM 256/512 MiB", sensor.sample())
        (self.folder/"cpu.stat").write_text("usage_usec 2000100")
        self.now += 1
        self.assertIn("CPU —", sensor.sample())
        self.now += 19
        self.assertIn("CPU 50%", sensor.sample())
        self.now += 3600
        self.assertIn("1h00m", sensor.sample())

    def test_cgroup_v1_and_missing_metrics(self):
        sensor = mon.Resources(self.folder)
        self.assertIn("RAM —", sensor.sample())
        for name, value in (("cpuacct/cpuacct.usage","0"),("cpu/cpu.cfs_quota_us","-1"),
                            ("cpu/cpu.cfs_period_us","100000"),("memory/memory.usage_in_bytes","1048576"),
                            ("memory/memory.limit_in_bytes",str(2**62))):
            (self.folder/name).parent.mkdir(exist_ok=True)
            (self.folder/name).write_text(value)
        self.now += 30
        self.assertIn("RAM 1 MiB", sensor.sample())
        (self.folder/"cpuacct/cpuacct.usage").write_text("1500000000")
        self.now += 15
        self.assertIn("0.10 vCPU", sensor.sample())

    def test_log_budget_and_utf8(self):
        budget = mon.LogBudget()
        self.assertLessEqual(len(budget.line("ầ"*1024).encode()), 1024)
        for _ in range(119):
            self.assertIsNotNone(budget.line("test"))
        self.assertIsNone(budget.line("hidden"))
        self.now += 60
        self.assertIn("gộp 1", budget.line("next"))

    def test_limits_keep_recent_valid_json(self):
        path = self.folder/"snapshot.json"
        data = {"ok": 4, "history":[[i, "ồ"*300] for i in range(200)]}
        mon.diagnostic(path,data,self.log)
        self.assertLessEqual(path.stat().st_size, mon.SNAPSHOT_BYTES)
        recent = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual(recent["history"][-1][0], 199)
        self.assertEqual(len(data["history"]), 200)
        with patch.object(Path,"replace",side_effect=PermissionError):
            mon.diagnostic(path,{"ok":5},self.log)
        self.assertEqual(json.loads(path.read_text(encoding="utf8")), recent)

    def test_prune_only_owned_diagnostics(self):
        name = "tikfames.com-follow"
        (self.folder/"popups").mkdir()
        old = self.folder / (name+".json")
        old.write_text("{}")
        os.utime(old, (1,1))
        huge = self.folder/"popups"/(name+".json")
        huge.write_bytes(b"x"*(mon.POPUP_BYTES+1))
        protected = ["status.json","other.json","tg_dashboard.json","popups/user.json","browser/data"]
        for fn in protected:
            (self.folder/fn).parent.mkdir(exist_ok=True)
            (self.folder/fn).write_text("keep")
            os.utime(self.folder/fn, (1,1))
        mon.prune(self.folder,[name],mon.POPUP_TTL+10,self.log)
        self.assertFalse(old.exists())
        self.assertFalse(huge.exists())
        self.assertTrue(all((self.folder/f).read_text()=="keep" for f in protected))

    async def test_grouped_notification_preserves_dashboard_id(self):
        other = "example.org/likes"
        self.data[other] = {"due":0}
        self.monitor.reset(other)
        self.board.msg_id = 42
        self.now += 1900
        with patch.object(main, "_tg_call_sync", side_effect=[
                ("ok", {"result":{"message_id":120}}), ("ok",None)]) as api:
            await self.board.push()
            self.assertTrue(self.board.wake.is_set())
            await self.board.push()
            self.assertEqual(self.board.msg_id, 42)
            self.assertEqual(api.call_count, 2)
            first, second = (call.args for call in api.call_args_list)
            self.assertEqual(first[0], "sendMessage")
            self.assertFalse(first[1]["disable_notification"])
            self.assertIn(other, first[1]["text"])
            self.assertIn(self.key, first[1]["text"])
            self.assertEqual(second[0], "editMessageText")
            self.assertEqual(second[1]["message_id"], 42)
            self.assertIn("CPU", second[1]["text"])
            self.assertIn("Uptime", second[1]["text"])

    async def test_six_jobs_render_below_telegram_limit(self):
        cfg = dict(main.load_config(), sites=list(main.SITES), services=list(main.PATHS))
        jobs = main.jobs(cfg)
        data = {j["key"]:dict(due=0,ok=123,errors=4,step="Đang quét video",metric="50%",alert="a"*500)
                for j in jobs}
        monitor = mon.Monitor(self.folder, data, jobs, self.log)
        board = main.TelegramDashboard(self.folder, cfg["sites"], jobs, data, monitor)
        board.active.update(data)
        self.now += 2000
        output = board.render()
        self.assertLess(len(output.encode("utf-16-le"))//2+50, 4096)
        self.assertIn("Tổng OK: 738", output)

    def test_counter_reset_midnight_does_not_recount_totals(self):
        item = dict(job=self.job)
        for count in (42,42,43,43):
            self.monitor.observe(item, {"ok":count}, "Chờ web xác nhận", 100)
        self.assertEqual(self.stats()["ok"], 1)
        with patch.object(mon,"today", return_value="2099-01-01"):
            for count in (43,0,0,1,1):
                self.monitor.observe(item, {"ok":count}, "Chờ web xác nhận", 100)
            self.assertEqual(self.stats()["ok"], 1)

    async def test_timer_alone_not_success_or_failure(self):
        with patch.object(main,"PAUSE",0):
            await self.run_turn([snapshot(3600, ok=13), snapshot(3599, ok=13)])
        self.assertNotIn("outcome", self.entry)
        self.assertEqual(self.monitor.daily.current()["jobs"], {})
        self.assertEqual(self.entry["step"],"Chờ lượt tiếp theo")

    def test_shared_or_foreign_cgroup_is_not_worker(self):
        (self.folder/"self").mkdir()
        (self.folder/"self/cgroup").write_text("0::/pod/worker\n")
        group = self.folder/"pod"/"worker"
        group.mkdir(parents=True)
        for pids in ("", "0\n"+str(os.getpid()), "123456789"):
            (group/"cgroup.procs").write_text(pids)
            self.assertIsNone(mon.private_group(self.folder, self.folder))
        (group/"cgroup.procs").write_text(str(os.getpid()))
        self.assertEqual(mon.private_group(self.folder,self.folder), group)

    def test_process_fallback_excludes_unrelated_tasks_and_handles_spaces(self):
        def proc_entry(pid,parent,utime,rss):
            p = self.folder/str(pid)
            p.mkdir()
            fields = ["S",str(parent)] + ["0"]*9 + [str(utime),"1","2","3"] + ["0"]*6 + [str(rss)]
            (p/"stat").write_text(str(pid)+" (a ) name) "+" ".join(fields))
        proc_entry(13,1,44,100)
        proc_entry(51,13,44,50)
        proc_entry(62,51,94,50)
        proc_entry(999,1,88888,999999)
        with patch.object(os, "getpid", return_value=13), patch.object(os, "sysconf",create=True,
                side_effect={"SC_CLK_TCK":100,"SC_PAGE_SIZE":4096}.get):
            self.assertEqual(mon.worker_usage(self.folder), (2,819200))

    def test_process_telemetry_is_labelled(self):
        with patch.object(mon, "private_group", return_value=None), \
             patch.object(mon, "worker_usage", side_effect=[(10,2**26),(12,2**27)]):
            sensor = mon.Resources()
            self.assertIn("Tiến trình",sensor.sample())
            self.now += 20
            self.assertIn("0.10 vCPU · RAM 128 MiB RSS",sensor.sample())
