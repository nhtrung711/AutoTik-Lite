"""Northflank adaptation of tik.py. One website per service, no interactive prompts."""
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
from main import ROOT, load_config, log, proxy_config, save, single_runner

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
AWEME_ID_RE = re.compile(r"/(?:video|photo)/(\d{6,})")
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


def parse_iso(value):
    if not value:
        return None
    try:
        s = value.replace("Z", "+00:00")
        s = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6], s)
        return datetime.fromisoformat(s).timestamp()
    except Exception:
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



def jobs(config):
    if len(config['sites']) != 1:
        raise ValueError("Đặt AUTOTIK_SITE cho từng service, không chạy trùng hai website.")
    host = config['sites'][0]
    site = next(k for k, v in SITES.items() if v['name'] == host)
    kinds = os.getenv('AUTOTIK_KINDS','').strip()
    services = config['services'] if not kinds else [k.strip().lower() for k in kinds.split(',')]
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
        self.http = requests.Session()
        self.http.trust_env = False
        if proxy:
            url = proxy['server']
            if 'username' in proxy:
                auth = ':'.join(quote(proxy[k], safe='') for k in ('username','password'))
                url = url.replace('://', '://'+auth+'@', 1)
            self.http.proxies['https'] = url
        self.http.headers.update({'Accept':'application/json', 'User-Agent':'AutoTik-Lite/1.0'})

    def request(self, path, payload=None, headers=None):
        r = self.http.request('GET' if payload is None else 'POST', self.base+path,
                              json=payload, headers=headers, allow_redirects=False, timeout=(8, 30))
        if r.status_code in (401,403) or r.headers.get('cf-mitigated') == 'challenge':
            raise VerificationRequired()
        if r.status_code == 429:
            delay = r.headers.get('Retry-After', '')
            return {'code':'cooldown', 'retry_in':max(900,int(delay)) if delay.isdigit() else 900}
        if 300 <= r.status_code < 400:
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
        if page.status_code in (401,403) or page.headers.get('cf-mitigated') == 'challenge':
            raise VerificationRequired()
        if page.status_code != 200:
            return {'code':'page_unavailable'}
        mode = re.search(r'data-delivery="([a-z]+)"', page.text)
        if not mode or mode[1] != 'on':
            return {'code':'delivery_off'}
        self.ticket = None
        auth = self.request('/api/token?scope=tools')
        if not auth.get('token'):
            return auth
        headers = {'x-request-token':auth['token']}
        search = self.request('/api/search', {
            'input':target, 'type':'videoDetails' if f['is_video'] else 'getUserDetails',
            'tool':f['search_tool']}, headers)
        if search.get('code') or not self.ticket:
            return search if search.get('code') else {'code':'missing_ticket'}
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


async def run(queue, proxy, schedule, folder, once):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig,stop.set)
    pulse = Heartbeat(log) if os.getenv('AUTOTIK_HEARTBEAT')=='1' else None
    path = folder/'tik-due.json'
    due = json.loads(path.read_text()) if path.exists() else {}
    blocked = set()
    clients = [Client(job,proxy) for job in queue]
    async def monitor():
        while True:
            if pulse:
                pulse.tick()
            if (folder/'STOP').exists():
                stop.set()
            await asyncio.sleep(5)
    watcher = asyncio.create_task(monitor())
    try:
        while not stop.is_set():
            for client in clients:
                job = client.job
                key = job['key']
                slot = key+'/'+hashlib.sha256(job['target'].encode()).hexdigest()
                if stop.is_set() or key in blocked or due.get(slot,0)>time.time():
                    continue
                if schedule:
                    wait, lease = await schedule.reserve(job, 900)
                    if wait:
                        due[slot] = time.time()+wait
                        continue
                # Persist a conservative delay before sending, including during restarts.
                due[slot] = time.time()+900
                save(path,due)
                try:
                    data = await asyncio.to_thread(client.process)
                    wait = delay_for(data)
                    result = data.get('code') or data.get('status','unknown')
                    log(key, str(result)[:48], '· chờ',wait,'giây')
                except VerificationRequired:
                    blocked.add(key)
                    log(key, 'Cần xác minh. Tạm dừng tác vụ đến khi khởi động lại.')
                    continue
                except (requests.RequestException, ValueError, TypeError, OverflowError) as exc:
                    log(key, type(exc).__name__, '· chờ 900 giây')
                    wait = 900
                due[slot] = time.time()+wait
                save(path,due)
                if schedule:
                    await schedule.cooldown(lease,wait)
            if once:
                break
            try:
                await asyncio.wait_for(stop.wait(),5)
            except asyncio.TimeoutError:
                pass
    finally:
        watcher.cancel()
        await asyncio.gather(watcher,return_exceptions=True)
        for client in clients:
            client.http.close()
        if pulse:
            pulse.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--test', action='store_true',help='Validate configuration offline')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    config = load_config()
    queue = list(jobs(config))
    proxy = proxy_config()
    log('tik.py · Website:',config['sites'][0],'·',len(queue),'tác vụ',','.join(j['service'] for j in queue))
    if args.test:
        return
    folder = ROOT/'data'
    folder.mkdir(exist_ok=True)
    with single_runner(folder):
        (folder/'STOP').unlink(missing_ok=True)
        async with connect(os.getenv('AUTOTIK_REDIS_URL')) as schedule:
            await run(queue,proxy,schedule,folder,args.once)


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc))
