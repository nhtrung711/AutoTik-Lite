"""SeleniumBase runtime for the two Docker workers. One driver per scheduler."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
import re
import shutil
from urllib.parse import urlsplit

from seleniumbase import Driver
from selenium.common.exceptions import WebDriverException


class BrowserFailure(RuntimeError):
    """Safe to log. Do not propagate browser commands, credentials or URLs."""


async def _fixture(reader, writer):
    try:
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
                     b"Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'\r\n"
                     b"Connection: close\r\n\r\n"
                     b"<main>Your next free turn in <b data-countdown>12:54</b></main>")
        await writer.drain()
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


def _options(folder, show, proxy, domains, test):
    args = ["--disable-dev-shm-usage", "--disable-background-networking",
            "--disable-smooth-scrolling", "--num-raster-threads=1", "--mute-audio"]
    if test:
        # Only Chromium's loopback exemption can reach the in-process fixture.
        args.append("--proxy-server=http://127.0.0.1:1")
    elif proxy:
        if proxy.get("username") or proxy.get("password"):
            raise BrowserFailure("SeleniumBase không hỗ trợ proxy cần mật khẩu trong bản này")
        server = proxy["server"]
        if not re.fullmatch(r"(?:https?|socks5)://(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\]):[0-9]+", server):
            raise BrowserFailure("Địa chỉ proxy không hợp lệ")
        args.append("--proxy-server=" + server)
        if proxy.get("bypass"):
            args.append("--proxy-bypass-list=" + proxy["bypass"].replace(",", ";"))
    if domains:
        args.append("--host-resolver-rules=" + ",".join(
            f"MAP {prefix}{host} ~NOTFOUND" for host in domains for prefix in ("", "*.")))
    return dict(browser="chrome", binary_location=shutil.which("chromium"),
                headless=not show, headed=show, locale_code="en-US",
                user_data_dir=str((folder / "browser").resolve()),
                page_load_strategy="eager", enable_popup_blocking=True,
                window_size="1280,800" if show else "1024,640",
                chromium_arg=args, driver_version="keep", uc=False)


class Browser:
    seleniumbase = True

    def __init__(self):
        self.driver = None
        self.servers = {}
        self.pages = []
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="browser")

    async def call(self, fn, *args):
        # Tab selection and its command always run together on the same thread.
        try:
            return await asyncio.get_running_loop().run_in_executor(self.pool, partial(fn, *args))
        except WebDriverException as exc:
            raise BrowserFailure("WebDriver: " + type(exc).__name__) from None

    @classmethod
    async def launch(cls, folder, show, test, proxy, domains):
        options = _options(folder, show, proxy, domains, test)
        self = cls()
        self.domains = domains
        self.test = test
        try:
            await self.call(self._start, options)
            return self
        except BaseException:
            await self.close()
            raise

    def _start(self, options):
        try:
            driver = self.driver = Driver(**options)
        except Exception as exc:
            raise BrowserFailure("Không mở được SeleniumBase: " + type(exc).__name__) from None
        driver.set_script_timeout(10)
        driver.set_page_load_timeout(25)
        for handle in driver.window_handles[1:]:
            driver.switch_to.window(handle)
            driver.close()
        driver.switch_to.window(driver.window_handles[0])
        driver.get("about:blank")
        self.pages.append(Page(self, driver.current_window_handle))

    async def new_page(self):
        def create():
            self.driver.switch_to.new_window("tab")
            return Page(self, self.driver.current_window_handle)
        page = await self.call(create)
        self.pages.append(page)
        return page

    async def close(self):
        for server in self.servers.values():
            server.close()
            await server.wait_closed()
        def quit_driver():
            if self.driver is not None:
                self.driver.quit()
        try:
            with suppress(BrowserFailure):
                await self.call(quit_driver)
        finally:
            self.pool.shutdown(wait=False)


class Page:
    def __init__(self, browser, handle):
        self.browser = browser
        self.handle = handle
        self.url = "about:blank"
        self.closed = False
        d = browser.driver
        d.execute_cdp_cmd("Network.enable", {})
        d.execute_cdp_cmd("Network.setBypassServiceWorker", {"bypass": True})
        d.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "deny"})
        d.execute_cdp_cmd("Emulation.setTimezoneOverride", {"timezoneId": "Asia/Ho_Chi_Minh"})
        if browser.domains:
            d.execute_cdp_cmd("Network.setBlockedURLs", {"urls": [
                f"{scheme}://{prefix}{host}{port}/*" for host in browser.domains
                for scheme in ("http", "https") for prefix in ("", "*.") for port in ("", ":*")]})

    def is_closed(self):
        return self.closed

    def _select(self):
        d = self.browser.driver
        d.switch_to.window(self.handle)
        return d

    async def goto(self, url, *, wait_until="commit", timeout=25000):
        target = url
        if self.browser.test and url != "about:blank":
            # Each simulated site needs its own origin for storage and Web Locks.
            site = urlsplit(url)
            if site.hostname not in self.browser.servers:
                server = await asyncio.start_server(_fixture, "127.0.0.1", 0)
                self.browser.servers[site.hostname] = server
            port = self.browser.servers[site.hostname].sockets[0].getsockname()[1]
            target = f"http://127.0.0.1:{port}{site.path}"

        def navigate():
            d = self._select()
            d.set_page_load_timeout(timeout / 1000)
            d.get(target)
            if d.current_url.split("?")[0].split("#")[0].rstrip("/") != target.split("?")[0].rstrip("/"):
                raise BrowserFailure("Trang chuyển hướng ngoài địa chỉ đã chọn")
            self.actual = target
            self.url = url
        await self.browser.call(navigate)

    async def close(self):
        # Keep the session alive even if the last task fails.
        def discard():
            d = self._select()
            if len(d.window_handles) == 1:
                d.switch_to.new_window("tab")
                self.browser.pages.append(Page(self.browser, d.current_window_handle))
                d.switch_to.window(self.handle)
            d.close()
        try:
            await self.browser.call(discard)
        finally:
            self.closed = True
            self.browser.pages.remove(self)

    @staticmethod
    def _verification(d):
        # Read visible prompts only. Never click or extract challenge responses.
        state = ""
        try:
            frames = d.execute_script("""
                return [...document.querySelectorAll('iframe')].filter(el =>
                    el.src.startsWith('https://challenges.cloudflare.com/') &&
                    el.offsetWidth > 5 && el.offsetHeight > 5 &&
                    el.checkVisibility({opacityProperty:true, visibilityProperty:true}))
            """)
            for frame in frames:
                d.switch_to.frame(frame)
                try:
                    text, checkbox = d.execute_script("""
                        return [document.body?.innerText || '', [...document.querySelectorAll(
                          'input[type=checkbox],[role=checkbox]')].some(el => el.checkVisibility())]
                    """)
                    if checkbox or re.search(r"verify (?:that )?you(?: are|'re) (?:a )?human|xác minh bạn là (?:con )?người", text, re.I):
                        return "manual"
                    if not re.match(r"^(?:success(?:ful)?|(?:xác minh )?thành công)\b", text.strip(), re.I):
                        state = "waiting"
                    elif not state:
                        state = "success"
                finally:
                    d.switch_to.default_content()
        except WebDriverException:
            return "waiting"
        return state

    async def read_status(self, job, final):
        def read():
            d = self._select()
            target = job["url"]
            actual = self.actual if self.browser.test else target
            state = "" if final else self._verification(d)
            # Check the real document again inside the same JS invocation.
            code = """
                if ((window.location.origin + window.location.pathname).replace(/[/]$/, '') !== arguments[0])
                    return {wrongPage:true};
                if (window.__autotikLiteRead)
                    return window.__autotikLiteRead(arguments[1], arguments[2]);
                return null;
            """
            status = d.execute_script(code, actual, final, state)
            if status and status.get("wrongPage"):
                raise BrowserFailure("Trang chuyển hướng ngoài địa chỉ đã chọn")
            if status is None and not final:
                fixture = "const location = new URL(arguments[1]);" if self.browser.test else ""
                status = d.execute_script("""
                    if ((window.location.origin + window.location.pathname).replace(/[/]$/, '') !== arguments[0])
                        return null;
                """ + fixture + "return (" + job["run"] + ")(arguments[2]);", actual, target, state)
            return status
        return await self.browser.call(read)
