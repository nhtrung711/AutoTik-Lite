"""Local Chromium probes for filtering, tabs, and cache. No public URLs."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import main


class BrowserFilter(unittest.IsolatedAsyncioTestCase):
    def test_modes(self):
        for mode, domains in [("OFF", ()), ("no", ()), ("Safe", main.AD_DOMAINS_SAFE),
                              ("", main.AD_DOMAINS_SAFE), (" strict ", main.AD_DOMAINS_STRICT)]:
            with self.subTest(mode=mode), patch.dict(os.environ, AUTOTIK_ADBLOCK=mode):
                self.assertEqual(main.ad_domains(), domains)
        self.assertIsNone(main.blocked_domain("https://example.org/?a=popads.net", main.AD_DOMAINS_SAFE))
        self.assertIsNone(main.blocked_domain("https://notpopads.net/", main.AD_DOMAINS_SAFE))
        self.assertEqual(main.blocked_domain("https://x.POPADS.net./", main.AD_DOMAINS_SAFE), "popads.net")
        self.assertIsNone(main.blocked_domain("https://doubleclick.net/", main.AD_DOMAINS_SAFE))
        self.assertEqual(main.blocked_domain("https://doubleclick.net/", main.AD_DOMAINS_STRICT), "doubleclick.net")

    async def test_only_ad_popup_closes_and_logs_domain(self):
        page = Mock(url="https://ads.example/path?private=1#test", opener=AsyncMock(return_value=None),
                    close=AsyncMock(), is_closed=Mock(return_value=False))
        domains = ("ads.example",)
        await main.check_popup(page, domains)
        page.close.assert_not_called()
        page.opener.return_value = Mock()
        with patch.object(main, "log") as log:
            await main.check_popup(page, domains)
            page.close.assert_awaited_once()
            self.assertEqual(log.call_args.args[-1], "ads.example")
            self.assertNotIn("private", str(log.call_args))
        page.close.reset_mock()
        async def redirected():
            page.url = "https://service.example/help"
            return Mock()
        page.opener.side_effect = redirected
        await main.check_popup(page, domains)
        page.close.assert_not_called()

    async def test_local_cache_and_help_tab(self):
        requests = []
        async def serve(reader, writer):
            try:
                request = await reader.readuntil(b"\r\n\r\n")
                path = request.split()[1]
                requests.append(path)
                if path == b"/cache.js":
                    body = b"window.loaded=true;"
                    headers = b"Content-Type: application/javascript\r\nCache-Control: public, max-age=7200"
                else:
                    body = b'<html><body><script src="/cache.js"></script>ok</body></html>'
                    headers = b"Content-Type: text/html"
                writer.write(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\nConnection: close\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        root = f"http://127.0.0.1:{port}"
        async with server, main.async_playwright() as pw:
            for mode in ("off", "safe", "strict"):
                requests.clear()
                with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                        patch.dict(os.environ, AUTOTIK_ADBLOCK=mode), \
                        patch.object(main, "AD_DOMAINS_SAFE", main.AD_DOMAINS_SAFE + ("localhost",)), \
                        patch.object(main, "AD_DOMAINS_STRICT", main.AD_DOMAINS_STRICT + ("localhost",)):
                    ctx = await main.launch(pw, {"browser":"chromium"}, Path(tmp))
                    try:
                        page = ctx.pages[0]
                        for n in range(3):
                            await page.goto(f"{root}/{n}")
                            self.assertTrue(await page.evaluate("window.loaded"))
                        self.assertEqual(requests.count(b"/cache.js"), 1)
                        async with page.expect_popup(timeout=5000) as child:
                            await page.evaluate("() => { window.open('/help?sample=demo') }")
                        popup = await child.value
                        await popup.wait_for_load_state()
                        await asyncio.sleep(.15)
                        self.assertFalse(popup.is_closed())
                        if mode != "off":
                            for name in ("localhost", "sub.localhost"):
                                async with page.expect_event("requestfailed", timeout=5000) as failure:
                                    await page.evaluate("url => fetch(url).catch(() => null)",
                                                        f"http://{name}:{port}/blocked")
                                self.assertIn("inspector", (await failure.value).failure.lower())
                            self.assertNotIn(b"/blocked", requests)
                    finally:
                        await ctx.close()
