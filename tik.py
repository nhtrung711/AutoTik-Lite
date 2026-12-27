"""Northflank adaptation of tik.py. Interactive CLI and one-site container worker."""
import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import math
import os
import re
import signal
import time
from urllib.parse import quote

import requests

from coordinator import connect
from heartbeat import Heartbeat
from main import ROOT, load_config, log as write_log, proxy_config, save, single_runner

import random
import sys
import threading
import urllib.parse
from collections import deque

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

FEATURES = {
    "1": {"kind": "followers", "search_tool": "followers", "process_type": "followers",    "label": "Followers", "is_video": False},
    "2": {"kind": "likes",     "search_tool": "likes",     "process_type": "like",         "label": "Likes",     "is_video": True},
    "3": {"kind": "views",     "search_tool": "views",     "process_type": "video_views",  "label": "Views",     "is_video": True},
    "4": {"kind": "shares",    "search_tool": "shares",    "process_type": "video_shares", "label": "Shares",    "is_video": True},
    "5": {"kind": "favorites", "search_tool": "saves",     "process_type": "video_saves",  "label": "Favorites", "is_video": True},
    "6": {"kind": "comments",  "search_tool": "comments",  "process_type": "comments",     "label": "Comments",  "is_video": True},
}

# Trang cua tung tool tren tung web -> de doc data-delivery (on/off/soon)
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

DELIVERY_TXT = {
    "verification": "Cần xác minh",
    "on":   "dang chay",
    "off":  "web dang tat",
    "soon": "web chua mo (sap ra mat)",
}

KIND_TO_SEARCH_TOOL = {v["kind"]: v["search_tool"] for v in FEATURES.values()}
KIND_TO_PROCESS_TYPE = {v["kind"]: v["process_type"] for v in FEATURES.values()}

KIND_TO_SEARCH_STAT = {
    "followers": "followers_count",
    "likes":     "digg_count",
    "views":     "play_count",
    "shares":    "share_count",
    "favorites": "collect_count",
    "comments":  "comment_count",
}

KIND_TO_STAT_KEY = {
    "followers": "followerCount",
    "likes":     "diggCount",
    "views":     "playCount",
    "shares":    "shareCount",
    "favorites": "collectCount",
    "comments":  "commentCount",
}


DEFAULT_LIST_PATH = os.getenv("AUTOTIK_LIST_PATH", "/storage/emulated/0/ListAccID.txt")
AWEME_ID_RE = re.compile(r"/(?:video|photo)/(\d{6,})")
SHORT_HOSTS = ("vm.tiktok.com", "vt.tiktok.com")


def extract_aweme_id(raw):
    """Lấy aweme_id ra khỏi link hoặc chuỗi id. Không có -> None."""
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



def http_session(proxy):
    http = requests.Session()
    http.trust_env = False
    http.headers.update({'User-Agent':'AutoTik-Lite/1.0'})
    if proxy:
        url = proxy['server']
        if 'username' in proxy:
            auth = ':'.join(quote(proxy[k], safe='') for k in ('username','password'))
            url = url.replace('://', '://'+auth+'@', 1)
        http.proxies['https'] = url
    return http


def resolve_short_url(raw, timeout=20):
    url = raw.strip()
    with http_session(proxy_config()) as http:
        for _ in range(5):
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme != 'https' or parsed.netloc.lower() not in (*SHORT_HOSTS,'tiktok.com','www.tiktok.com','m.tiktok.com'):
                raise ValueError('Cần link HTTPS của TikTok.')
            if AWEME_ID_RE.search(parsed.path):
                return clean_video_link(url)
            response = http.get(url, allow_redirects=False, timeout=timeout)
            if not response.is_redirect:
                break
            url = urllib.parse.urljoin(url, response.headers['Location'])
    raise ValueError('Không đọc được link rút gọn. Hãy dùng link video đầy đủ.')


_target_locks = {}
_target_locks_guard = threading.Lock()


def target_lock(target):
    with _target_locks_guard:
        lk = _target_locks.get(target)
        if lk is None:
            lk = threading.Lock()
            _target_locks[target] = lk
        return lk


_baseline_lock = threading.Lock()
_baselines = {}
_real_stats = {}


def get_baseline(kind, target, is_video):
    """Mốc gốc dùng chung cho cả 2 web — chỉ đo 1 lần, 1 nguồn."""
    key = (kind, target)
    with _baseline_lock:
        if key in _baselines:
            return _baselines[key]
    val = fetch_tiktok_stats(target, kind, is_video, force=True)
    with _baseline_lock:
        _baselines.setdefault(key, val)
        return _baselines[key]


def update_real(kind, target, new_val, goc):
    """Cập nhật số thật (max theo thời gian) để tổng không bị cộng trùng."""
    if new_val is None:
        return None
    key = (kind, target)
    with _baseline_lock:
        cur = _real_stats.get(key)
        if cur is None or new_val > cur:
            _real_stats[key] = new_val
        sau = _real_stats[key] if goc is None else max(goc, _real_stats[key])
        if goc is None:
            return sau
        return sau - goc


def real_totals():
    """{(kind, target): delta thực} — mỗi video 1 dòng, không cộng đôi 2 web."""
    out = {}
    with _baseline_lock:
        for (kind, target), sau in _real_stats.items():
            goc = _baselines.get((kind, target))
            out[(kind, target)] = (sau - goc) if (goc is not None and sau is not None) else None
    return out

# ANSI colors
R = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
MAGENTA = "\033[95m"
BLUE = "\033[94m"
WHITE = "\033[97m"
GRAY = "\033[90m"

KIND_COLORS = {
    "followers": CYAN,
    "likes":     RED,
    "views":     BLUE,
    "shares":    GREEN,
    "favorites": YELLOW,
    "comments":  MAGENTA,
}

SITE_COLORS = {
    "tikfollowers": CYAN,
    "tikfames":     YELLOW,
}

_log_lock = threading.Lock()
_output_lock = threading.Lock()


def log(*parts):
    # Multiple worker threads share one output stream and log budget.
    with _output_lock:
        write_log(*parts)



_recent_logs = deque(maxlen=8)
_stats_lock = threading.Lock()
_stats_cache = {}
_last_tikwm = 0.0


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def animate_loading(msg, duration=0.7):
    frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    end_t = time.time() + duration
    i = 0
    while time.time() < end_t:
        sys.stdout.write(f"\r{CYAN}{frames[i % len(frames)]}{R} {msg}")
        sys.stdout.flush()
        time.sleep(0.07)
        i += 1
    sys.stdout.write(f"\r{GREEN}✓{R} {msg}\n")
    sys.stdout.flush()


def now_str():
    return datetime.now().strftime("%H:%M:%S")


def fmt_dur(sec):
    sec = max(0, int(sec))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_num(val):
    if val is None:
        return "-"
    return str(val)


def add_log(tag, msg, color=R):
    if not sys.stdout.isatty():
        log(':'.join(tag.split(':')[:2]), msg)
    with _log_lock:
        _recent_logs.append(f"{DIM}[{now_str()}]{R} {CYAN}[{tag}]{R} {color}{msg}{R}")


def parse_iso(value):
    if not value:
        return None
    try:
        s = value.replace("Z", "+00:00")
        s = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6], s)
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def extract_search_stat(s_data, kind, is_video):
    if not isinstance(s_data, dict):
        return None
    key = KIND_TO_SEARCH_STAT.get(kind)
    if not key:
        return None
    if is_video:
        val = (s_data.get("stats") or {}).get(key)
    else:
        val = s_data.get(key)
    try:
        return int(val) if val is not None else None
    except Exception:
        return None


def fetch_tiktok_stats(target, kind, is_video, force=False):
    """Lay so that tu TikTok qua tikwm (HTML TikTok gio la JS, khong co so).
    Gioi han 1 req/s + cache 2s + lock theo target de khong tu ban 429."""
    stat_field = KIND_TO_STAT_KEY.get(kind)
    if not stat_field:
        return None

    with target_lock(target):
        with _stats_lock:
            cached = _stats_cache.get((kind, target))
        if cached and not force and time.time() - cached[0] < 2.0:
            return cached[1]

        val = None
        global _last_tikwm
        for attempt in range(3):
            with _stats_lock:
                sleep_for = 1.15 - (time.time() - _last_tikwm)
            if sleep_for > 0:
                time.sleep(sleep_for)
            data = None
            try:
                if is_video:
                    api_url = "https://www.tikwm.com/api/?url=" + urllib.parse.quote(target, safe="")
                else:
                    api_url = "https://www.tikwm.com/api/user/info?unique_id=" + urllib.parse.quote(target, safe="")
                with http_session(proxy_config()) as http:
                    data = http.get(api_url, timeout=15, allow_redirects=False).json()
            except Exception:
                data = None
            with _stats_lock:
                _last_tikwm = time.time()
            if data and data.get("data"):
                try:
                    if is_video:
                        key_map = {
                            "likes": "digg_count",
                            "views": "play_count",
                            "shares": "share_count",
                            "favorites": "collect_count",
                            "comments": "comment_count",
                        }
                        v = data["data"].get(key_map.get(kind, ""))
                    else:
                        v = (data["data"].get("stats") or {}).get("followerCount")
                    if v is not None:
                        val = int(v)
                        break
                except Exception:
                    pass
            time.sleep(1.0 + attempt)

        with _stats_lock:
            _stats_cache[(kind, target)] = (time.time(), val)
        return val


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


def load_acc_list(path=DEFAULT_LIST_PATH):
    if not os.path.exists(path):
        return []
    users = []
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                u = clean_username(line)
                if u and u not in users:
                    users.append(u)
    return users


def jobs(config):
    if len(config['sites']) != 1:
        raise ValueError("Đặt AUTOTIK_SITE cho từng service, không chạy trùng hai website.")
    host = config['sites'][0]
    site = next(k for k, v in SITES.items() if v['name'] == host)
    kinds = os.getenv('AUTOTIK_KINDS','').strip()
    services = [f['kind'] for f in parse_feature_choices(kinds)] if kinds else config['services']
    services = ['follow' if k=='followers' else k for k in services]
    for service in dict.fromkeys(services):
        kind = 'followers' if service == 'follow' else service
        feature = next((f for f in FEATURES.values() if f['kind'] == kind), None)
        if not feature:
            raise ValueError("AUTOTIK_KINDS không hợp lệ")
        target = clean_video_link(config['video']) if feature['is_video'] else clean_username(config['username'])
        yield dict(key=host+'/'+service, service=service, target=target, site=site, feature=feature)


class VerificationRequired(Exception):
    pass


class Client:
    def __init__(self, job, proxy):
        self.job = job
        self.base = SITES[job['site']]['base']
        self.http = http_session(proxy)
        self.http.headers.update({'Accept':'application/json'})
        self.last_search_data = None
        self.status = 0

    def request(self, path, payload=None, headers=None):
        r = self.http.request('GET' if payload is None else 'POST', self.base+path,
                              json=payload, headers=headers, allow_redirects=False, timeout=(8, 30))
        self.status = r.status_code
        if r.status_code in (401,403) or r.headers.get('cf-mitigated') == 'challenge':
            raise VerificationRequired()
        if r.status_code == 429:
            delay = r.headers.get('Retry-After', '')
            return {'code':'cooldown', 'retry_in':max(900,int(delay)) if delay.isdigit() else 900}
        if 300 <= r.status_code < 400:
            raise VerificationRequired()
        if 'text/html' in r.headers.get('Content-Type','').lower():
            raise VerificationRequired()
        data = r.json()
        if not isinstance(data,dict):
            raise ValueError('Invalid response')
        if data.get('code') in ('human_check','captcha','verification_required'):
            raise VerificationRequired()
        if not r.ok and not data.get('code'):
            r.raise_for_status()
        if path == '/api/search' and r.ok:
            self.ticket = data.get('a74nk') or r.headers.get('x-a74nk') or data.get('search_id')
        return data

    def process(self):
        f, target = self.job['feature'], self.job['target']
        page = self.http.get(self.base + PAGE_PATHS[self.job['site']][f['kind']],
                             headers={'Accept':'text/html'}, allow_redirects=False, timeout=(8,25))
        if 300 <= page.status_code < 400 or page.status_code in (401,403) or page.headers.get('cf-mitigated') == 'challenge':
            raise VerificationRequired()
        if page.status_code == 429:
            return {'code':'cooldown','retry_in':900}
        if page.status_code != 200:
            return {'code':'page_unavailable'}
        mode = re.search(r'data-delivery="([a-z]+)"', page.text)
        if not mode and 'data-tool=' not in page.text:
            raise VerificationRequired()
        if mode and mode[1] != 'on':
            return {'code':'delivery_off'}
        self.ticket = None
        auth = self.request('/api/token?scope=tools')
        if not auth.get('token'):
            return auth if auth.get('code') else {'code':'unavailable'}
        headers = {'x-request-token':auth['token']}
        search = self.request('/api/search', {
            'input':target, 'type':'videoDetails' if f['is_video'] else 'getUserDetails',
            'tool':f['search_tool']}, headers)
        self.last_search_data = search
        if search.get('code') or not self.ticket:
            return search if search.get('code') else {'code':'no_ticket'}
        payload = {'type':f['process_type']}
        if f['is_video']:
            payload['aweme_id'] = extract_aweme_id(target)
        else:
            payload['username'] = target
        return self.request('/api/process',payload,{**headers,'x-a74nk':str(self.ticket)})


def delay_for(data):
    if data.get('code') == 'cooldown':
        until = parse_iso(data.get('retry_at'))
        delay = until-time.time() if until else float(data.get('retry_in') or 900)
    elif data.get('status') == 'success':
        until = parse_iso(data.get('next_at'))
        delay = until-time.time() if until else 900
    else:
        return 900
    return max(5, math.ceil(delay)+1) if math.isfinite(delay) else 900


def worker(client, rounds, once, stop_flag, stats, state_map, attempt):
    job = client.job
    site_key, target = job["site"], job["target"]
    kind, is_video = job["feature"]["kind"], job["feature"]["is_video"]
    short_target = target if len(target) <= 18 else target[:15] + "..."
    tag = f"{site_key}:{kind}:{short_target}"
    stat_key = f"{site_key}:{kind}:{target}"
    done = 0
    goc = None
    sau = None

    def set_state(status_txt, wait_until=0.0):
        thuc = (sau - goc) if (goc is not None and sau is not None) else None
        state_map[stat_key] = {
            "site": site_key,
            "kind": kind,
            "target": short_target,
            "full": target,
            "status": status_txt,
            "wait_until": wait_until,
            "total": stats.get(stat_key, 0),
            "goc": goc,
            "sau": sau,
            "thuc": thuc,
            "lan": done,
        }

    def refresh_real(force=True):
        """Doc so that tu TikTok (tikwm) — khong tin so server tra."""
        nonlocal sau, goc
        new_val = fetch_tiktok_stats(target, kind, is_video, force=force)
        if new_val is None:
            ls = getattr(client, "last_search_data", None)
            new_val = extract_search_stat(ls, kind, is_video)
        if new_val is None:
            return
        if goc is None:
            goc = new_val
            with _baseline_lock:
                _baselines.setdefault((kind, target), goc)
        if sau is None or new_val > sau:
            sau = new_val
        update_real(kind, target, new_val, goc)
        if not sys.stdout.isatty():
            log(site_key,kind,"· gốc",goc,"· hiện tại",sau,"· chênh lệch",sau-goc)

    set_state("Khoi tao...")
    goc = get_baseline(kind, target, is_video)
    if goc is not None:
        sau = goc
    set_state("San sang", 0.0)

    while not stop_flag.is_set():
        if rounds and done >= rounds:
            set_state("Hoan thanh", 0.0)
            add_log(tag, f"xong {done} lan, dung.", GREEN)
            break

        if done > 0:
            refresh_real(force=True)
            set_state("Dang gui...", 0.0)
        else:
            set_state("Dang gui...", 0.0)
        try:
            data = attempt(client)
            status = client.status
            if goc is None:
                goc = extract_search_stat(client.last_search_data,kind,is_video)
                if goc is not None:
                    with _baseline_lock:
                        _baselines[(kind,target)] = goc
        except VerificationRequired:
            set_state("Cần xác minh")
            add_log(tag, "Cần xác minh. Tạm dừng tác vụ đến khi khởi động lại.", YELLOW)
            return
        except (requests.RequestException, ValueError) as exc:
            drop = 60
            set_state("Lỗi kết nối", time.time()+drop)
            add_log(tag, type(exc).__name__, RED)
            if once or stop_flag.wait(drop):
                break
            continue
        code = data.get("code")

        # --- THANH CONG ---
        if data.get("status") == "success":
            d = data.get("delivery") or {}
            got = int(d.get("amount") or 0)
            done += 1
            stats[stat_key] = stats.get(stat_key, 0) + got
            nxt = parse_iso(data.get("next_at"))
            wait = max(5.0, (nxt - time.time()) if nxt else 15 * 60)
            set_state(f"OK +{got}", time.time() + wait + 1.5)
            add_log(tag, f"OK +{got} {kind}", GREEN)
            if once or (rounds and done >= rounds):
                if not stop_flag.wait(min(15.0, wait)):
                    refresh_real(force=True)
                    set_state(f"OK +{got}", time.time())
                break
            first_sleep = min(20.0, wait + 1.5)
            if stop_flag.wait(first_sleep):
                break
            refresh_real(force=True)
            set_state(f"OK +{got}", time.time() + max(0.0, wait + 1.5 - first_sleep))
            rem_sleep = (wait + 1.5) - first_sleep
            if rem_sleep > 0 and stop_flag.wait(rem_sleep):
                break
            continue

        # --- COOLDOWN: cho dung retry_at roi ban lai ---
        if code == "cooldown":
            retry_at = parse_iso(data.get("retry_at"))
            try:
                wait = (retry_at - time.time()) if retry_at else float(data.get("retry_in") or 60)
            except Exception:
                wait = 60.0
            wait = max(3.0, wait)
            set_state("Cooldown", time.time() + wait + 1.0)
            add_log(tag, f"cooldown, cho {fmt_dur(wait)} roi ban lai", YELLOW)
            if once:
                break
            if stop_flag.wait(wait + 1.0):
                break
            continue

        # --- 503/unavailable: backoff ---
        if code == "unavailable":
            wait = random.uniform(4.0, 9.0)
            set_state("Server ban - backoff", time.time() + wait)
            add_log(tag, "server 503/unavailable -> backoff roi thu lai", YELLOW)
            if once:
                break
            if stop_flag.wait(wait):
                break
            continue

        # --- tinh nang tam tat (saves...) ---
        if code == "delivery_off":
            page_st = check_delivery(site_key, kind, timeout=12)
            if page_st in ("off", "soon", "verification"):
                set_state("Tinh nang tat", 0.0)
                add_log(tag, f"web dang tat {kind} ({DELIVERY_TXT.get(page_st)}, delivery={page_st}) - dung luong nay", YELLOW)
                break
            wait = random.uniform(120.0, 180.0)
            set_state("Tinh nang tam tat", time.time() + wait)
            add_log(tag, f"tinh nang tam tat (delivery_off) - thu lai sau {int(wait)}s", YELLOW)
            if once:
                break
            if stop_flag.wait(wait):
                break
            continue

        # --- khong lay duoc ticket tu search ---
        if code == "no_ticket":
            wait = random.uniform(3.0, 6.0)
            set_state("Khong co ticket", time.time() + wait)
            add_log(tag, f"search khong tra ticket ({data.get('search_code')}) - thu lai", YELLOW)
            if once:
                break
            if stop_flag.wait(wait):
                break
            continue

        # --- web khong ho tro / khong ton tai tool ---
        if code == "bad_request":
            set_state("Khong ho tro", 0.0)
            add_log(tag, f"web khong ho tro {kind}", RED)
            break

        # --- khong tim thay video/acc ---
        if code in ("not_found", "profile_not_found", "invalid_username", "invalid_url", "invalid_parameter"):
            wait = random.uniform(6.0, 10.0)
            set_state("Khong thay du lieu", time.time() + wait)
            add_log(tag, f"khong tim thay {kind} - thu lai sau {int(wait)}s", RED)
            if once:
                break
            if stop_flag.wait(wait):
                break
            continue

        if status == 429 or code in ("rate_limited", "too_many_requests"):
            wait = 900
            set_state("Rate limit (429)", time.time() + wait)
            add_log(tag, f"bi gioi han (429), cho {int(wait)}s", YELLOW)
            if once:
                break
            if stop_flag.wait(wait):
                break
            continue

        if code == "daily_limit":
            set_state("Het luot hom nay", 0.0)
            add_log(tag, "server bao daily_limit - dung luong nay", RED)
            break

        # --- con lai ---
        wait = random.uniform(4.0, 7.0)
        set_state(f"Loi ({status})", time.time() + wait)
        add_log(tag, f"Phản hồi {status}", RED)
        if once:
            break
        if stop_flag.wait(wait):
            break




def print_banner():
    w = 78
    l1 = "  TIKTOK AUTO RUNNER  •  MULTI-FEATURE & MULTI-SITE"
    l2 = "  tikfollowers.com  +  tikfames.com  •  live stats"
    print(f"{CYAN}{BOLD}")
    print("  ╔" + "═" * w + "╗")
    print(f"  ║{WHITE}{l1:<{w}}{CYAN}║")
    print(f"  ║{GRAY}{l2:<{w}}{CYAN}║")
    print("  ╚" + "═" * w + "╝")
    print(f"{R}", end="")


def probe_sites():
    results = {}

    def _check(key):
        t0 = time.time()
        try:
            with http_session(proxy_config()) as http:
                response = http.get(SITES[key]["page"],timeout=5,allow_redirects=False)
                response.raise_for_status()
            ms = int((time.time() - t0) * 1000)
            results[key] = {"online": True, "ms": ms}
        except Exception:
            ms = int((time.time() - t0) * 1000)
            results[key] = {"online": False, "ms": ms}

    ths = [threading.Thread(target=_check, args=(k,), daemon=True) for k in SITES]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=6)
    return results


def check_delivery(site_key, kind, timeout=25):
    """Doc trang tool -> 'on' | 'off' | 'soon' | None (khong doc duoc trang)."""
    path = PAGE_PATHS.get(site_key, {}).get(kind)
    if not path:
        return None
    url = SITES[site_key]["base"] + path
    try:
        with http_session(proxy_config()) as http:
            r = http.get(url,timeout=timeout,allow_redirects=False)
            if r.status_code in (401,403) or r.headers.get('cf-mitigated') == 'challenge':
                return 'verification'
            html = r.text
    except Exception:
        return None
    m = re.search(r'data-delivery="([a-z]+)"', html)
    if m:
        return m.group(1)
    return "on" if "data-tool=" in html else None


def precheck_delivery(feats, sites, timeout=25):
    """Kiem tra song song trang cua tung (web, tinh nang)."""
    jobs = [(s, f["kind"]) for s in sites for f in feats]
    out = {}
    lock = threading.Lock()

    def _check(s_key, kind):
        st = check_delivery(s_key, kind, timeout=timeout)
        with lock:
            out[(s_key, kind)] = st

    ths = [threading.Thread(target=_check, args=(s, k), daemon=True) for s, k in jobs]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=timeout + 5)
    for s, k in jobs:
        out.setdefault((s, k), None)
    return out


def report_delivery(delivery):
    """In ro tinh nang nao web dang tat / chua mo. Tra ve set (web, kind) dung duoc."""
    usable = set()
    for (s_key, kind), st in sorted(delivery.items()):
        if st in ("off", "soon", "verification"):
            print(f"  {YELLOW}!{R} {s_key}:{kind} -> {DELIVERY_TXT.get(st, st)} - bo qua")
        elif st is None:
            print(f"  {GRAY}?{R} {s_key}:{kind} -> khong doc duoc trang, van thu chay")
            usable.add((s_key, kind))
        else:
            usable.add((s_key, kind))
    return usable



def parse_feature_choices(raw):
    choices = []
    for part in re.split(r"[\s,]+",raw.strip().lower() or "1"):
        if part == "all":
            return list(FEATURES.values())
        part = "followers" if part == "follow" else part
        feature = FEATURES.get(part) or next((f for f in FEATURES.values() if f["kind"]==part),None)
        if not feature:
            raise ValueError("Loại tác vụ không hợp lệ")
        if feature not in choices:
            choices.append(feature)
    return choices


def interactive_setup():
    clear_screen()
    print_banner()
    animate_loading("Dang kiem tra ket noi tikfollowers.com & tikfames.com...", 0.5)
    site_status = probe_sites()

    clear_screen()
    print_banner()
    tf_st = site_status.get("tikfollowers", {"online": False, "ms": 0})
    tm_st = site_status.get("tikfames", {"online": False, "ms": 0})

    tf_txt = f"ONLINE ({tf_st['ms']}ms)" if tf_st["online"] else "OFFLINE"
    tm_txt = f"ONLINE ({tm_st['ms']}ms)" if tm_st["online"] else "OFFLINE"
    tf_col = f"{GREEN}● {tf_txt:<16}{R}" if tf_st["online"] else f"{RED}● {tf_txt:<16}{R}"
    tm_col = f"{GREEN}● {tm_txt:<16}{R}" if tm_st["online"] else f"{RED}● {tm_txt:<16}{R}"

    print(f"  {CYAN}┌────────────────────────────────┬────────────────────────────────┐{R}")
    print(f"  {CYAN}│{R} {BOLD}tikfollowers:{R} {tf_col}{CYAN}│{R} {BOLD}tikfames:{R}     {tm_col}{CYAN}│{R}")
    print(f"  {CYAN}├─────┬──────────────┬───────────┴──┬──────────────┬──────────────┤{R}")
    print(f"  {CYAN}│{R} {BOLD}{'#':<3}{R} {CYAN}│{R} {BOLD}{'TINH NANG':<12}{R} {CYAN}│{R} {BOLD}{'LOAI':<12}{R} {CYAN}│{R} {BOLD}{'TIKFOLLOWERS':<12}{R} {CYAN}│{R} {BOLD}{'TIKFAMES':<12}{R} {CYAN}│{R}")
    print(f"  {CYAN}├─────┼──────────────┼──────────────┼──────────────┼──────────────┤{R}")

    tf_cell = f"{GREEN}● ON        {R}" if tf_st["online"] else f"{RED}● OFF       {R}"
    tm_cell = f"{GREEN}● ON        {R}" if tm_st["online"] else f"{RED}● OFF       {R}"

    for k, v in FEATURES.items():
        loai_txt = "Link Video" if v["is_video"] else "ID Acc"
        loai_cell = f"{MAGENTA}{loai_txt:<12}{R}" if v["is_video"] else f"{CYAN}{loai_txt:<12}{R}"
        print(f"  {CYAN}│{R} {BOLD}[{k}]{R} {CYAN}│{R} {v['label']:<12} {CYAN}│{R} {loai_cell} {CYAN}│{R} {tf_cell} {CYAN}│{R} {tm_cell} {CYAN}│{R}")

    print(f"  {CYAN}└─────┴──────────────┴──────────────┴──────────────┴──────────────┘{R}")
    dl = precheck_delivery(list(FEATURES.values()), list(SITES.keys()), timeout=15)
    off_items = [(s, f["label"], dl.get((s, f["kind"]))) for s in SITES for f in FEATURES.values()
                 if dl.get((s, f["kind"])) in ("off", "soon")]
    if off_items:
        for s, label, st in off_items:
            print(f"  {YELLOW}! {s}: {label} -> {DELIVERY_TXT.get(st, st)}{R}")
    f_choice = input(f"  {BOLD}► Chon tinh nang (vd: 1,2,3 hoac all) [1]: {R}").strip() or "1"
    feats = parse_feature_choices(f_choice)
    animate_loading("Da chon: " + ", ".join(f["label"] for f in feats), 0.4)

    need_acc = any(not f["is_video"] for f in feats)
    need_video = any(f["is_video"] for f in feats)

    acc_targets = []
    video_targets = []

    clear_screen()
    print_banner()
    if need_acc:
        print(f"  {BOLD}{WHITE}CHON CHE DO TAI KHOAN (FOLLOWERS):{R}")
        print(f"    {CYAN}[1]{R} 1 acc (nhap truc tiep)")
        print(f"    {CYAN}[2]{R} Nhieu acc (doc tu {DEFAULT_LIST_PATH})")
        m_choice = input(f"  {BOLD}► Nhap lua chon (1/2) [1]: {R}").strip() or "1"
        if m_choice == "2":
            animate_loading(f"Dang doc {DEFAULT_LIST_PATH}...", 0.6)
            acc_targets = load_acc_list(DEFAULT_LIST_PATH)
            if not acc_targets:
                print(f"  {RED}Khong doc duoc ID nao tu {DEFAULT_LIST_PATH}{R}")
                sys.exit(1)
            print(f"  {GREEN}Da nap {len(acc_targets)} acc.{R}")
            time.sleep(0.5)
        else:
            raw = input(f"  {BOLD}► Nhap ID/username TikTok: {R}").strip()
            u = clean_username(raw)
            if u:
                acc_targets = [u]

    if need_video:
        v_names = ", ".join(f["kind"].upper() for f in feats if f["is_video"])
        print(f"\n  {BOLD}{WHITE}NHAP LINK VIDEO ({v_names}):{R}")
        raw = input(f"  {BOLD}► Dan link video (nhieu link cach nhau bang dau phay): {R}").strip()
        video_targets = [clean_video_link(x) for x in raw.split(",") if clean_video_link(x)]

    if (need_acc and not acc_targets) or (need_video and not video_targets):
        print(f"  {RED}Khong co muc tieu hop le. Thoat.{R}")
        sys.exit(1)

    clear_screen()
    print_banner()
    print(f"  {BOLD}{WHITE}CHON WEB CHAY:{R}")
    print(f"    {CYAN}[1]{R} Song song ca 2 web (tikfollowers.com + tikfames.com)")
    print(f"    {CYAN}[2]{R} Chi tikfollowers.com")
    print(f"    {CYAN}[3]{R} Chi tikfames.com")
    s_choice = input(f"  {BOLD}► Nhap lua chon (1-3) [1]: {R}").strip() or "1"
    if s_choice == "2":
        sites = ["tikfollowers"]
    elif s_choice == "3":
        sites = ["tikfames"]
    else:
        sites = ["tikfollowers", "tikfames"]

    r_raw = input(f"  {BOLD}► So vong lap toi da (0 = chay lien tuc) [0]: {R}").strip()
    rounds = int(r_raw) if r_raw.isdigit() else 0

    clear_screen()
    animate_loading("Dang khoi tao cac luong chay song song...", 0.8)
    return feats, acc_targets, video_targets, sites, rounds, False


_start_time = time.time()


def make_bar(rem, total=900, width=8):
    if rem <= 0:
        return f"{GREEN}{'█' * width}{R}"
    ratio = max(0.0, min(1.0, 1.0 - (rem / total)))
    filled = int(ratio * width)
    return f"{MAGENTA}{'█' * filled}{DIM}{'░' * (width - filled)}{R}"


def render_dashboard(feats_label, stats, state_map):
    clear_screen()
    print_banner()
    elapsed = fmt_dur(time.time() - _start_time)
    # Tong "da gui" = so server tra ve (co the lech) ; Tong "thuc" = chenh so that tu TikTok,
    # moi video 1 dong -> 2 web cung buff 1 video khong bi cong doi.
    total_got = sum(stats.values())
    real_map = {}
    for info in state_map.values():
        key = (info["kind"], info.get("full") or info["target"])
        if info.get("thuc") is not None:
            real_map[key] = max(real_map.get(key, 0), info["thuc"])
    total_real = sum(v for v in real_map.values() if v and v > 0)
    b = GRAY
    now = time.time()

    grouped = {}
    for _, info in list(state_map.items()):
        full = info.get("full") or info["target"]
        gkey = (info["kind"], full)
        g = grouped.setdefault(gkey, {
            "tgt": info["target"][:16],
            "kind": info["kind"],
            "goc": info.get("goc"),
            "sau": info.get("sau"),
            "lan": 0,
            "cd_tf": None,
            "cd_tm": None,
        })
        if g["goc"] is None and info.get("goc") is not None:
            g["goc"] = info.get("goc")
        if info.get("sau") is not None:
            g["sau"] = info["sau"] if g["sau"] is None else max(g["sau"], info["sau"])
        g["lan"] += int(info.get("lan") or 0)
        rem = info["wait_until"] - now
        if info["site"] == "tikfollowers":
            g["cd_tf"] = rem
        elif info["site"] == "tikfames":
            g["cd_tm"] = rem

    rows = []
    for g in grouped.values():
        def _fmt_cd(r_val):
            if r_val is None:
                return "-"
            return fmt_dur(r_val) if r_val > 0 else "READY"
        goc_v, sau_v = g["goc"], g["sau"]
        thuc_v = (sau_v - goc_v) if (goc_v is not None and sau_v is not None) else None
        thuc_s = f"+{thuc_v}" if thuc_v is not None else "-"
        rows.append({
            "tgt": g["tgt"],
            "kind": g["kind"],
            "goc": fmt_num(goc_v),
            "sau": fmt_num(sau_v),
            "thuc": thuc_s,
            "thuc_v": thuc_v,
            "lan": str(g["lan"]),
            "cd_tf": _fmt_cd(g["cd_tf"]),
            "rem_tf": g["cd_tf"],
            "cd_tm": _fmt_cd(g["cd_tm"]),
            "rem_tm": g["cd_tm"],
        })

    w_tgt  = max([16] + [len(r["tgt"]) for r in rows])
    w_kind = max([9] + [len(r["kind"]) for r in rows])
    w_goc  = max([5] + [len(r["goc"]) for r in rows])
    w_sau  = max([5] + [len(r["sau"]) for r in rows])
    w_thuc = max([4] + [len(r["thuc"]) for r in rows])
    w_lan  = max([3] + [len(r["lan"]) for r in rows])
    w_tf   = max([6] + [len(r["cd_tf"]) for r in rows])
    w_tm   = max([6] + [len(r["cd_tm"]) for r in rows])

    widths = [w_tgt, w_kind, w_goc, w_sau, w_thuc, w_lan, w_tf, w_tm]
    inner_w = sum(w + 2 for w in widths) + (len(widths) - 1)

    top_text = f" ● {feats_label}   Thuc: +{total_real}   Da gui: +{total_got}   Thoi gian: {elapsed}"
    pad_top = max(0, inner_w - len(top_text))

    top_border = "┌" + "─" * inner_w + "┐"
    mid_border = "├" + "┬".join("─" * (w + 2) for w in widths) + "┤"
    sep_border = "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"
    bot_border = "└" + "┴".join("─" * (w + 2) for w in widths) + "┘"

    print(f"  {b}{top_border}{R}")
    print(f"  {b}│{R} {GREEN}{BOLD}●{R} {WHITE}{BOLD}{feats_label}{R}   {GRAY}Thuc:{R} {GREEN}{BOLD}+{total_real}{R}   {GRAY}Da gui:{R} {YELLOW}{BOLD}+{total_got}{R}   {GRAY}Thoi gian:{R} {CYAN}{elapsed}{R}{' ' * pad_top}{b}│{R}")
    print(f"  {b}{mid_border}{R}")
    print(
        f"  {b}│{R} {WHITE}{BOLD}{'MUC TIEU':<{w_tgt}}{R} {b}│{R} {WHITE}{BOLD}{'LOAI':<{w_kind}}{R} "
        f"{b}│{R} {WHITE}{BOLD}{'GOC':<{w_goc}}{R} {b}│{R} {WHITE}{BOLD}{'SAU':<{w_sau}}{R} {b}│{R} {WHITE}{BOLD}{'THUC':<{w_thuc}}{R} "
        f"{b}│{R} {WHITE}{BOLD}{'LAN':<{w_lan}}{R} {b}│{R} {CYAN}{BOLD}{'CD TF':<{w_tf}}{R} {b}│{R} {YELLOW}{BOLD}{'CD TM':<{w_tm}}{R} {b}│{R}"
    )
    print(f"  {b}{sep_border}{R}")

    for r in rows:
        tf_col = f"{GRAY}{r['cd_tf']:<{w_tf}}{R}" if r["rem_tf"] is None else (f"{YELLOW}{r['cd_tf']:<{w_tf}}{R}" if r["rem_tf"] > 0 else f"{GREEN}{BOLD}{r['cd_tf']:<{w_tf}}{R}")
        tm_col = f"{GRAY}{r['cd_tm']:<{w_tm}}{R}" if r["rem_tm"] is None else (f"{YELLOW}{r['cd_tm']:<{w_tm}}{R}" if r["rem_tm"] > 0 else f"{GREEN}{BOLD}{r['cd_tm']:<{w_tm}}{R}")
        k_col = KIND_COLORS.get(r["kind"], WHITE)
        thuc_col = f"{GREEN}{BOLD}{r['thuc']:<{w_thuc}}{R}" if (r["thuc_v"] is not None and r["thuc_v"] > 0) else f"{GRAY}{r['thuc']:<{w_thuc}}{R}"
        print(
            f"  {b}│{R} {WHITE}{BOLD}{r['tgt']:<{w_tgt}}{R} {b}│{R} {k_col}{r['kind']:<{w_kind}}{R} "
            f"{b}│{R} {GRAY}{r['goc']:<{w_goc}}{R} {b}│{R} {WHITE}{BOLD}{r['sau']:<{w_sau}}{R} {b}│{R} {thuc_col} "
            f"{b}│{R} {CYAN}{r['lan']:<{w_lan}}{R} {b}│{R} {tf_col} {b}│{R} {tm_col} {b}│{R}"
        )

    print(f"  {b}{bot_border}{R}")
    print(f"  {WHITE}{BOLD}NHAT KY{R} {GRAY}(Ctrl+C de dung){R}")
    with _log_lock:
        for line in _recent_logs:
            print(f"  {CYAN}›{R} {line}")



def make_queue(features, accounts, videos, sites):
    queue = []
    accounts = list(dict.fromkeys(clean_username(a) for a in accounts if a.strip()))
    videos = list(dict.fromkeys(resolve_short_url(v) for v in videos if v.strip()))
    for feature in features:
        service = 'follow' if feature['kind'] == 'followers' else feature['kind']
        for target in videos if feature['is_video'] else accounts:
            if not feature['is_video'] and not re.fullmatch(r'[A-Za-z0-9_.]{1,24}',target):
                raise ValueError('Tên tài khoản không hợp lệ')
            for site in sites:
                key = SITES[site]['name']+'/'+service
                queue.append(dict(key=key, service=service, site=site, feature=feature, target=target))
    if not queue:
        raise ValueError('Thiếu tài khoản hoặc link video cho các tác vụ đã chọn')
    return queue


def options(argv=None):
    parser = argparse.ArgumentParser(description='TikTok Auto Runner')
    parser.add_argument('targets',nargs='*')
    parser.add_argument('--site',choices=['both',*SITES],default='both')
    parser.add_argument('--kind',default='followers')
    parser.add_argument('--list',action='store_true')
    parser.add_argument('--rounds',type=int,default=0)
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--test',action='store_true',help='Kiểm tra cấu hình ngoại tuyến')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--interactive',action='store_true')
    mode.add_argument('--server',action='store_true')
    args = parser.parse_args(argv)
    if args.server and not os.getenv('AUTOTIK_SITE'):
        parser.error('--server yêu cầu AUTOTIK_SITE')
    if args.rounds < 0:
        parser.error('--rounds phải từ 0 trở lên')
    if args.test or args.server or (not args.interactive and not args.targets and not args.list
                                   and (os.getenv('AUTOTIK_SITE') or not sys.stdin.isatty())):
        cfg = load_config()
        queue = list(jobs(cfg))
        if not args.test and (args.list or args.targets):
            accounts = load_acc_list(DEFAULT_LIST_PATH) if args.list else []
            videos = []
            for value in args.targets:
                (videos if 'tiktok.com/' in value.lower() else accounts).append(value)
            queue = make_queue([job['feature'] for job in queue],accounts,videos,[queue[0]['site']])
        log('tik.py · Website:',cfg['sites'][0], '·',len(queue),'tác vụ',
            ','.join(j['service'] for j in queue))
        return args,queue,True
    if args.interactive or not (args.targets or args.list):
        features, accounts, videos, sites, args.rounds, args.once = interactive_setup()
    else:
        features = parse_feature_choices(args.kind)
        accounts = load_acc_list(DEFAULT_LIST_PATH) if args.list else []
        videos = []
        for target in args.targets:
            (videos if 'tiktok.com/' in target.lower() else accounts).append(target)
        sites = list(SITES) if args.site == 'both' else [args.site]
    return args,make_queue(features,accounts,videos,sites),False


class JobClock:
    """Serialize local state on the event loop. Workers only block their own thread."""
    def __init__(self, folder, schedule):
        self.loop = asyncio.get_running_loop()
        self.schedule = schedule
        self.path = folder/'tik-due.json' if folder else None
        self.due = json.loads(self.path.read_text()) if self.path and self.path.exists() else {}

    def sync(self, coro):
        return asyncio.run_coroutine_threadsafe(coro,self.loop).result()

    def persist(self, slot, wait):
        self.due[slot] = time.time()+wait
        if self.path:
            save(self.path,self.due)

    async def reserve(self,job,slot):
        left = self.due.get(slot,0)-time.time()
        if left>0:
            return math.ceil(left),None
        lease = None
        if self.schedule:
            wait,lease = await self.schedule.reserve(job,900)
            if wait:
                return wait,None
        self.persist(slot,900)
        return 0,lease

    async def finish(self,slot,lease,wait):
        self.persist(slot,wait)
        if self.schedule:
            await self.schedule.cooldown(lease,wait)

    def attempt(self,client):
        job = client.job
        slot = job['key']+'/'+hashlib.sha256(job['target'].encode()).hexdigest()
        delay,lease = self.sync(self.reserve(job,slot))
        if delay:
            return {'code':'cooldown','retry_in':delay}
        result = client.process()
        wait = delay_for(result)
        self.sync(self.finish(slot,lease,wait))
        return result


async def run(queue, proxy, schedule, folder, once, rounds=0, dashboard=False):
    stop = threading.Event()
    loop = asyncio.get_running_loop()
    pulse = Heartbeat(log) if folder and os.getenv('AUTOTIK_HEARTBEAT')=='1' else None
    stats, states = {}, {}
    clock = JobClock(folder,schedule)
    label = '+'.join(dict.fromkeys(j['feature']['kind'].upper() for j in queue))[:26]
    def execute(job):
        client = Client(job,proxy)
        try:
            worker(client, rounds, once, stop, stats, states, clock.attempt)
        finally:
            client.http.close()

    async def watch():
        while not stop.is_set():
            if pulse:
                pulse.tick()
            if folder and (folder/'STOP').exists():
                stop.set()
            if dashboard and states:
                render_dashboard(label,stats.copy(),states.copy())
            await asyncio.sleep(1)

    def available():
        features = {job['feature']['kind']:job['feature'] for job in queue}
        sites = list(dict.fromkeys(job['site'] for job in queue))
        return report_delivery(precheck_delivery(list(features.values()),sites))

    for sig in (signal.SIGTERM,signal.SIGINT):
        if sys.platform != "win32":
            loop.add_signal_handler(sig,stop.set)
    watcher = asyncio.create_task(watch())
    tasks = []
    try:
        usable = await asyncio.to_thread(available)
        for job in queue:
            if stop.is_set():
                break
            if (job['site'],job['feature']['kind']) in usable:
                tasks.append(asyncio.create_task(asyncio.to_thread(execute,job)))
                await asyncio.sleep(random.uniform(.3,.8))
        if not tasks:
            log('Không có tác vụ sẵn sàng.')
        while not stop.is_set():
            if watcher.done():
                watcher.result()
            for task in tasks:
                if task.done():
                    task.result()
            if all(t.done() for t in tasks):
                if not folder or once or rounds:
                    break
                log('Các tác vụ đã dừng. Kiểm tra trạng thái website và yêu cầu xác minh trước khi khởi động lại.')
                while not stop.is_set():
                    await asyncio.sleep(1)
                break
            await asyncio.sleep(.5)
    finally:
        stop.set()
        await asyncio.gather(*tasks,return_exceptions=True)
        watcher.cancel()
        await asyncio.gather(watcher,return_exceptions=True)
        if pulse:
            pulse.close()
        for sig in (signal.SIGTERM,signal.SIGINT):
            if sys.platform != "win32":
                loop.remove_signal_handler(sig)
    if dashboard:
        render_dashboard(label, stats, states)
    log('TỔNG KẾT · tăng thực tế',sum(max(0,n or 0) for n in real_totals().values()),
        '· website báo gửi',sum(stats.values()))
    return states


async def main():
    args,queue,server = options()
    proxy = proxy_config()
    if args.test:
        return
    if not server:
        await run(queue,proxy,None,None,args.once,args.rounds,True)
        return
    folder = ROOT/'data'
    folder.mkdir(exist_ok=True)
    with single_runner(folder):
        (folder/'STOP').unlink(missing_ok=True)
        async with connect(os.getenv('AUTOTIK_REDIS_URL')) as schedule:
            await run(queue,proxy,schedule,folder,args.once,args.rounds,sys.stdout.isatty())


if __name__=='__main__':
    try:
        asyncio.run(main())
    except (ValueError,RuntimeError) as exc:
        raise SystemExit(str(exc))
