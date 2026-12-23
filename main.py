"""AutoTik Lite. Python 3.10+, Playwright. Không cần tiện ích trình duyệt."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from datetime import datetime
from contextlib import contextmanager

from playwright.sync_api import sync_playwright, Error as BrowserError

ROOT = Path(__file__).resolve().parent
SITES = ("tikfollowers.com", "tikfames.com")
PATHS = {
    "follow": ("free-tiktok-followers", "free-tiktok-fans"),
    "likes": ("free-tiktok-like", "free-tiktok-likes"),
    "views": ("free-tiktok-video-views", "free-tiktok-video-views"),
}
PAUSE = 5
LIMIT = 240

def log(*items):
    print(datetime.now().strftime("%H:%M:%S"), *items, flush=True)

def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

@contextmanager
def single_runner(folder):
    # Khoá theo thư mục dữ liệu, tự nhả khi tiến trình thoát.
    with (folder / "run.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Đã có bản khác chạy hoặc không khóa được thư mục data.") from exc
        yield

def load_config():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    if not re.fullmatch(r"(?=.{1,24}$)(?=.*[a-z0-9_])[a-z0-9_.]*[a-z0-9_]", cfg["username"]):
        raise ValueError("Kiểm tra username, viết thường và bỏ dấu @.")
    if not re.fullmatch(r"https://www\.tiktok\.com/@[a-zA-Z0-9_.]{1,24}/video/[0-9]{15,22}",cfg["video"]):
        raise ValueError("Cần link video TikTok đầy đủ, không kèm tham số.")
    if cfg["max_pages"] not in (1, 2) or cfg["browser"] not in ("chromium", "msedge"):
        raise ValueError("max_pages là 1 hoặc 2. browser là chromium hoặc msedge.")
    if not cfg["services"] or not cfg["sites"] or not set(cfg["services"]) <= PATHS.keys() or not set(cfg["sites"]) <= set(SITES):
        raise ValueError("Kiểm tra services và sites trong config.json.")
    # Mỗi tiến trình có thể chỉ chạy một trong các website đã bật.
    site = os.getenv("AUTOTIK_SITE")
    if site is not None:
        site = site.strip().lower()
        if site not in cfg["sites"]:
            raise ValueError("AUTOTIK_SITE phải là một tên miền đã bật trong config.json: "
                             + ", ".join(cfg["sites"]))
        cfg["sites"] = [site]
    return cfg

# Chèn bộ đọc trong phạm vi của userscript, không gửi dữ liệu tới máy chủ khác.
BRIDGE = """
    Object.defineProperty(window,'__autotikLiteRead',{value: (saveNow) => {
        if(saveNow){accountTime();flush();}
        const wait = currentStatus.match(/^Chờ lượt tiếp theo · ([0-9]+):([0-9]{2})$/);
        return {step:stepNode.textContent,metric:metricNode.textContent,
            info:currentStatus, alert:errorNode.textContent,
            seconds: wait && !idle() ? Number(wait[1])*60+Number(wait[2]) : null,
            paused: idle(),ok:report.total.ok,errors:report.total.errors,
            last:report.total.last,history:saveNow?report.events.slice(-100):null};
    }});
"""
def source(service, cfg):
    src = (ROOT/"scripts"/(service+".js")).read_text(encoding="utf-8-sig")
    marker = "    if (document.body) start();"
    if src.count(marker)!=1:
        raise ValueError("Phiên bản script chưa tương thích: "+service)
    if service == "follow":
        old, new = "validName(prefs.user) ? prefs.user : DEFAULT_USER", json.dumps(cfg["username"])
    else:
        old, new = "parseVideo(prefs.video) || parseVideo(DEFAULT_VIDEO)", "parseVideo("+json.dumps(cfg["video"])+")"
    if src.count(old)!=1:
        raise ValueError("Không tìm thấy cấu hình trong "+service)
    return src.replace(old,new).replace(marker,BRIDGE+marker)

def jobs(cfg):
    result=[]
    for service in PATHS:
        if service not in cfg["services"]:
            continue
        js=source(service,cfg)
        target=cfg["username" if service=="follow" else "video"]
        for i,host in enumerate(SITES):
            if host not in cfg["sites"]:
                continue
            path="/"+PATHS[service][i]
            url="https://"+host+path
            # Kiểm tra lại trong chính document trước khi thực thi, cả sau chuyển hướng.
            run="""() => {
                if (location.origin !== %s || location.pathname.replace(/[/]$/, '') !== %s ||
                    document.readyState === 'loading' || !document.body) return null;
                if (!window.__autotikLiteRead) {
                    %s
                }
                return window.__autotikLiteRead?.(false);
            }""" % (json.dumps("https://"+host),json.dumps(path),js)
            result.append(dict(key=host+"/"+service,host=host,service=service,target=target,url=url,run=run))
    return result

def eligible(queue, data, busy, maximum, now):
    choices=[]
    for job in queue:
        key=job["key"]
        entry=data[key]
        if job["host"] not in busy and entry["due"]<=now and not entry.get("paused"):
            choices.append(job)
    choices.sort(key=lambda job:data[job["key"]]["due"])
    chosen=[]
    used=set(busy)
    for job in choices:
        if len(used)>=maximum:
            break
        if job["host"] not in used:
            used.add(job["host"])
            chosen.append(job)
    return chosen

def launch(pw, cfg, folder, show=False, test=False):
    opts = {"headless": not show, "accept_downloads":False, "service_workers":"block",
            "viewport":{"width":1280,"height":800}, "locale":"en-US", "timezone_id":"Asia/Ho_Chi_Minh"}
    if cfg["browser"]=="msedge":
        opts["channel"]="msedge"
    if test:
        opts["offline"]=True
    ctx=pw.chromium.launch_persistent_context(str(folder/"browser"), **opts)
    if test:
        test_urls={j["url"] for j in jobs(cfg)}
        def mock(route):
            req=route.request
            if req.resource_type=="document" and req.url in test_urls:
                route.fulfill(status=200,content_type="text/html; charset=utf-8",body="<html><body><main>Give it a few minutes. Your next free turn in 12:54</main></body></html>")
            else:
                route.abort()
        ctx.route("**/*",mock)
    return ctx

def read(page, job):
    # Tránh truyền lại toàn bộ mã JS mỗi khi đọc tiến trình.
    state = page.evaluate("() => window.__autotikLiteRead?.(false)")
    if state is None:
        state = page.evaluate(job["run"])
    return state

def check_location(page,job):
    if page.url.rstrip("/").split("?")[0].split("#")[0].rstrip("/")!=job["url"]:
        raise RuntimeError("Trang chuyển hướng ngoài địa chỉ đã chọn")

def run(pw,cfg,folder,show=False,test=False):
    queue=jobs(cfg)
    log("Website:", ", ".join(cfg["sites"]), "·", len(queue), "tác vụ")
    state_file=folder/"status.json"
    data=json.loads(state_file.read_text(encoding="utf8")) if state_file.exists() else {}
    for j in queue:
        entry=data.get(j["key"],{})
        if entry.get("target")!=j["target"]:
            data[j["key"]]={"target":j["target"],"due":0,"step":"Đợi chạy"}
        else:
            entry.pop("paused",None)
    busy={}
    ctx=None
    peak=0
    def finish(host,reason,delay,paused=False):
        item=busy.pop(host)
        job,page=item["job"],item["page"]
        entry=data[job["key"]]
        try:
            if not page.is_closed():
                snap=page.evaluate("() => window.__autotikLiteRead?.(true)")
                if snap:
                    entry["ok"]=snap["ok"]
                    save(folder/(host+"-"+job["service"]+".json"),snap)
        except BrowserError:
            pass
        entry.update(step=reason,due=time.time()+delay,paused=paused)
        entry["next"]=datetime.fromtimestamp(entry["due"]).isoformat(timespec="seconds") if not paused else None
        save(state_file,data)
        log(job["key"],reason,("· "+str(delay)+"s" if not paused else ""))
        if not page.is_closed():
            try:
                page.goto("about:blank",wait_until="commit",timeout=5000)
            except BrowserError:
                page.close()
    try:
        while True:
            if (folder/"STOP").exists():
                (folder/"STOP").unlink()
                break
            for job in eligible(queue,data,busy,cfg["max_pages"],time.time()):
                if ctx is None:
                    ctx=launch(pw,cfg,folder,show,test)
                page=next((p for p in ctx.pages if not any(p==v["page"] for v in busy.values())),None)
                if page is None:
                    page=ctx.new_page()
                page.set_default_timeout(12000)
                host=job["host"]
                busy[host]={"job":job,"page":page,"since":time.monotonic(),"wait":None,"last":"","last_log":0}
                peak=max(peak,len(busy))
                log(job["key"],"· Mở trang")
                try:
                    page.goto(job["url"],wait_until="commit",timeout=25000)
                except BrowserError:
                    if test: raise
                    finish(host,"Không tải được trang",120)
            for host,item in list(busy.items()):
                job,page=item["job"],item["page"]
                now=time.monotonic()
                if page.is_closed() or now-item["since"]> (22 if test else LIMIT):
                    if test: raise AssertionError("Hết giờ kiểm tra "+job["key"])
                    finish(host,"Trang đóng hoặc quá thời gian xử lý",120)
                    continue
                try:
                    check_location(page,job)
                    status=read(page,job)
                except BrowserError as exc:
                    if "context was destroyed" in str(exc).lower() or "navigat" in str(exc).lower():
                        continue
                    if test: raise
                    finish(host,"Lỗi trang "+str(exc).splitlines()[0][:140],120)
                    continue
                except RuntimeError as exc:
                    if test: raise
                    finish(host,str(exc),300)
                    continue
                if not status:
                    continue
                entry=data[job["key"]]
                if item["last"]!=status["step"] or now-item["last_log"]>=15:
                    entry.update({k:status[k] for k in ("step","metric","ok","errors","last","alert","info")})
                    entry.update(next=None,due=0)
                    save(state_file,data)
                    item.update(last=status["step"],last_log=now)
                    log(job["key"],status["step"],status["metric"],"· Xác nhận",status["ok"],status["alert"])
                if status["paused"] and not show:
                    finish(host,"Đã dừng trong badge, mở chế độ xem để tiếp tục",0,True)
                    continue
                sec=status["seconds"]
                if sec is not None and 0<sec<=900:
                    if item["wait"] is None:
                        item["wait"]=now
                    if now-item["wait"]>=(0 if test else PAUSE):
                        finish(host,"Chờ lượt tiếp theo",sec+2)
                else:
                    item["wait"]=None
            if not busy:
                # Dùng lại trình duyệt ngay nếu còn việc đến hạn, không khởi động lại giữa các nhóm.
                if eligible(queue,data,busy,cfg["max_pages"],time.time()):
                    continue
                if ctx:
                    ctx.close()
                    ctx=None
                if test and all(data[j["key"]]["due"]>time.time() for j in queue):
                    assert peak<=cfg["max_pages"]
                    assert all(data[j["key"]]["ok"]==0 for j in queue)
                    restored=json.loads(state_file.read_text(encoding="utf8"))
                    assert not eligible(queue,restored,{},cfg["max_pages"],time.time())
                    assert len(eligible(queue,restored,{},1,time.time()+800))==1
                    log("PASS",len(queue),"trang mô phỏng · tối đa",peak,"trang · không gửi yêu cầu thật")
                    return
                if all(data[j["key"]].get("paused") for j in queue):
                    break
            if busy:
                time.sleep(.4 if test else 1)
            else:
                due=min(data[j["key"]]["due"] for j in queue if not data[j["key"]].get("paused"))
                time.sleep(max(0,min(5,due-time.time())))
    finally:
        if ctx:
            for item in busy.values():
                try:
                    item["page"].evaluate("() => window.__autotikLiteRead?.(true)")
                except BrowserError:
                    pass
            ctx.close()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--test",action="store_true",help="Kiểm tra bằng trang giả lập ngoại tuyến")
    parser.add_argument("--show",action="store_true",help="Hiện trình duyệt khi đến lịch chạy")
    args=parser.parse_args()
    cfg=load_config()
    with sync_playwright() as pw:
        if args.test:
            with tempfile.TemporaryDirectory() as folder:
                run(pw,cfg,Path(folder),test=True)
            return
        folder=ROOT/"data"
        folder.mkdir(exist_ok=True)
        with single_runner(folder):
            (folder/"STOP").unlink(missing_ok=True)
            log("AutoTik Lite · tối đa",cfg["max_pages"],"trang · Ctrl+C để dừng")
            run(pw,cfg,folder,args.show)

if __name__=="__main__":
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    try:
        main()
    except KeyboardInterrupt:
        log("Đã dừng")
    except (BrowserError,ValueError,OSError,RuntimeError,KeyError) as err:
        log("Không thể chạy:",err)
        sys.exit(1)

