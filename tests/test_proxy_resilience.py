"""Offline proxy, fail-closed, redaction, and restart resilience tests."""
import asyncio
import base64
import json
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

import main
import monitoring


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MockAuthHttpProxy:
    """Minimal loopback HTTP proxy returning synthetic HTML without touching the Internet."""

    def __init__(self, username="u_test", password="p_secret_value", body=None):
        self.expected = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        self.body = body or b"<html><body><main>Proxy reached</main></body></html>"
        self.requests = 0
        self.authed = 0
        self.server = None
        self.port = None

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def handle(self, reader, writer):
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            lines = raw.decode("latin1").split("\r\n")
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            self.requests += 1
            if headers.get("proxy-authorization") != self.expected:
                writer.write(
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b'Proxy-Authenticate: Basic realm="test"\r\n'
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
                return
            self.authed += 1
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                + f"Content-Length: {len(self.body)}\r\nConnection: close\r\n\r\n".encode()
                + self.body
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()
            with _suppress():
                await writer.wait_closed()


class _suppress:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return True


class ProxyConfigTests(unittest.TestCase):
    def test_validation_and_no_secret_in_errors(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(main.proxy_config())

        with patch.dict(os.environ, {
            "AUTOTIK_PROXY_URL": "http://100.64.0.9:8080",
            "AUTOTIK_PROXY_USER": "alice",
            "AUTOTIK_PROXY_PASS": "s3cr3t!",
        }, clear=True):
            cfg = main.proxy_config()
            self.assertEqual(cfg, {
                "server": "http://100.64.0.9:8080",
                "username": "alice",
                "password": "s3cr3t!",
            })
            self.assertNotIn("bypass", cfg)

        with patch.dict(os.environ, {"AUTOTIK_PROXY_URL": "socks5h://127.0.0.1:1055"}, clear=True):
            self.assertEqual(main.proxy_config(), {"server": "socks5://127.0.0.1:1055"})

        bad_cases = [
            {"AUTOTIK_PROXY_USER": "onlyuser"},
            {"AUTOTIK_PROXY_URL": "http://100.64.0.9:8080", "AUTOTIK_PROXY_USER": "alice"},
            {"AUTOTIK_PROXY_URL": "http://alice:pw123@100.64.0.9:8080"},
            {"AUTOTIK_PROXY_URL": "socks5://127.0.0.1:1055", "AUTOTIK_PROXY_USER": "a", "AUTOTIK_PROXY_PASS": "b"},
            {"AUTOTIK_PROXY_URL": "ftp://100.64.0.9:21"},
            {"AUTOTIK_PROXY_URL": "http://100.64.0.9"},
            {"AUTOTIK_PROXY_URL": "http://100.64.0.9:70000"},
            {"AUTOTIK_PROXY_URL": "http://100.64.0.9:8080/path"},
            {"AUTOTIK_PROXY_URL": "http://100.64.0.9:8080\nfoo"},
        ]
        for env in bad_cases:
            with self.subTest(keys=sorted(env)), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ValueError) as ctx:
                    main.proxy_config()
                msg = str(ctx.exception)
                self.assertNotIn("100.64.0.9", msg)
                self.assertNotIn("pw123", msg)

    def test_redaction_and_direct_env_isolation(self):
        env = {
            "AUTOTIK_PROXY_URL": "http://100.64.99.8:3128",
            "AUTOTIK_PROXY_USER": "privuser",
            "AUTOTIK_PROXY_PASS": "privpass",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = main.proxy_config()
            self.assertEqual(cfg["server"], "http://100.64.99.8:3128")
            self.assertNotIn("HTTP_PROXY", os.environ)
            self.assertNotIn("HTTPS_PROXY", os.environ)
            redacted = main.redact_proxy_text("Failed via http://100.64.99.8:3128 user=privuser pass=privpass")
            self.assertNotIn("100.64.99.8", redacted)
            self.assertNotIn("privuser", redacted)
            self.assertNotIn("privpass", redacted)

    def test_entrypoint_safety_contract(self):
        script = (Path(__file__).resolve().parent.parent / "entrypoint.sh").read_text(encoding="utf8")
        self.assertNotIn("\r\n", script)
        self.assertNotIn("--ephemeral", script)
        self.assertIn("--tun=userspace-networking", script)
        self.assertIn("--exit-node-allow-lan-access=false", script)
        self.assertIn("--accept-routes=false", script)
        self.assertIn("tr -d '\\r\\n '", script)
        self.assertIn('st.get("BackendState") != "Running"', script)
        self.assertIn('not st.get("ExitNodeStatus")', script)
        self.assertIn("stop_tailscaled", script)
        self.assertIn("AUTOTIK_PROXY_BYPASS=\"\"", script)
        self.assertNotIn("export HTTP_PROXY", script)
        self.assertNotIn("export HTTPS_PROXY", script)
        self.assertNotIn("set -- tailscale", script)
        self.assertNotIn("echo \"$AUTOTIK_TS_AUTHKEY\"", script)
        self.assertNotIn("echo \"$exit_node\"", script)
        self.assertIn('exec "$@"', script)


class ProxyBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_test_mode_ignores_proxy_env(self):
        dead_port = free_port()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AUTOTIK_PROXY_URL": f"http://127.0.0.1:{dead_port}",
        }):
            pw = await main.async_playwright().start()
            self.addAsyncCleanup(pw.stop)
            cfg = main.load_config()
            ctx = await main.launch(pw, cfg, Path(folder), test=True)
            try:
                page = await ctx.new_page()
                await page.goto(main.jobs(cfg)[0]["url"])
                self.assertIn("next free turn", (await page.inner_text("body")).lower())
            finally:
                await ctx.close()

    async def test_chromium_routes_through_authenticated_http_proxy(self):
        proxy = MockAuthHttpProxy("u_test", "p_secret_value")
        await proxy.start()
        self.addAsyncCleanup(proxy.stop)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AUTOTIK_PROXY_URL": f"http://127.0.0.1:{proxy.port}",
            "AUTOTIK_PROXY_USER": "u_test",
            "AUTOTIK_PROXY_PASS": "p_secret_value",
            "AUTOTIK_ADBLOCK": "off",
        }):
            pw = await main.async_playwright().start()
            self.addAsyncCleanup(pw.stop)
            cfg = main.load_config()
            ctx = await main.launch(pw, cfg, Path(folder), test=False)
            try:
                page = await ctx.new_page()
                await page.goto("http://proxy-fixture.invalid/check", timeout=10000)
                self.assertIn("Proxy reached", await page.inner_text("body"))
                self.assertGreaterEqual(proxy.authed, 1)
            finally:
                await ctx.close()

    async def test_fail_closed_preserves_state_and_recovers(self):
        # Round 1 simulates PC offline / router restart / private network outage.
        dead_port = free_port()
        cfg = dict(main.load_config(), services=["follow"], sites=["tikfollowers.com"])
        job = main.jobs(cfg)[0]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            future_due = time.time() + 900
            entry = {"target": job["target"], "due": future_due, "ok": 7, "errors": 1, "step": "Đợi chạy"}
            data = {job["key"]: entry}
            status_file = folder / "status.json"
            logs = []
            monitor = monitoring.Monitor(folder, data, [job], logs.append)
            monitor.daily.add(job["key"], ok=3, errors=1)

            def save_state():
                main.save(status_file, data)

            pw = await main.async_playwright().start()
            self.addAsyncCleanup(pw.stop)
            with patch.dict(os.environ, {
                "AUTOTIK_PROXY_URL": f"http://127.0.0.1:{dead_port}",
                "AUTOTIK_ADBLOCK": "off",
            }), patch.object(main, "log", lambda *items: logs.append(" ".join(map(str, items)))):
                ctx = await main.launch(pw, cfg, folder, test=False)
                try:
                    page = await ctx.new_page()
                    await main.run_job(job, page, entry, folder, save_state, False, False, monitor=monitor)
                finally:
                    await ctx.close()

            self.assertEqual(entry["ok"], 7)
            self.assertEqual(entry["outcome"], "Lượt lỗi")
            self.assertGreater(entry["due"], time.time() + 60)
            self.assertTrue(entry["step"].startswith("Lỗi trang "))
            self.assertNotIn(f"127.0.0.1:{dead_port}", entry["step"])
            saved = json.loads(status_file.read_text(encoding="utf8"))
            self.assertEqual(saved[job["key"]]["ok"], 7)
            self.assertEqual(monitor.daily.current()["jobs"][job["key"]]["ok"], 3)
            self.assertEqual(monitor.daily.current()["jobs"][job["key"]]["failed"], 1)

            # Round 2 simulates home PC coming back online (potentially with a new public IP).
            body = b"<html><body><main>Give it a few minutes. Your next free turn in 12:34</main></body></html>"
            recovered_proxy = MockAuthHttpProxy("u_test", "p_secret_value", body=body)
            await recovered_proxy.start()
            self.addAsyncCleanup(recovered_proxy.stop)
            job_http = dict(job, url="http://tikfollowers.com/free-tiktok-followers")
            with patch.dict(os.environ, {
                "AUTOTIK_PROXY_URL": f"http://127.0.0.1:{recovered_proxy.port}",
                "AUTOTIK_PROXY_USER": "u_test",
                "AUTOTIK_PROXY_PASS": "p_secret_value",
                "AUTOTIK_ADBLOCK": "off",
            }):
                ctx2 = await main.launch(pw, cfg, folder, test=False)
                try:
                    page2 = await ctx2.new_page()
                    await page2.goto(job_http["url"], timeout=10000)
                    text = await page2.inner_text("body")
                    self.assertIn("12:34", text)
                    self.assertGreaterEqual(recovered_proxy.authed, 1)
                finally:
                    await ctx2.close()

    async def test_two_services_isolated_data_survive_restart(self):
        # Simulate autotik-lite and autotik-lite-2 running concurrently with separate /app/data folders.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = []
            for name, site in (("autotik-lite", "tikfollowers.com"), ("autotik-lite-2", "tikfames.com")):
                folder = root / name
                folder.mkdir()
                cfg = dict(main.load_config(), services=["follow"], sites=[site])
                queue = main.jobs(cfg)
                data = {queue[0]["key"]: {"target": queue[0]["target"], "due": 0, "ok": 2}}
                m1 = monitoring.Monitor(folder, data, queue, lambda *a: None)
                m1.daily.add(queue[0]["key"], ok=2, errors=1)
                main.save(folder / "status.json", data)
                # Restart service with the same persistent folder.
                reloaded = json.loads((folder / "status.json").read_text(encoding="utf8"))
                m2 = monitoring.Monitor(folder, reloaded, queue, lambda *a: None)
                results.append((site, reloaded[queue[0]["key"]]["ok"], m2.daily.current()["restarts"],
                                m2.daily.current()["jobs"][queue[0]["key"]]["ok"]))
            self.assertEqual(results, [
                ("tikfollowers.com", 2, 1, 2),
                ("tikfames.com", 2, 1, 2),
            ])
