"""tik_worker.py - HTTP worker + Turnstile solver, port từ tik.py.
Không dùng Playwright. Có hỗ trợ proxy (Tailscale exit node qua AUTOTIK_PROXY_URL).
"""
import asyncio
import http.cookiejar
import json
import os
import random
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

# ================= Site / path / kind mapping =================
SITES = {
    "tikfollowers": {
        "name": "tikfollowers.com",
        "base": "https://tikfollowers.com",
        "page": "https://tikfollowers.com/free-tiktok-followers",
    },
    "tikfames": {
        "name": "tikfames.com",
        "base": "https://tikfames.com",
        "page": "https://tikfames.com/free-tiktok-fans",
    },
}

PAGE_PATHS = {
    "tikfollowers": {
        "followers": "/free-tiktok-followers",
        "likes":     "/free-tiktok-like",
        "views":     "/free-tiktok-video-views",
        "shares":    "/free-tiktok-video-shares",
        "favorites": "/free-tiktok-video-saves",
        "comments":  "/free-tiktok-comments",
    },
    "tikfames": {
        "followers": "/free-tiktok-fans",
        "likes":     "/free-tiktok-likes",
        "views":     "/free-tiktok-video-views",
        "shares":    "/free-tiktok-video-shares",
        "favorites": "/free-tiktok-favorites",
        "comments":  "/free-tiktok-video-comments",
    },
}

KIND_TO_SEARCH_TOOL = {
    "followers": "followers",
    "likes":     "likes",
    "views":     "views",
    "shares":    "shares",
    "favorites": "saves",
    "comments":  "comments",
}
KIND_TO_PROCESS_TYPE = {
    "followers": "followers",
    "likes":     "like",
    "views":     "video_views",
    "shares":    "video_shares",
    "favorites": "video_saves",
    "comments":  "comments",
}

DEFAULT_SITEKEY = "0x4AAAAAAG_jpXIdDZYT0yVP"
AWEME_ID_RE = re.compile(r"/(?:video|photo)/(\d{6,})")
SHORT_HOSTS = ("vm.tiktok.com", "vt.tiktok.com")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


# ================= Proxy helpers =================
def _proxy_url():
    """Đọc proxy từ env (entrypoint.sh của Tailscale export http://127.0.0.1:1056)."""
    raw = (os.environ.get("AUTOTIK_PROXY_URL") or "").strip()
    if not raw:
        return None
    user = (os.environ.get("AUTOTIK_PROXY_USER") or "").strip()
    pwd = (os.environ.get("AUTOTIK_PROXY_PASS") or "").strip()
    if user and pwd:
        p = urllib.parse.urlparse(raw)
        host = p.hostname or ""
        netloc = f"{user}:{pwd}@{host}:{p.port}" if p.port else f"{user}:{pwd}@{host}"
        return urllib.parse.urlunparse(p._replace(netloc=netloc))
    return raw


def _chrome_proxy_arg():
    """Chromium không nhận user:pass trong --proxy-server -> strip credentials."""
    proxy = _proxy_url()
    if not proxy:
        return None
    p = urllib.parse.urlparse(proxy)
    if p.scheme not in ("http", "https", "socks5", "socks4"):
        return None
    host = p.hostname or ""
    if not host:
        return None
    return f"{p.scheme}://{host}:{p.port}" if p.port else f"{p.scheme}://{host}"


class PreserveHeadersRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            for k, v in req.headers.items():
                if k.lower().startswith("x-") and k not in new.headers:
                    new.add_header(k, v)
        return new


def _build_opener(jar=None):
    handlers = [PreserveHeadersRedirect()]
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    proxy = _proxy_url()
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


# ================= URL / string helpers =================
def extract_aweme_id(raw):
    if raw is None:
        return None
    s = str(raw).strip()
    m = AWEME_ID_RE.search(s)
    if m:
        return m.group(1)
    tail = s.rstrip("/").split("/")[-1]
    digits = re.sub(r"\D", "", tail)
    if len(digits) >= 8:
        return digits
    return None


def clean_username(raw):
    u = str(raw).strip()
    u = u.replace("https://www.tiktok.com/", "").replace("https://tiktok.com/", "")
    u = u.split("?")[0].strip("/")
    if u.startswith("@"):
        u = u[1:]
    return u


def clean_video_link(raw):
    u = str(raw).strip()
    if "?" in u and ("tiktok.com/" in u):
        u = u.split("?")[0]
    return u


def resolve_short_url(raw, timeout=20):
    u = str(raw or "").strip()
    if not u:
        return u
    try:
        host = (urllib.parse.urlparse(u).hostname or "").lower()
    except Exception:
        host = ""
    if host not in SHORT_HOSTS:
        return u
    req = urllib.request.Request(u, headers={"user-agent": UA})
    try:
        with _build_opener().open(req, timeout=timeout) as r:
            final = r.geturl()
        if extract_aweme_id(final):
            return clean_video_link(final)
    except Exception:
        pass
    return u


def parse_iso(value):
    if not value:
        return None
    try:
        s = value.replace("Z", "+00:00")
        s = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6], s)
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def is_termux():
    return (bool(os.environ.get("TERMUX_VERSION"))
            or "com.termux" in (os.environ.get("PREFIX") or "")
            or os.path.isdir("/data/data/com.termux/files/usr"))


# ================= Turnstile solver =================
def _capsolver_key():
    for name in ("CAPSOLVER_API_KEY", "CAPSOLVER_KEY"):
        v = (os.environ.get(name) or "").strip()
        if v:
            return v
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(os.path.expanduser("~"), ".capsolver_key"),
              os.path.join(here, "capsolver.key")):
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        return line
        except Exception:
            pass
    return None


def _http_json(url, payload, timeout=30):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "content-type": "application/json", "accept": "application/json", "user-agent": UA})
    with _build_opener().open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _solve_capsolver(page_url, sitekey, action="api", timeout=90):
    key = _capsolver_key()
    if not key or not sitekey:
        return None
    try:
        d = _http_json("https://api.capsolver.com/createTask", {
            "clientKey": key,
            "task": {"type": "AntiTurnstileTaskProxyLess", "websiteURL": page_url,
                     "websiteKey": sitekey, "metadata": {"action": action}},
        })
        tid = d.get("taskId")
        if not tid:
            return None
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(2.0)
            d2 = _http_json("https://api.capsolver.com/getTaskResult", {"clientKey": key, "taskId": tid})
            if d2.get("status") == "ready":
                return (d2.get("solution") or {}).get("token")
            if d2.get("status") == "failed" or d2.get("errorId"):
                return None
    except Exception:
        return None
    return None


def _chrome_binary():
    env = (os.environ.get("TIK_CHROME") or "").strip()
    cands = []
    if env:
        cands.append(env)
    if is_termux():
        prefix = os.environ.get("PREFIX") or "/data/data/com.termux/files/usr"
        cands += [
            os.path.join(prefix, "lib/chromium/chrome"),
            "/data/data/com.termux/files/usr/lib/chromium/chrome",
            os.path.join(prefix, "bin/chromium"),
            os.path.join(prefix, "bin/chromium-browser"),
            os.path.join(prefix, "bin/chrome"),
        ]
    cands += ["/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
              "/usr/bin/google-chrome-stable"]
    for p in cands:
        try:
            if p and os.path.exists(p):
                return p
        except Exception:
            pass
    for name in ("chromium", "chromium-browser", "chrome", "google-chrome", "google-chrome-stable"):
        try:
            p = shutil.which(name)
        except Exception:
            p = None
        if p:
            return p
    return None


_HC_NODRIVER_INSTALL_JS = r"""(() => {
window.__hc = window.__hc || null;
if (!window.__hcHooked) {
    window.__hcHooked = true;
    const of = window.fetch;
    window.fetch = function(input, init){
        try {
            const u = (typeof input === 'string') ? input : (input && input.url) || '';
            const h = (init && init.headers) || {};
            let val = null;
            if (h instanceof Headers) val = h.get('X-Human-Check') || h.get('x-human-check');
            else if (h && typeof h === 'object') val = h['X-Human-Check'] || h['x-human-check'];
            if (val && u.indexOf('/api/') >= 0) {
                window.__hc = val;
                return Promise.resolve(new Response('{}', {status: 200, headers: {'content-type': 'application/json'}}));
            }
        } catch(e) {}
        return of.apply(this, arguments);
    };
}
return 'installed';
})()"""

_HC_NODRIVER_TRIGGER_JS = r"""(() => {
const i = document.querySelector('#inputFieldEl') || document.querySelector('form input[type=text]') || document.querySelector('input[type=text]');
const b = document.querySelector('#searchFormEl button[type=submit]') || document.querySelector('form button[type=submit]') || document.querySelector('button[type=submit]');
if (i) {
    i.focus();
    i.value = 'nhatporn';
    i.dispatchEvent(new Event('input', {bubbles: true}));
    i.dispatchEvent(new Event('change', {bubbles: true}));
}
if (b) b.click();
window.__visit = (window.__visit || 0) + 1;
return JSON.stringify({input: !!i, btn: !!b, visit: window.__visit, hc: !!window.__hc});
})()"""

_HC_NODRIVER_STATE_JS = r"""(() => {
const ifr = [...document.querySelectorAll('iframe')].map(f => (f.src || '')).filter(s => /challenge|turnstile|cloudflare/i.test(s));
const txt = document.body ? (document.body.innerText || '') : '';
return JSON.stringify({
  title: document.title, url: location.href, ready: document.readyState,
  input: !!document.querySelector('#inputFieldEl'),
  btn: !!(document.querySelector('#searchFormEl button[type=submit]') || document.querySelector('form button[type=submit]')),
  cfIframes: ifr.length, cfRes: performance.getEntriesByType('resource').filter(e => /turnstile|challenges\.cloudflare/i.test(e.name)).length,
  hooked: !!window.__hcHooked, hc: !!window.__hc, visit: window.__visit || 0,
  bodyLen: txt.length, bodyHead: txt.replace(/\s+/g, ' ').slice(0, 120)
});
})()"""

_HC_NODRIVER_RECT_JS = r"""(() => {
const f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
if (!f) return null;
const r = f.getBoundingClientRect();
return [r.x, r.y, r.width, r.height];
})()"""

_HC_BROWSER_JS = r"""
window.__hc = null;
if (!window.__hcHooked) {
    window.__hcHooked = true;
    const of = window.fetch;
    window.fetch = function(input, init){
        try {
            const u = (typeof input === 'string') ? input : (input && input.url) || '';
            const h = (init && init.headers) || {};
            let val = null;
            if (h instanceof Headers) val = h.get('X-Human-Check') || h.get('x-human-check');
            else if (h && typeof h === 'object') val = h['X-Human-Check'] || h['x-human-check'];
            if (val && u.indexOf('/api/') >= 0) {
                window.__hc = val;
                return Promise.resolve(new Response('{}', {status: 200, headers: {'content-type': 'application/json'}}));
            }
        } catch(e) {}
        return of.apply(this, arguments);
    };
}
const i = document.querySelector('#inputFieldEl') || document.querySelector('form input[type=text]');
if (i) { i.focus(); i.value = 'nhatporn'; i.dispatchEvent(new Event('input', {bubbles:true})); }
const b = document.querySelector('#searchFormEl button[type=submit]') || document.querySelector('form button[type=submit]');
if (b) b.click();
"""


def _solve_nodriver(page_url, timeout=100, log=None):
    try:
        import nodriver
    except Exception:
        if log:
            log("Thiếu nodriver - chạy: pip install nodriver")
        return None, []
    exe = _chrome_binary()
    if not exe:
        if log:
            log("Không tìm thấy Chromium. Đặt TIK_CHROME=/đường/dẫn/chromium hoặc cài chromium.")
        return None, []
    headless = (os.environ.get("TIK_HEADLESS") or "1").strip() != "0"
    extra = [a for a in (os.environ.get("TIK_CHROME_ARGS") or "").split() if a]

    def _args(ua=None):
        a = []
        if ua:
            a.append("--user-agent=" + ua)
        cproxy = _chrome_proxy_arg()
        if cproxy:
            a.append("--proxy-server=" + cproxy)
        a += [
            "--window-size=1440,1056",
            "--lang=en-US",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--mute-audio",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=IsolateOrigins,site-per-process",
        ]
        return a + extra

    def _kw(ua=None):
        kw = {"headless": headless, "sandbox": False, "browser_args": _args(ua), "lang": "en-US"}
        if exe:
            kw["browser_executable_path"] = exe
        return kw

    result = {"tok": None, "cookies": []}

    async def _detect_ua():
        b = None
        try:
            b = await nodriver.start(**_kw())
            tab = await b.get("about:blank")
            ua = await tab.evaluate("navigator.userAgent")
            return ua if isinstance(ua, str) and ua else None
        except Exception:
            return None
        finally:
            if b is not None:
                try:
                    b.stop()
                    await asyncio.sleep(1.0)
                except Exception:
                    pass

    async def _run(ua):
        browser = None
        try:
            browser = await nodriver.start(**_kw(ua))
            tab = await browser.get(page_url)
            await tab.sleep(2.5)
            await tab.evaluate(_HC_NODRIVER_INSTALL_JS)
            end = time.time() + timeout
            t_start = time.time()
            clicked = 0
            last_click = 0.0
            last_trig = 0.0
            last_state = 0.0
            reloaded = False
            trig_done = False
            while time.time() < end:
                try:
                    tok = await tab.evaluate("window.__hc || null")
                except Exception:
                    tok = None
                if isinstance(tok, str) and tok:
                    result["tok"] = tok
                    break
                now = time.time()
                if now - last_trig >= 4.0 and not trig_done:
                    r = None
                    try:
                        r = await tab.evaluate(_HC_NODRIVER_TRIGGER_JS)
                    except Exception:
                        r = None
                    last_trig = now
                    try:
                        d = json.loads(r) if isinstance(r, str) else {}
                    except Exception:
                        d = {}
                    if d.get("input") and d.get("btn"):
                        try:
                            st = await tab.evaluate(_HC_NODRIVER_STATE_JS)
                            sd = json.loads(st) if isinstance(st, str) else {}
                        except Exception:
                            sd = {}
                        if (sd.get("cfRes") or 0) > 0 or (sd.get("cfIframes") or 0) > 0:
                            trig_done = True
                if now - last_click > 6.0 and clicked < 8:
                    try:
                        rect = await tab.evaluate(_HC_NODRIVER_RECT_JS)
                        if isinstance(rect, (list, tuple)) and len(rect) == 4:
                            await tab.sleep(0.8)
                            rect = await tab.evaluate(_HC_NODRIVER_RECT_JS)
                        if isinstance(rect, (list, tuple)) and len(rect) == 4:
                            cx, cy = rect[0] + 24, rect[1] + 32
                            await tab.mouse_move(cx - 60, cy - 12)
                            await tab.sleep(0.15)
                            await tab.mouse_move(cx - 20, cy - 3)
                            await tab.sleep(0.12)
                            await tab.mouse_move(cx, cy)
                            await tab.sleep(0.2)
                            await tab.mouse_click(cx, cy)
                            clicked += 1
                            last_click = now
                    except Exception:
                        pass
                if not reloaded and now - t_start > 45.0:
                    reloaded = True
                    try:
                        st = await tab.evaluate(_HC_NODRIVER_STATE_JS)
                        d = json.loads(st) if isinstance(st, str) else {}
                        if not d.get("cfIframes") and not d.get("hc"):
                            if log:
                                log("Turnstile: chưa thấy widget sau 45s -> tải lại trang 1 lần...")
                            await tab.reload()
                            await tab.sleep(3.0)
                            await tab.evaluate(_HC_NODRIVER_INSTALL_JS)
                            last_trig = 0.0
                            trig_done = False
                    except Exception:
                        pass
                if log and now - last_state >= 20.0:
                    last_state = now
                    try:
                        st = await tab.evaluate(_HC_NODRIVER_STATE_JS)
                        d = json.loads(st) if isinstance(st, str) else {}
                        log("Turnstile: đang chờ token... (cfIframe=%s, input=%s, btn=%s, visit=%s, body=%s)" % (
                            d.get("cfIframes"), d.get("input"), d.get("btn"), d.get("visit"), d.get("bodyLen")))
                    except Exception:
                        pass
                await tab.sleep(0.5)
            if not result["tok"] and log:
                try:
                    st = await tab.evaluate(_HC_NODRIVER_STATE_JS)
                    d = json.loads(st) if isinstance(st, str) else {}
                    log("Turnstile: hết giờ, không có token (title=%r, cfIframe=%s, cfRes=%s, input=%s, btn=%s, visit=%s, body=%s)" % (
                        str(d.get("title"))[:40], d.get("cfIframes"), d.get("cfRes"), d.get("input"),
                        d.get("btn"), d.get("visit"), d.get("bodyLen")))
                except Exception:
                    pass
            if result["tok"]:
                try:
                    cks = await browser.cookies.get_all()
                    result["cookies"] = [
                        {"name": c.name, "value": c.value, "domain": c.domain,
                         "path": getattr(c, "path", "/") or "/"} for c in cks]
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            if browser is not None:
                try:
                    browser.stop()
                    await asyncio.sleep(1.0)
                except Exception:
                    pass

    async def _main():
        try:
            raw = await asyncio.wait_for(_detect_ua(), timeout=45)
        except Exception:
            raw = None
        if raw:
            ua = raw.replace("HeadlessChrome", "Chrome")
        elif is_termux():
            ua = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Mobile Safari/537.36")
        else:
            ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36")
        if log:
            log("Turnstile: đang giải captcha (Chromium/nodriver)...")
        try:
            await asyncio.wait_for(_run(ua), timeout=timeout + 30)
        except Exception:
            pass

    # Quản lý event loop thủ công để tránh "Event loop is closed"
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(asyncio.wait_for(_main(), timeout=timeout + 60))
    except Exception:
        pass
    finally:
        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            pass
        # Đợi Chrome thoát hẳn trước khi đóng loop
        try:
            loop.run_until_complete(asyncio.sleep(1.5))
        except Exception:
            pass
        try:
            loop.close()
        except Exception:
            pass

    return result["tok"], result["cookies"]


def _solve_browser(page_url, timeout=120, log=None):
    if (os.environ.get("TURNSTILE_SOLVER") or "").strip().lower() == "capsolver":
        return None, []
    if is_termux():
        return _solve_nodriver(page_url, timeout=timeout, log=log)
    try:
        from seleniumbase import sb_cdp
    except Exception:
        return _solve_nodriver(page_url, timeout=timeout, log=log)
    sb = None
    try:
        kwargs = {"headless": True}
        proxy = _proxy_url()
        if proxy:
            kwargs["proxy"] = proxy
        try:
            sb = sb_cdp.Chrome(**kwargs)
        except TypeError:
            # Bản SeleniumBase cũ không nhận proxy=
            sb = sb_cdp.Chrome(headless=True)
        sb.goto(page_url)
        sb.sleep(2)
        sb.execute_script(_HC_BROWSER_JS)
        sb.sleep(2)
        if log:
            log("Turnstile: đang giải captcha (SeleniumBase headless)...")
        try:
            sb.solve_captcha()
        except Exception:
            pass
        end = time.time() + timeout
        while time.time() < end:
            tok = sb.execute_script("return window.__hc || null")
            if tok:
                try:
                    cookies = [{"name": c.name, "value": c.value, "domain": c.domain,
                                "path": getattr(c, "path", "/") or "/"} for c in sb.get_all_cookies()]
                except Exception:
                    cookies = []
                return tok, cookies
            time.sleep(0.5)
    except Exception:
        pass
    finally:
        if sb is not None:
            try:
                sb.quit()
            except Exception:
                pass
    return _solve_nodriver(page_url, timeout=timeout, log=log)


_HC_LOCK = threading.Lock()
_HC_LOCKS = {}
_HC_DATA = {}


def _host_lock(host):
    with _HC_LOCK:
        lk = _HC_LOCKS.get(host)
        if lk is None:
            lk = threading.Lock()
            _HC_LOCKS[host] = lk
        return lk


def hc_get(host):
    with _HC_LOCK:
        return (_HC_DATA.get(host) or {}).get("token")


def hc_cookies(host):
    with _HC_LOCK:
        return list((_HC_DATA.get(host) or {}).get("cookies") or [])


def hc_clear(host, only=None):
    with _HC_LOCK:
        d = _HC_DATA.get(host)
        if d and (only is None or d.get("token") == only):
            _HC_DATA.pop(host, None)


def mint_human_token(page_url, sitekey=None, log=None):
    host = urllib.parse.urlparse(page_url).hostname
    solver = (os.environ.get("TURNSTILE_SOLVER") or "").strip().lower()
    with _host_lock(host):
        hc_clear(host)
        tok, cookies = None, []
        if solver != "browser" and _capsolver_key():
            if log:
                log("Turnstile: đang giải qua CapSolver API...")
            tok = _solve_capsolver(page_url, sitekey or DEFAULT_SITEKEY)
            if not tok and log:
                log("CapSolver thất bại (kiểm tra key / credit)")
        if not tok and solver != "capsolver":
            tok, cookies = _solve_browser(page_url, log=log)
        if tok:
            with _HC_LOCK:
                _HC_DATA[host] = {"token": tok, "cookies": cookies}
            return tok
        return None


# ================= HTTP Client =================
class Client:
    def __init__(self, site_key, kind="followers", label=""):
        cfg = SITES[site_key]
        self.site_key = site_key
        self.kind = kind
        self.base = cfg["base"]
        self.token_url = self.base + "/api/token?scope=tools"
        self.process_url = self.base + "/api/process"
        self.page = cfg["base"] + PAGE_PATHS[site_key][kind]
        self.label = label
        self.sitekey = DEFAULT_SITEKEY
        self.jar = http.cookiejar.CookieJar()
        self.opener = _build_opener(self.jar)
        self.token = None
        self.token_exp = 0.0
        self.last_headers = {}
        self._hc_src = None
        self.last_search_data = {}

    def reset_session(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = _build_opener(self.jar)
        self.token = None
        self.token_exp = 0.0
        self._hc_src = None

    def _apply_hc_cookies(self, host):
        src = getattr(self, "_hc_src", None)
        tok = hc_get(host)
        if not tok or src == tok:
            return
        self._hc_src = tok
        for c in hc_cookies(host):
            if c["name"] == "request_binding":
                continue
            try:
                dom = c.get("domain") or host
                self.jar.set_cookie(http.cookiejar.Cookie(
                    version=0, name=c["name"], value=c["value"], port=None, port_specified=False,
                    domain=dom, domain_specified=True, domain_initial_dot=dom.startswith("."),
                    path=c.get("path") or "/", path_specified=True,
                    secure=True, expires=None, discard=True, comment=None, comment_url=None,
                    rest={}, rfc2109=False))
            except Exception:
                pass

    def _headers(self, token=None, extra=None):
        host = urllib.parse.urlparse(self.base).hostname
        h = {
            "accept": "*/*",
            "user-agent": UA,
            "referer": self.page,
            "origin": self.base,
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
        }
        if token:
            h["content-type"] = "application/json"
            h["x-requested-with"] = "XMLHttpRequest"
            h["x-request-token"] = token
            self._apply_hc_cookies(host)
            hc = hc_get(host)
            if hc:
                h["x-human-check"] = hc
        if extra:
            h.update(extra)
        return h

    def _fix_human(self, status, data, log_tag=""):
        if data.get("code") != "human_check":
            return False
        host = urllib.parse.urlparse(self.base).hostname
        sk = self.last_headers.get("x-human-check") or self.sitekey
        if sk.startswith("0x"):
            self.sitekey = sk
        log = (lambda m: print(f"[{log_tag}] {m}", flush=True)) if log_tag else None
        if log:
            log("human_check -> giải Turnstile")
        return bool(mint_human_token(self.page, sk, log=log))

    def _open(self, req, timeout=45):
        try:
            with self.opener.open(req, timeout=timeout) as r:
                self.last_headers = {k.lower(): v for k, v in r.headers.items()}
                status, body = r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            self.last_headers = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
            status, body = e.code, e.read().decode("utf-8", "replace")
        except Exception as e:
            self.last_headers = {}
            return 0, json.dumps({"code": "net_error", "message": str(e)})
        host = urllib.parse.urlparse(self.base).hostname
        sk = self.last_headers.get("x-human-check")
        if sk and sk.startswith("0x"):
            self.sitekey = sk
        if self.last_headers.get("x-human-again"):
            hc_clear(host, getattr(self, "_hc_src", None))
            self._hc_src = None
        return status, body

    def _json(self, status, body):
        try:
            data = json.loads(body) if body else {}
        except Exception:
            data = {"code": "bad_json", "message": body[:200]}
        return status, data

    def get_token(self, force=False):
        if not force and self.token and time.time() < self.token_exp - 60:
            return self.token
        req = urllib.request.Request(self.token_url, headers=self._headers())
        status, body = self._open(req, timeout=40)
        _, data = self._json(status, body)
        tok = data.get("token")
        if not tok and status in (403, 429):
            time.sleep(2.5 if status == 429 else 1.0)
            try:
                self._open(urllib.request.Request(self.page, headers={"user-agent": UA}), timeout=25)
                status, body = self._open(req, timeout=40)
                _, data = self._json(status, body)
                tok = data.get("token")
            except Exception:
                pass
        if not tok:
            raise RuntimeError(f"khong lay duoc token ({self.site_key}): {status}")
        self.token = tok
        self.token_exp = time.time() + float(data.get("expires_in") or 1800)
        return tok

    def search(self, target, kind="followers", is_video=False, retries=4):
        search_url = self.base + "/api/search"
        tool_name = KIND_TO_SEARCH_TOOL.get(kind, kind)
        payload = {
            "input": target,
            "type": "videoDetails" if is_video else "getUserDetails",
            "tool": tool_name,
        }
        last_status, last_data = 0, {"code": "net_error", "message": "search chua chay"}
        tag = self.label or self.site_key
        for attempt in range(retries + 3):
            token = self.get_token()
            req = urllib.request.Request(search_url, data=json.dumps(payload).encode(),
                                         method="POST", headers=self._headers(token))
            status, body = self._open(req, timeout=90)
            _, data = self._json(status, body)
            code = data.get("code")
            if code == "human_check":
                last_status, last_data = status, data
                if self._fix_human(status, data, tag):
                    continue
                return last_status, last_data
            if code in ("token_missing", "invalid_token", "token_expired", "token_invalid"):
                self.get_token(force=True)
                continue
            if status in (0, 502, 503, 504) or code in ("unavailable", "rate_limited", "too_many_requests",
                                                        "net_error", "bad_json"):
                last_status, last_data = status, data
                time.sleep(2.0 + attempt * 2.0 + random.uniform(0, 1.2))
                continue
            return status, data
        return last_status, last_data

    def process(self, target, kind="followers", is_video=False, amount=None, retries=3):
        proc_type = KIND_TO_PROCESS_TYPE.get(kind, kind)
        last_status, last_data = 0, {"code": "net_error", "message": "process chua chay"}
        tag = self.label or self.site_key
        searched = False
        s_status = 0
        s_data = {}
        extra = None
        payload = None
        for attempt in range(retries + 6):
            if not searched:
                s_status, s_data = self.search(target, kind, is_video)
                s_code = s_data.get("code")
                if s_status in (0, 502, 503, 504) or s_code in ("unavailable", "rate_limited", "too_many_requests",
                                                                 "net_error", "bad_json"):
                    return s_status, {"code": "unavailable", "from": "search",
                                      "message": s_data.get("message")}
                if s_status != 200 or s_code:
                    return s_status, s_data
                ticket = s_data.get("a74nk") or self.last_headers.get("x-a74nk") or s_data.get("search_id")

                self.last_search_data = s_data
                if is_video:
                    aweme_id = s_data.get("aweme_id") or extract_aweme_id(target)
                    if not aweme_id:
                        return s_status, {"code": "no_aweme_id",
                                          "message": "khong lay duoc aweme_id tu search/URL"}
                    payload = {"type": proc_type, "aweme_id": str(aweme_id)}
                else:
                    payload = {"type": proc_type, "username": target}
                if amount:
                    payload["amount"] = int(amount)
                extra = {"x-a74nk": str(ticket)} if ticket else None
                searched = True

            token = self.get_token()
            req = urllib.request.Request(self.process_url, data=json.dumps(payload).encode(),
                                         method="POST", headers=self._headers(token, extra))
            status, body = self._open(req, timeout=90)
            _, data = self._json(status, body)
            code = data.get("code")
            if code == "human_check":
                last_status, last_data = status, data
                if self._fix_human(status, data, tag):
                    continue
                return last_status, last_data
            if code in ("token_missing", "invalid_token", "token_expired", "token_invalid"):
                self.get_token(force=True)
                continue
            if code == "bad_ticket":
                searched = False
                continue
            if code in ("unavailable",) or (status in (0, 502, 503, 504) and code != "delivery_off"):
                last_status, last_data = status, data
                time.sleep(2.0 + attempt * 2.5 + random.uniform(0, 1.5))
                continue
            return status, data
        return last_status, last_data


# ================= API cho AutoTik-Lite (main.py) =================
def check_delivery(site_key, kind, timeout=12):
    path = PAGE_PATHS.get(site_key, {}).get(kind)
    if not path:
        return None
    url = SITES[site_key]["base"] + path
    try:
        req = urllib.request.Request(url, headers={"user-agent": UA, "accept": "text/html"})
        with _build_opener().open(req, timeout=timeout) as r:
            html = r.read().decode("utf-8", "replace")
    except Exception:
        return None
    m = re.search(r'data-delivery="([a-z]+)"', html)
    if m:
        return m.group(1)
    return "on" if "data-tool=" in html else None


def run_once(site_key, kind, target, is_video, log_cb=None):
    """Gửi 1 lượt: search + process. Trả về dict kết quả cho main.py."""
    client = Client(site_key, kind=kind, label=f"{site_key}:{kind}")
    try:
        status, data = client.process(target, kind=kind, is_video=is_video)
        out = {"status": status}
        out.update(data)
        return out
    except Exception as e:
        return {"code": "net_error", "status": 0, "message": str(e)}
