"""Run explicitly with python -m pytest qa/sb_smoke.py --headless.

Exercise the assembled browser code on a loopback-only fixture. Never load
a deployment profile, read user configuration, or visit a service URL.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from selenium.webdriver.support.ui import WebDriverWait

import main


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"""<!doctype html><meta charset=utf-8>
            <main>Send again in <b data-countdown>12:59</b></main>
            <canvas aria-hidden="true" style="transition:opacity 5s"></canvas>
            <output id="choice">untouched</output>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture(scope="module")
def local_page():
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


def load(sb, local_page, monkeypatch, service, site, mode):
    monkeypatch.setenv("AUTOTIK_WEB_MODE", mode)
    cfg = dict(services=[service], sites=[site], username="fixture",
               video="https://www.tiktok.com/@fixture/video/1234567890123456789")
    job, = main.jobs(cfg)
    sb.open(local_page)
    sb.assert_exact_text("12:59", "[data-countdown]")
    # A lexical URL supplies the expected site identity to the injected code.
    # Browser navigation, storage and network remain local.
    sb.driver.execute_script(
        "const location = new URL(arguments[0]); return (" + job["run"] + ")('');",
        job["url"],
    )
    wait_seconds(sb, 779)


def wait_seconds(sb, seconds):
    def ready(driver):
        status = driver.execute_script("return window.__autotikLiteRead?.(false, '')")
        return status and status["seconds"] == seconds

    WebDriverWait(sb.driver, 6, poll_frequency=0.2).until(ready)
    assert sb.driver.current_url.startswith("http://127.0.0.1:")


@pytest.mark.parametrize("service", ["follow", "likes", "views"])
@pytest.mark.parametrize("site", main.SITES)
def test_timer_replaced(sb, local_page, monkeypatch, service, site):
    load(sb, local_page, monkeypatch, service, site, "ultra")
    sb.execute_script("document.querySelector('[data-countdown]').textContent = '12:58'")
    wait_seconds(sb, 778)
    sb.execute_script("""document.querySelector('[data-countdown]').outerHTML =
        '<b data-countdown>00:04</b>'""")
    wait_seconds(sb, 4)
    sb.assert_exact_text("untouched", "#choice")


@pytest.mark.parametrize("service", ["follow", "likes"])
@pytest.mark.parametrize("site", main.SITES)
def test_notification_scope(sb, local_page, monkeypatch, service, site):
    load(sb, local_page, monkeypatch, service, site, "ultra")
    sb.execute_script("""
        const dialog = document.createElement('dialog');
        dialog.innerHTML = '<h2>Other dialog</h2><button data-ask-go>Allow</button>' +
          '<button data-ask-no data-ask-for="ready">Not now</button>';
        document.body.append(dialog);
        dialog.onclick = event => {
            document.querySelector('#choice').textContent = event.target.textContent;
            dialog.close();
        };
        dialog.showModal();
    """)
    WebDriverWait(sb.driver, 6).until(lambda d: d.execute_script(
        "return window.__autotikLiteRead(false, '').step === 'Xác minh / Popup'"))
    sb.assert_exact_text("untouched", "#choice")
    sb.execute_script("""
        const dialog = document.querySelector('dialog');
        dialog.querySelector('h2').textContent = 'Want a heads-up?';
        dialog.querySelector('[data-ask-no]').disabled = true;
        dialog.setAttribute('data-notify-ask', '');
    """)
    WebDriverWait(sb.driver, 6).until(lambda d: d.execute_script(
        "return window.__autotikLiteRead(false, '').step === 'Chờ popup'"))
    sb.assert_exact_text("untouched", "#choice")
    sb.execute_script("document.querySelector('[data-ask-no]').disabled = false")
    sb.assert_exact_text("Not now", "#choice", timeout=6)
    sb.assert_element_not_visible("dialog")


@pytest.mark.parametrize("mode", ["normal", "light", "ultra"])
@pytest.mark.parametrize("service", ["follow", "likes", "views"])
def test_web_mode(sb, local_page, monkeypatch, mode, service):
    load(sb, local_page, monkeypatch, service, main.SITES[0], mode)
    expected = "normal" if service == "views" else mode
    style = sb.execute_script("""
        const css = getComputedStyle(document.querySelector('canvas'));
        return [css.visibility, css.transitionDuration];
    """)
    assert style == ["hidden" if expected == "ultra" else "visible",
                     "5s" if expected == "normal" else "0.001s"]
