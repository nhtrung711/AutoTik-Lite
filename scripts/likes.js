// ==UserScript==
// @name         Auto TikTok Free Likes - nhtmod v1
// @namespace    http://tampermonkey.net/
// @version      1.5
// @author       nhtmod
// @description  Tự điền video TikTok, xác nhận lượt tim, chờ đồng hồ và lưu thống kê riêng cho từng trang.
// @match        https://tikfollowers.com/free-tiktok-like*
// @match        https://tikfames.com/free-tiktok-likes*
// @grant        GM_getValue
// @grant        GM_setValue
// @inject-into  content
// @noframes
// @run-at       document-end
// ==/UserScript==

(() => {
    'use strict';
    const liteMode = typeof __autoTikHeadless !== 'undefined' && __autoTikHeadless;

    // ================= CẤU HÌNH =================
    const DEFAULT_VIDEO = 'https://www.tiktok.com/@nhtzxje.711/video/7692680442809486613';
    const BREAK_WAIT = 5_000;           // chờ 5 giây rồi bấm lại khi lỗi/tạm nghỉ
    const RETRY_RESPONSE_MS = 2_500;    // chờ phản hồi sau khi bấm Try again

    const SCAN_FREEZE_MS = 25_000;      // quét/gửi đứng yên 25s = tính 1 lần lỗi
    const UNKNOWN_TIMEOUT_MS = 20_000;  // không thấy form/trạng thái 20s = tính lỗi bước tải trang
    const LIMIT_GRACE_MS = 8_000;       // chờ 8s cho số đếm ngược kịp hiện trước khi reload
    const MAX_ERROR_RETRIES = 10;       // đủ 10 lần lỗi ở CÙNG MỘT BƯỚC thì reload
    const RELOAD_GAP_MS = 3_000;        // tối thiểu 3s giữa 2 lần reload
    const READY_WAIT_MS = 1_500;        // chờ khi thấy Ready / Your next turn is open
    const MAX_LOADING_MS = 10_000;      // chỉ dành cho màn tải chung không có tiến độ

    const PATHS = {
        'tikfollowers.com': '/free-tiktok-like',
        'tikfames.com': '/free-tiktok-likes'
    };
    const validPage = () => location.protocol === 'https:' &&
        location.pathname.replace(/\/$/, '') === PATHS[location.hostname];

    const ID = 'nhtmod-likes-v1';
    if (window.top !== window || !validPage() || document.getElementById(ID)) return;

    // Chỉ lưu cấu hình trên trang hiện tại. Dữ liệu báo cáo tách theo video.
    const prefKey = ID + ':prefs:' + location.hostname;
    const hasGM = typeof GM_getValue === 'function' && typeof GM_setValue === 'function';
    let diskError = false;
    function loadJSON(k, fallback) {
        try {
            const raw = hasGM ? GM_getValue(k, '') : localStorage.getItem(k);
            return raw ? JSON.parse(raw) : fallback;
        } catch { diskError = true; return fallback; }
    }
    function storeJSON(k, v) {
        try {
            const raw = JSON.stringify(v);
            if (hasGM) GM_setValue(k, raw);
            else localStorage.setItem(k, raw);
            return true;
        } catch { diskError = true; return false; }
    }
    function parseVideo(raw) {
        const match = String(raw || '').trim().match(/^https:\/\/(?:(?:www|m)\.)?tiktok\.com\/@([a-z0-9_.]{1,24})\/video\/([1-9]\d{14,21})\/?(?:[?#].*)?$/i);
        if (!match || match[1].endsWith('.')) return null;
        const user = match[1].toLowerCase(), id = match[2];
        return {user, id, url:'https://www.tiktok.com/@'+user+'/video/'+id};
    }
    const prefs = loadJSON(prefKey, {});
    const video = parseVideo(prefs.video) || parseVideo(DEFAULT_VIDEO);
    const USER = video.user, VIDEO_URL = video.url, VIDEO_ID = video.id;
    const reportKey = prefKey + ':' + VIDEO_ID;
    const freshStats = () => ({ok:0, turns:0, clicked:0, limited:0, errors:0, reloads:0, ms:0, first:null, last:null});
    const newReport = () => ({ total:freshStats(), daily:{}, events:[], pending:0, turnVersion:1 });
    let report = loadJSON(reportKey, newReport());
    let stopped = !!prefs.stop, editing = false, reloadTask = null, lastTick = null, dirty = false;
    const idle = () => stopped || editing;
    const padDate = n => String(n).padStart(2,'0');
    function dayKey(t=Date.now()) {
        const d = new Date(t);
        return [d.getFullYear(),padDate(d.getMonth()+1),padDate(d.getDate())].join('-');
    }
    function stamp(t) {
        const d = new Date(t);
        return dayKey(t)+' '+[d.getHours(),d.getMinutes(),d.getSeconds()].map(padDate).join(':');
    }
    function daily(t=Date.now()) { return report.daily[dayKey(t)] ||= freshStats(); }
    function plus(field, n=1, t=Date.now()) {
        for(const stats of [report.total,daily(t)])stats[field]=(stats[field]||0)+n;
        dirty=true;
    }
    function flush() {
        if (dirty && storeJSON(reportKey,report)) dirty=false;
    }
    function record(text,kind='info') {
        report.events.push([Date.now(),kind,text.slice(0,300)]);
        if (report.events.length>1000) report.events.splice(0,report.events.length-1000);
        dirty=true;
    }
    function accountTime() {
        const now=Date.now();
        if (lastTick!==null && now>lastTick) {
            let t=lastTick;
            while(t<now) {
                const next=new Date(t);
                next.setHours(24,0,0,0);
                const end=Math.min(now,next.getTime());
                plus('ms',end-t,t);
                t=end;
            }
        }
        lastTick=active && !idle() ? now : null;
    }
    // Tách số của video khỏi Amount trên biên nhận. Không suy ra tăng trưởng từ Amount.
    const tidyStats = text => normalize(text.replace(/[\u200B-\u200D\u2060\uFEFF]/g, ''));
    const exactNumber = raw => {
        if(!raw || !/^(?:\d+|\d{1,3}(?:[,. ]\d{3})+)$/.test(raw)) return null;
        const n=Number(raw.replace(/\D/g,''));
        return Number.isSafeInteger(n) ? n : null;
    };
    function readProfile(text) {
        for (const m of text.matchAll(/@[\w.]+/g)) {
            if(m[0].slice(1).toLowerCase()!==USER)continue;
            const lead=text.slice(m.index+m[0].length,m.index+m[0].length+180).split('@')[0];
            const v=lead.match(/^(?:\s|[:·|•✓]|public account|live from tiktok|verified)*(\d[\d,. ]*?)\s*likes(?=$|[^\w]|\d)/i);
            const n=exactNumber(v?.[1]);
            if(n!==null)return n;
        }
        return null;
    }
    function profileCount(text) {
        const clean=tidyStats(text);
        let n=readProfile(clean);
        // Đọc riêng các phần tử nếu web ghép liền username, số và nhãn.
        if(n===null && /likes/i.test(clean) && clean.toLowerCase().includes('@'+USER) &&
           typeof document.createTreeWalker==='function' && Date.now()-lastProfileProbe>=2000) {
            lastProfileProbe=Date.now();
            const walk=document.createTreeWalker(document.body,4);
            for(let leaf; (leaf=walk.nextNode());) {
                if(username(leaf.data)!==USER)continue;
                let box=leaf.parentElement;
                for(let depth=0;box && box!==document.body && depth<7;depth++,box=box.parentElement){
                    if(!visible(box))continue;
                    const line=read(box);
                    if(line.length>650)break;
                    if(!/likes/i.test(line) || /amount|delivery/i.test(line))continue;
                    const parts=[],nodes=document.createTreeWalker(box,4);
                    for(let part; (part=nodes.nextNode());){
                        if(part.parentElement && !part.parentElement.closest('[hidden],script,style') &&
                           part.parentElement.getClientRects().length)parts.push(part.data);
                    }
                    n=readProfile(tidyStats(parts.join(' ').replace(/@\s+/g,'@').replace(/\s*([.,])\s*(?=\d{3}\b)/g,'$1')));
                    if(n!==null)break;
                }
                if(n!==null)break;
            }
        }
        if(n===null)return;
        const today=daily();
        if(today.last===n)return;
        for(const st of [today,report.total]){st.first??=n;st.last=n;}
        record('Tim video · '+n,'likes');
        flush();
    }
    let lastProfileProbe=-Infinity, receiptNow=null;
    const limitNotice = /had a turn within|has used this tool|come back in a few minutes|give it a few minutes|you can send again in/i;
    function receiptForVideo(text) {
        const clean=tidyStats(text);
        if(limitNotice.test(clean))return null;
        const title=clean.match(/done\s*!\s*sent\s*to\s*@([\w.]+)|@([\w.]+)\s*just\s*got\s*a\s*boost/i);
        const caption=clean.match(/(?:your\s*likes\s*are\s*on|likes\s*have\s*landed\s*on)\s*@([\w.]+)/i);
        const owner=(title?.[1]||title?.[2]||caption?.[1]||'').replace(/\.+$/,'').toLowerCase();
        const amount=clean.match(/amount[\s:·.…-]*(\d[\d,. ]*?)\s*likes?(?=$|[^\w]|delivery)/i);
        const quantity=exactNumber(amount?.[1]);
        // TikFames có thể hiển thị Amount và đồng hồ trước tiêu đề biên nhận.
        const hasReceipt=title || caption || /likes (?:were )?sent successfully|your likes are on (?:the|their) way/i.test(clean) ||
            (quantity!==null && /(?:more|next)\s*likes\s*for\s*@/i.test(clean) && /delivery\s*:?\s*instant/i.test(clean));
        if(!hasReceipt || (owner ? owner!==USER : !handles(clean).includes(USER)))return null;
        if(!videoMatches(document.body,clean))return null;
        return {quantity};
    }

    // Mỗi video và tên miền có báo cáo riêng. Thời điểm kết thúc chỉ để
    // nhận ra cùng một đồng hồ sau F5, không dùng để quyết định khi nào bấm.
    const sameWindow = (a,b) => a>0 && b>0 && Math.abs(a-b)<=12000;
    function upgradeTurns() {
        if(report.turnVersion===1)return;
        for(const st of [report.total,...Object.values(report.daily)])st.turns=st.ok||0;
        // R3/R4 đã có số biên nhận. Khôi phục thêm các lượt bị giới hạn
        // có nhật ký đếm giờ đi kèm. Không suy từ số tim thay đổi.
        let limitedAt=0,receiptAt=0;
        for(const [ts,,msg] of report.events){
            if(msg.startsWith('Web báo đã dùng lượt')){limitedAt=ts;receiptAt=0;continue;}
            if(msg.startsWith('Web xác nhận gửi thành công')){receiptAt=ts;limitedAt=0;continue;}
            if(/^(?:Đã bấm gửi|Đã bấm tìm|Bắt đầu trên )/.test(msg)){limitedAt=receiptAt=0;continue;}
            const m=msg.match(/^Phát hiện đồng hồ web:\s*(\d{1,3}):([0-5]\d)/);
            if(!m)continue;
            const end=ts+(Number(m[1])*60+Number(m[2]))*1000;
            if(limitedAt && ts>=limitedAt && ts-limitedAt<=60000 && !sameWindow(end,report.lastLimitedEnd) && !sameWindow(end,report.lastConfirmedEnd)){
                plus('turns',1,limitedAt);
                report.lastLimitedEnd=end;
            }
            if(receiptAt && ts>=receiptAt && ts-receiptAt<=60000)report.lastConfirmedEnd=end;
            limitedAt=receiptAt=0;
        }
        report.turnVersion=1;
        report.awaitTurn=report.pendingKind==='send'?report.pending:0;
        report.turnCounted=(report.lastLimitedEnd||0)>Date.now();
        dirty=true;flush();
    }
    function countTurn(now,seconds,confirmed) {
        const end=seconds>0?now+seconds*1000:0;
        const duplicate=!confirmed && (sameWindow(report.lastLimitedEnd,end) || sameWindow(report.lastConfirmedEnd,end));
        const stamp=report.awaitTurn || report.pending || now;
        if(!report.turnCounted && !duplicate){
            plus('turns',1,stamp);
            addLog(confirmed?'Đã tính 1 lượt gửi · Có biên nhận':'Đã tính 1 lượt gửi · Web chuyển sang đếm giờ','info');
        }
        if(confirmed)report.lastConfirmedEnd=end || now+900000;
        else if(!duplicate)report.lastLimitedEnd=end;
        report.turnCounted=true;
        report.awaitTurn=0;
        dirty=true;
    }
    function checkTurnClock(text,now,seconds,paused,serviceError,receipt){
        if(!report.awaitTurn || receipt)return;
        if(now<report.awaitTurn || now-report.awaitTurn>600000 || paused || serviceError ||
           /too many requests|temporarily blocked|access denied/i.test(text)){
            report.awaitTurn=0;dirty=true;flush();return;
        }
        if(!(seconds>0) || !/(?:send again in|next (?:free )?turn in|next likes for|more likes for|unlock(?:s)? in|free turn in|gửi lại sau|mở khóa sau)/i.test(text))return;
        const owners=handles(text).filter(id=>id!=='username');
        if(owners.length && !owners.includes(USER))return;
        if(linkedVideos(document.body,text).some(id=>id!==VIDEO_ID))return;
        countTurn(now,seconds,false);
        flush();
    }
    function clearPending(){
        report.pending=0;report.pendingKind='';report.timerSeen=0;dirty=true;
    }
    function checkResult(text,now,paused,serviceError,seconds,receipt) {
        receiptNow=null;
        if(report.pending && (now-report.pending>600000 || now<report.pending ||
            (report.timerSeen && now-report.timerSeen>=60000)))clearPending();
        checkTurnClock(text,now,seconds,paused,serviceError,receipt);
        if(!receipt){
            if(report.pending && limitNotice.test(text)){
                if(report.pendingKind==='send'){
                    plus('limited',1,report.pending);
                    addLog('Web báo đã dùng lượt · Chưa xác nhận gửi mới','warn');
                }
                clearPending();
            }else if(report.pending && (paused || serviceError)){
                clearPending();
            }else if(report.pending && seconds>0 && !report.timerSeen){
                // Đồng hồ có thể xuất hiện trước kết quả. Giữ lượt này thêm tối đa 60 giây.
                report.timerSeen=now;dirty=true;
            }
            if(dirty && (report.timerSeen===now || limitNotice.test(text) || paused || serviceError))flush();
            return;
        }
        receiptNow=receipt.quantity;
        if(report.pending){
            countTurn(now,seconds,true);
            clearPending();report.lastReceipt=now;plus('ok');
            report.awaitAmount=now;
            for(const st of [report.total,daily(now)])st.lastAmount=null;
            addLog('Web xác nhận gửi thành công','ok');
        }
        // Lượt đã ghi nhận mới được cộng 1 lần, kể cả khi Amount hiện trễ.
        if(report.awaitAmount && receiptNow!==null && now>=report.awaitAmount && now-report.awaitAmount<60000){
            for(const st of [report.total,daily(report.awaitAmount)]){
                st.amountSum=(st.amountSum||0)+receiptNow;
                st.amountCount=(st.amountCount||0)+1;
                st.lastAmount=receiptNow;
            }
            report.awaitAmount=0;
            dirty=true;addLog('Web báo gửi '+receiptNow+' tim','ok');
        }
        flush();
    }
    function exportCSV() {
        const rows=[['Website','Video','Ngày / giờ','Loại','Chi tiết','Web xác nhận','Lỗi','Tải lại','Giây chạy','Tim đầu','Tim cuối','Chênh lệch','Tổng Amount đọc được','Lượt có Amount','Amount lượt cuối','Đã bấm gửi (từ R3)','Bị giới hạn (từ R3)','Lượt gửi']];
        const row=(label,s)=>rows.push([location.hostname,VIDEO_URL,label,'Thống kê','',s.ok,s.errors,s.reloads,Math.floor(s.ms/1000),s.first,s.last,s.first==null?'':s.last-s.first,s.amountSum??'',s.amountCount||0,s.lastAmount??'',s.clicked||0,s.limited||0,s.turns??s.ok]);
        row('Tổng',report.total);
        for(const date of Object.keys(report.daily).sort())row(date,report.daily[date]);
        for(const [at,kind,text] of report.events)rows.push([location.hostname,VIDEO_URL,stamp(at),kind,text]);
        const quote=v=>{
            let x=String(v??'');
            if(typeof v==='string' && /^\s*[=+@-]/.test(x))x="'"+x;
            return '"'+x.replace(/"/g,'""')+'"';
        };
        const csv='\uFEFF'+rows.map(r=>r.map(quote).join(',')).join('\r\n');
        const a=document.createElement('a');
        a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
        a.download='AutoTik-Likes-'+location.hostname+'-'+VIDEO_ID+'-'+dayKey()+'.csv';
        a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),10000);
    }


    const key = ID + ':' + VIDEO_ID;
    const breakKey = key + ':break';
    const breakTriedKey = key + ':breakTried';
    const errMapKey = key + ':stepErrors';
    const reloadKey = key + ':reloadAt';
    const turnReloadKey = key + ':turnReloaded';
    let turnReloaded = false;
    // Chỉ chặn lần tải kế tiếp trong cùng tab. Bỏ cờ '1' cũ có thể bị lưu mãi.
    try {
        const mark = Number(sessionStorage.getItem(turnReloadKey));
        const age = Date.now() - mark;
        turnReloaded = mark > 1 && age >= 0 && age < 60_000;
        sessionStorage.removeItem(turnReloadKey);
    } catch {}
    function clearTurnReload() {
        if (!turnReloaded) return;
        turnReloaded = false;
        try { sessionStorage.removeItem(turnReloadKey); } catch {}
    }

    const STEP_NAMES = {
        break: 'tạm nghỉ/lỗi dịch vụ',
        submit: 'nhập/tìm video',

        scan: 'quét video',
        confirm: 'xác nhận gửi',
        send: 'đang gửi tim',
        load: 'tải trang',
        unknown: 'chờ biểu mẫu'
    };
    const STEP_BADGE = {
        break: 'nghỉ',
        submit: 'tìm',

        scan: 'quét',
        confirm: 'xác nhận',
        send: 'gửi',
        load: 'tải',
        unknown: 'chờ'
    };
    function stepName(k) { return STEP_NAMES[k] || k; }
    function stepBadge(k) { return STEP_BADGE[k] || k; }

    const buttonSelector = 'button, [role="button"], input[type="submit"], input[type="button"], a[href]';
    const confirmLabel = /^(?:(?:send|get|give|boost|launch)(?:\s+(?:the|my|me|my free|free|tiktok|more|these|video)){0,2}\s+likes?(?:\s+(?:now|for free|to (?:this|my) video))?|confirm(?: and send)?|boost (?:this|my) (?:video|clip)|launch (?:it|the boost)|send now|gửi tim|nhận lượt thích)[\s!→›»]*$/i;
    const normalize = s => (s || '').replace(/\s+/g, ' ').trim();
    const read = el => normalize(el.innerText ?? el.textContent);
    const label = el => read(el) || normalize(el.value) || normalize(el.getAttribute('aria-label'));
    const username = s => s.trim().replace(/^@/, '').toLowerCase();
    const handles = text => (text.match(/@[\w.]+/g) || []).map(x=>username(x).replace(/\.+$/,''));

    const compactDigits = s => s.replace(/(\d)\s+(?=\d)/g, '$1').replace(/\s*:\s*/g, ':');

    // ================= STATE =================
    let deadline = 0;
    let memBreakUntil = 0;
    let memBreakTried = 0;
    let memStepErrors = {};

    // Tải lại sẽ xóa lỗi gửi và lỗi nghỉ tạm, giữ thống kê.
    for (const name of ['localStorage', 'sessionStorage']) {
        try {
            const storage = window[name];
            storage.removeItem(breakKey);
            storage.removeItem(breakTriedKey);
            const saved = JSON.parse(storage.getItem(errMapKey) || 'null');
            if (!saved || typeof saved !== 'object' || !('send' in saved || 'break' in saved)) continue;
            delete saved.send;
            delete saved.break;
            if (Object.keys(saved).length) storage.setItem(errMapKey, JSON.stringify(saved));
            else storage.removeItem(errMapKey);
        } catch {}
    }
    let reloadScheduled = false;

    let previousSeconds = null;
    let changedAt = 0;
    let terminalAt = 0;
    let readySince = 0;
    let limitSince = 0;
    let unknownSince = 0;
    let returnSince = 0;

    let filled = false, fillAt = 0;
    let searched = false, searchAt = 0;

    let sent = false, sentAt = 0;

    let confirmMissingSince = 0, searchMissingSince = 0;

    let loadingState = null;

    let lastAction = 0;
    let timer = 0, due = Infinity;
    let active = false;
    let releaseLock = null, request = null;

    // ================= THỜI GIAN & LOG =================
    const pageStartAt = performance.now();
    const elapsedSec = () => Math.max(0, Math.floor((performance.now() - pageStartAt) / 1000));
    const fmtClock = totalSec => {
        const s = Math.max(0, Math.floor(totalSec));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const sec = s % 60;
        if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
        return `${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
    };
    const fmtMMSS = totalSec => {
        const s = Math.max(0, Math.floor(totalSec));
        return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
    };

    let currentStep = 'Khởi động';
    let currentStatus = 'Đang khởi tạo...';
    const logs = [];
    const LOG_LIMIT = 5;

    function addLog(text, type = 'info') {
        const clean = normalize(text);
        if (!clean) return;
        const now = Date.now();
        const last = logs[logs.length - 1];
        if (last && last.text === clean && now - last.at < 3500) return;
        if(active) record(clean,type);
        logs.push({ elapsed: elapsedSec(), text: clean, type, at: now });
        if (logs.length > LOG_LIMIT) logs.shift();
        renderBadge();
    }

    let lastLogText = '';
    let lastLogAt = 0;
    function logOnce(text, type) {
        const clean = normalize(text);
        const now = Date.now();
        if (clean === lastLogText && now - lastLogAt < 2500) return;
        lastLogText = clean;
        lastLogAt = now;
        addLog(clean, type);
    }

    function setStep(step, statusText, logType = null) {
        const changed = step !== currentStep;
        currentStep = step;
        if (statusText !== undefined) {
            currentStatus = normalize(statusText);
            if (logType) logOnce(currentStatus, logType);
        }
        if (changed) logOnce(`Bước: ${step}`, 'info');
        renderBadge();
    }

    function updateStatus(statusText, logType = null) {
        const clean = normalize(statusText);
        currentStatus = clean;
        if (logType) logOnce(clean, logType);
        renderBadge();
    }

    // ================= BADGE UI =================
    // Tách giao diện khỏi DOM của trang. Chỉ đọc trạng thái, không tạo thêm bộ đếm.
    const badge = document.createElement('div');
    badge.id = ID;
    badge.style.cssText = 'all:initial;position:fixed;top:10px;right:10px;z-index:2147483647;' +
        'width:min(354px,calc(100vw - 20px));pointer-events:none!important;user-select:none;';
    const root = badge.attachShadow({mode:'closed'});
    if (!liteMode) document.documentElement.appendChild(badge);

    function badgeNode(parent, tag, cls, value) {
        const el = document.createElement(tag);
        if (cls) el.className = cls;
        if (value !== undefined) el.textContent = value;
        parent.appendChild(el);
        return el;
    }
    function putText(el, text) {
        if (el.textContent !== text) el.textContent = text;
    }
    function badgeIcon(parent, path) {
        const ns = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(ns, 'svg');
        svg.setAttribute('viewBox','0 0 24 24');
        svg.setAttribute('aria-hidden','true');
        const line = document.createElementNS(ns, 'path');
        line.setAttribute('d', path);
        svg.appendChild(line);
        parent.appendChild(svg);
    }

    badgeNode(root, 'style', '', `
        * {box-sizing:border-box;pointer-events:none}
        [hidden] {display:none!important}
        .panel {
            --accent:#ff86af;--start:#ff427f;--tint:255,94,148;
            font:12px/1.4 "Segoe UI",system-ui,sans-serif;font-variant-numeric:tabular-nums;
            color:#f6f7fc;letter-spacing:normal;text-align:left;direction:ltr;
            background:radial-gradient(ellipse at 0 0,rgba(var(--tint),.115),transparent 72%),rgba(17,19,28,.96);
            border:1px solid #ffffff22;border-radius:17px;overflow:hidden;
            box-shadow:0 9px 30px #0005,0 2px 6px #0003,inset 0 1px #ffffff08;
            backdrop-filter:blur(16px);padding:12px 15px 11px;
            max-height:calc(100vh - 20px)
        }
        .gold {--accent:#ffda62;--start:#ffab31;--tint:255,195,59}
        .top,.timer,.main,.row,.details {display:flex;align-items:center;gap:8px}
        svg {display:block;width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.9;
             stroke-linecap:round;stroke-linejoin:round}
        .mark {padding:5px;border-radius:8px;background:linear-gradient(135deg,var(--accent),var(--start));color:#19151f}
        .mark svg {width:17px;height:17px;stroke-width:2.6}
        .site {font-size:13px;font-weight:700;letter-spacing:-.2px}
        .version {font-size:11px;color:#aeb3c4}
        .timer {margin-left:auto;gap:5px;font-size:12px;font-weight:600;color:#dfe3f2;
                padding:3px 8px;background:#ffffff09;border:1px solid #ffffff12;border-radius:20px}
        .timer svg {color:#b0b6ca}
        .main {margin-top:12px;justify-content:space-between;line-height:1.24}
        .step {font-size:16px;font-weight:650;letter-spacing:-.25px;overflow-wrap:anywhere}
        .metric {color:var(--accent);font-size:22px;font-weight:700;letter-spacing:-.7px;line-height:1}
        .details {margin-top:4px;color:#bcc2d4;flex-wrap:wrap;gap:3px 8px;overflow-wrap:anywhere}
        .alert {color:#ffe093;background:#ffc34a17;border-radius:5px;padding:1px 5px;font-weight:600}
        .track {height:5px;background:#ffffff16;border-radius:6px;margin-top:10px;overflow:hidden}
        .fill {height:100%;border-radius:inherit;background:linear-gradient(90deg,var(--start),var(--accent))}
        @media(prefers-reduced-motion:no-preference){.fill{transition:width .32s ease-out}}
        .stages {margin:10px -5px 0;display:grid;gap:1px}
        .phase {display:flex;align-items:center;gap:9px;padding:3px 7px;line-height:16px;
                border-radius:7px;position:relative;font-size:12px;color:#99a3bb}
        .caption {min-width:0;overflow-wrap:anywhere}
        .symbol {display:grid;place-items:center;width:14px;height:14px;flex:none;
                border-radius:50%;border:1.5px solid #ffffff38}
        .phase:not(:last-child)::after {content:"";position:absolute;width:1px;left:13.5px;
                top:calc(50% + 8px);height:calc(50% - 4px);background:#ffffff24}
        .past {color:#c9d0e0}
        .past .symbol {color:#12141e;background:var(--accent);border:none}
        .past .symbol svg {width:12px;height:12px;stroke-width:3.4}
        .past:not(:last-child)::after {background:rgba(var(--tint),.5)}
        .now {background:linear-gradient(90deg,rgba(var(--tint),.14),rgba(var(--tint),.035));
              color:white;font-weight:650;padding-block:5px}
        .now .symbol {border:2px solid rgba(var(--tint),.22);border-top-color:var(--accent);
              border-right-color:var(--accent)}
        .index {margin-left:auto;color:var(--accent);font-size:11px;font-weight:650;white-space:nowrap}
        @keyframes rolling {to{transform:rotate(360deg)}}
        @media(prefers-reduced-motion:no-preference){.now .symbol{animation:rolling .95s linear infinite}}
        @media(max-height:430px){.stages:not([hidden]) ~ .history .row:not(:last-child){display:none}}
        @media(max-height:350px),(max-width:290px){
            .phase:not(.now),.phase::after{display:none}
            .now{flex-wrap:wrap}
        }
        @media(max-height:260px){.stages:not([hidden]) ~ .history{display:none}}
        .history {margin-top:12px;padding-top:8px;border-top:1px solid #ffffff17;display:grid;gap:3px}
        .row {min-width:0;display:grid;grid-template-columns:36px 6px minmax(0,1fr);gap:7px;
              font-size:11.5px;line-height:16px;color:#c0c6d7}
        .time {font-size:11px;color:#99a2bb}
        .dot {width:5px;height:5px;border-radius:50%;background:#808ba4}
        .row:last-child {color:#eef1fb}
        .row:last-child .dot {background:var(--accent);box-shadow:0 0 7px rgba(var(--tint),.45)}
        .row.ok {color:#67e6bc}
        .row.warn {color:#ffda88}
        .row.err {color:#ff979c}
        .row:is(.ok,.warn,.err) .dot {background:currentColor;box-shadow:none}
        .entry {overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
        .row:last-child .entry {white-space:normal;overflow-wrap:anywhere}
        @media(max-width:340px){.version{display:none}.panel{padding:10px}.step{font-size:14px}}
        @media(max-height:300px){.row:nth-last-child(n+3){display:none}}
        @media(max-height:215px){.history{display:none}}
    `);

    const gold = location.hostname === 'tikfames.com';
    const panel = badgeNode(root, 'div', gold ? 'panel gold' : 'panel');
    const header = badgeNode(panel, 'div', 'top');
    badgeIcon(badgeNode(header,'div','mark'), 'M12 21 3.6 12.6C-2 6.5 6.7 0 12 6.1 17.3 0 26 6.5 20.4 12.6Z');
    badgeNode(header, 'span', 'site', gold ? 'TikFames' : 'TikFollowers');
    badgeNode(header, 'span', 'version', 'nhtmod v1 · Tim R6');
    const timerBox = badgeNode(header, 'div', 'timer');
    badgeIcon(timerBox, 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2');
    const clockNode = badgeNode(timerBox, 'span');
    const mainRow = badgeNode(panel, 'div', 'main');
    const stepNode = badgeNode(mainRow, 'div', 'step');
    const metricNode = badgeNode(mainRow, 'div', 'metric');
    const details = badgeNode(panel, 'div', 'details');
    const statusNode = badgeNode(details, 'span');
    const errorNode = badgeNode(details, 'span', 'alert');
    const track = badgeNode(panel, 'div', 'track');
    const fillNode = badgeNode(track, 'div', 'fill');
    // Chỉ đọc nội dung đang hiển thị. Không dùng các bước này để điều khiển web.
    // Hai trang dùng bốn bước. Đọc chỉ báo của web thay vì chia đều phần trăm.
    const lookupLabels = ['Kết nối với TikTok', 'Tìm video',
        gold ? 'Kiểm tra số liệu video' : 'Đọc lượt xem và lượt thích',
        'Chuẩn bị bản xem trước'];
    const sendLabels = ['Kiểm tra lại @'+USER, 'Chuẩn bị lượt tim', 'Gửi tim', 'Chờ web xác nhận'];
    const lookupHints = [/connecting to tiktok|reaching out to tiktok/i,
        /(?:finding|locating) (?:the |your )?(?:clip|video)/i,
        /reading views and likes|checking the numbers|reading (?:the |your )?(?:video|clip)|counting (?:likes|hearts)/i,
        /preparing your preview|setting the stage/i];
    const sendHints = [/(?:double[- ]?)?checking (?:@[\w.]*\w|(?:your |the )?(?:video|clip))/i,
        /preparing (?:the )?likes|getting (?:the )?likes ready/i,
        /launching your likes|sending likes(?!\s+to\b)/i, /finishing up|nearly done,?\s*hang tight/i];
    const phaseNumber = text => text.match(/\b0?([1-4])\s*\/\s*0?4(?!\d)(?=\s*(?:tracking down|your likes|looking up|sending|spotting|flying))/i) ||
        text.match(/(?:^|\s)0?([1-4])\s*\/\s*0?4(?=\s|$)/);
    const stageList = badgeNode(panel, 'div', 'stages');
    stageList.hidden = true;
    let stageKey = '';

    // Chỉ dùng cho badge TikFollowers. Dòng đầu hoặc biểu tượng
    // có thể nằm ở một thẻ khác, các dấu chấm cũng có thể do CSS tạo.
    const sendingSteps = ['Kiểm tra @'+USER, 'Chuẩn bị lượt tim', 'Gửi tim', 'Đang hoàn tất'];
    const stepText = value => tidyStats(value).toLowerCase()
        .replace(/[\s\u00ad\u200e\u200f\ufeff]/g,'').replace(/…/g,'...');
    const sendRows = [
        /checking(?:@|video|thevideo|yourvideo|\.{2,}|$)/,
        /preparing(?:the|your)?likes/,
        /sendinglikes(?!to|for)/,
        /finishingup/
    ];
    function activeStepFromIcon(patterns) {
        const markers = document.querySelectorAll(
            '[aria-current="step"],[data-state="active"],[data-status="active"],[data-step].active,'+
            '[aria-busy="true"],.animate-spin,[class*="spinner"],[class*="loader"],[class*="animate-spin"]');
        for(const marker of markers) {
            // Một số SVG quay vẫn hiển thị dù có aria-hidden cho trình đọc màn hình.
            if(!visible(marker)) {
                if(patterns!==scanRows || marker.getAttribute('aria-hidden')!=='true' ||
                    !visible(marker.parentElement) || !marker.getBoundingClientRect().width ||
                    (marker.checkVisibility && !marker.checkVisibility({opacityProperty:true,visibilityProperty:true})))continue;
            }
            let row=marker;
            for(let depth=0;row && row!==document.body && depth<5;depth++,row=row.parentElement) {
                const caption=stepText(read(row));
                if(!caption)continue;
                if(caption.length>100)break;
                const matches=patterns.map(re=>re.test(caption));
                if(matches.filter(Boolean).length===1)return matches.indexOf(true);
                if(matches.some(Boolean))break;
            }
        }
        return -1;
    }
    const scanRows = [
        /(?:connecting|reachingout)totiktok/,
        /(?:finding|locating)(?:the|your|this)?(?:video|clip)/,
        /readingviews(?:and|&)likes|checkingthenumbers|reading(?:the|your)?(?:video|clip)|counting(?:likes|hearts)/,
        /preparing(?:your|the)?preview|settingthestage/
    ];
    function followerScanProgress(text) {
        const labels=lookupLabels;
        const icon=activeStepFromIcon(scanRows);
        if(icon>=0)return {labels,active:icon};

        // Chỉ xét dòng đang chờ trong thẻ quét, kể cả khi nhãn bị chia nhỏ.
        const all=stepText(text);
        const heading=/lookingup(?:the|this|your)?(?:video|clip)/.exec(all);
        const card=(heading ? all.slice(heading.index+heading[0].length) : all)
            .split(/didyouknow|keepgrowing|boostyourtiktokgrowth|pleasekeepthispageopen/)[0];
        for(const [active,re] of scanRows.entries()) {
            const row=re.exec(card);
            if(row && /^\.{2,}/.test(card.slice(row.index+row[0].length)))
                return {labels,active};
        }
        // Dấu chấm do CSS tạo có thể vắng trong innerText. Giữ đủ bốn hàng.
        const pct=currentStatus.match(/\b(100|[1-9]?\d)%/);
        if(pct)return {labels,active:Math.min(3,Math.floor(Number(pct[1])/25)),estimated:true};
        return {labels,active:-1};
    }

    function followerSendProgress(text) {
        const all=stepText(text);
        const heading=/sendinglikesto(?:the|your|this)?video/.exec(all);
        if(!heading && !/finishingup|preparingthelikes/.test(all))return null;
        const body=(heading ? all.slice(heading.index+heading[0].length) : all)
            .split(/pleasekeepthispageopen|didyouknow|keepgrowing|boostyourtiktokgrowth/)[0].slice(0,650);
        let active=activeStepFromIcon(sendRows);
        if(active<0) {
            // Dòng đầu tiên còn dấu ba chấm là bước đang chạy.
            const pending=[
                /checking(?:@?[\w.]*?\w|@)?\.{2,}/,
                /preparing(?:the|your)?likes\.{2,}/,
                /sendinglikes\.{2,}/,
                /finishingup\.{2,}/
            ];
            const firstLine=body.split(/preparing|sendinglikes|finishingup/)[0];
            active=pending.findIndex((re,i)=>re.test(i===0?firstLine:body));
        }
        if(active<0 && /finishingup/.test(body) && /(?:^|\D)100%/.test(body))active=3;
        if(active<0 && !heading)return null;
        // Nếu trang chưa đánh dấu bước, giữ danh sách ở trạng thái trung tính.
        return {labels: /(?:^|\D)100%/.test(body) ? sendLabels : sendingSteps, active};
    }

    function badgeProgress() {
        const text = tidyStats(read(document.body));
        const sending = currentStep === 'Đang gửi tim';
        if (!sending && currentStep !== 'Đang quét video') return null;
        if(sending && !gold){
            const local=followerSendProgress(text);
            if(local && (local.active>=0 || !phaseNumber(text)))return local;
        }
        const labels = sending ? sendLabels : lookupLabels;
        const hints = sending ? sendHints : lookupHints;
        const numbered = phaseNumber(text);
        if (numbered) return { labels, active: Number(numbered[1])-1 };
        if (!sending && !gold) return followerScanProgress(text);
        // Dùng dấu trạng thái của trang trước khi xét dấu ba chấm ở cuối dòng.
        const activeRows = document.querySelectorAll('[aria-current="step"],[data-state="active"],[data-status="active"],[data-step].active');
        for (const row of activeRows) {
            const caption = read(row);
            if (!caption || caption.length > 100 || !visible(row)) continue;
            const matching = hints.filter(re => re.test(caption));
            if (matching.length === 1) return { labels, active: hints.indexOf(matching[0]) };
        }
        // TikFollowers bỏ dấu "..." khi hoàn thành mỗi dòng, từ trên xuống.
        const captions = hints.map(re => re.exec(text));
        if (captions.every((m, i) => m && (!i || m.index > captions[i - 1].index))) {
            const pending = captions.map(m => /^\s*(?:\.{3}|…)/.test(text.slice(m.index + m[0].length)));
            const active = pending.indexOf(true);
            if (active >= 0 && (pending.lastIndexOf(true) === active || pending.slice(active).every(Boolean))) {
                return { labels, active };
            }
        }
        // Nếu không có chỉ báo đáng tin thì chỉ hiện tiến độ.
        return null;
    }

    function showBadgeStages() {
        const state = !idle() && document.body ? badgeProgress() : null;
        stageList.hidden = !state;
        if (!state) {
            stageKey = '';
            return null;
        }
        const { labels, active } = state;
        const key = (labels===sendLabels?'send/':labels===sendingSteps?'finishing/':'scan/') + active + (state.estimated ? '/est' : '');
        if (key === stageKey) return state;
        stageKey = key;
        const rows = document.createDocumentFragment();
        labels.forEach((caption, i) => {
            const mode = i < active ? 'past' : i === active ? 'now' : 'next';
            const row = badgeNode(rows, 'div', 'phase ' + mode);
            const symbol = badgeNode(row, 'span', 'symbol');
            if (i < active) badgeIcon(symbol, 'M5 12l5 5L19 7');
            badgeNode(row, 'span', 'caption', caption);
            if (i === active) {
                badgeNode(row, 'span', 'index', (state.estimated ? 'Ước tính ' : 'Bước ') + (i + 1) + '/' + labels.length);
            }
        });
        stageList.replaceChildren(rows);
        return state;
    }

    const logNode = badgeNode(panel, 'div', 'history');
    let renderedLog = null;
    badgeNode(root,'style','',`
        .panel {max-height:calc(100dvh - 20px);overflow:auto;scrollbar-width:thin;scrollbar-color:#56586b transparent}
        .top,button,input,.journal,.journal *,.panel:has(.journal:not([hidden])) {pointer-events:auto}
        @media(max-height:610px){.panel{pointer-events:auto}}
        .top {cursor:grab;touch-action:none;gap:6px}
        .top:active {cursor:grabbing}
        button,input {font:inherit;border:1px solid #ffffff18;background:#ffffff09;color:#edf0fb;
          padding:6px 8px;border-radius:8px;min-width:0}
        button {font-weight:600;cursor:pointer;white-space:nowrap}
        button:hover {background:#ffffff1c}
        button:focus-visible,input:focus {outline:2px solid var(--accent);outline-offset:1px}
        button.on {background:rgba(var(--tint),.14);color:var(--accent);border-color:transparent}
        .top button {padding:2px 7px;font-size:15px;line-height:20px}
        .actions,.edit,.tabs,.pair,.end {display:flex;gap:5px;align-items:center;margin-top:9px}
        .actions button,.edit input,.pair button,.end button {flex:1}
        .edit input {user-select:text;min-width:60px}
        .actions button,.end button {padding:6px 3px;font-size:11.5px}
        .tabs {justify-content:space-between;flex-wrap:wrap}
        .tabs button {padding:3px 7px;font-size:11px}
        .tabs strong {color:#dfe3f2;margin-right:auto;font-size:12px;overflow-wrap:anywhere}
        .report {border-top:1px solid #ffffff17;margin-top:10px}
        .grid {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin:8px 0;
           background:#ffffff06;padding:8px 0;border-radius:9px}
        .cell {text-align:center;color:#b3bbcd;font-size:11px}
        .cell+.cell {border-left:1px solid #ffffff10}
        .cell b {display:block;color:white;font-size:14px;font-weight:650;overflow-wrap:anywhere}
        .cell:first-child b {color:#70ebbd}
        .cell:last-child b {font-size:12px;line-height:20px}
        .likes {color:#b9c1d5;font-size:11.5px;display:flex;gap:5px;align-items:center}
        .likes + .likes {margin-top:5px}
        .likes b {margin-left:auto;color:#eff2ff}
        .delta {color:#67e6bc;font-weight:700}
        .danger,.delta.down {color:#ff9eaa}
        .hint {font-size:11px;color:#aeb8cc;margin-top:6px;overflow-wrap:anywhere}
        .journal {max-height:170px;overflow:auto;scrollbar-width:thin;user-select:text;margin-top:8px}
        .event {padding:5px 0;border-top:1px solid #ffffff12;overflow-wrap:anywhere}
        .event small {display:block;font-size:10px;color:#a6aec1}
        .event.ok {color:#70ebbd}
        .event.warn {color:#ffda88}
        .event.err {color:#ff9eaa}
        .panel.mini {padding:8px 10px}
        .mini .version,.mini .stages,.mini .history,.mini .report,.mini .actions,.mini .details,.mini .end,.mini .journal,.mini .edit {display:none}
        .mini .main {margin-top:6px}.mini .step,.mini .metric {font-size:13px}
        .mini .track {margin-top:6px;height:3px}
        .mini .top {gap:4px}
        .mini .timer {padding:2px 5px}
        .panel:has(.edit:not([hidden])) .stages {display:none}
        @media(max-width:310px){.actions,.end{flex-wrap:wrap}.grid{grid-template-columns:1fr 1fr}.version{display:none}}
    `);
    const make=(p,c,v)=>badgeNode(p,'div',c,v);
    function btn(p,t,fn,style=''){
        const b=badgeNode(p,'button',style,t);b.type='button';
        b.addEventListener('click',fn);return b;
    }
    let mini=!!prefs.mini, totalView=false, histLimit=30, lastHistory=null;
    const fold=btn(header,'−',()=>{mini=!mini;prefs.mini=mini;savePrefs();layout();});
    fold.title='Thu gọn / Mở rộng';
    const actions=make(panel,'actions');
    const pauseBtn=btn(actions,'Tạm dừng',()=>togglePause(),'on');
    const reloadBtn=btn(actions,'Tải lại',()=>manualReload());
    const settingsBtn=btn(actions,'Video',()=>editMode(!editing));
    const historyBtn=btn(actions,'Lịch sử',()=>{journal.hidden=!journal.hidden;historyBtn.className=journal.hidden?'':'on';histLimit=30;drawHistory(true);clamp();});
    const editBox=make(panel,'edit');editBox.hidden=true;
    const linkInput=badgeNode(editBox,'input');linkInput.placeholder='https://www.tiktok.com/@…/video/…';linkInput.maxLength=2048;
    linkInput.setAttribute('aria-label','Link video TikTok');
    linkInput.autocomplete='off';linkInput.spellcheck=false;
    btn(editBox,'Lưu',saveVideo,'on');btn(editBox,'Hủy',()=>editMode(false));
    linkInput.addEventListener('keydown',e=>{e.stopPropagation();if(e.key==='Enter')saveVideo();if(e.key==='Escape')editMode(false)});
    const hint=make(panel,'hint');hint.hidden=true;
    const reportBox=make(panel,'report');
    const tabs=make(reportBox,'tabs');
    const clip=badgeNode(tabs,'strong','','@'+USER+' · …'+VIDEO_ID.slice(-6));
    clip.title=VIDEO_URL;
    const dayBtn=btn(tabs,'Hôm nay',()=>{totalView=false;drawStats()});
    const allBtn=btn(tabs,'Tổng',()=>{totalView=true;drawStats()});
    const grid=make(reportBox,'grid');
    const values=['Lượt gửi','Lỗi','Tải lại','Giờ chạy'].map(label=>{
        const box=make(grid,'cell');const value=badgeNode(box,'b');badgeNode(box,'span','',label);return value;
    });
    const countRow=make(reportBox,'likes');
    badgeNode(countRow,'span','','Đã bấm gửi');
    const clickCount=badgeNode(countRow,'b');
    badgeNode(countRow,'span','',' · Bị giới hạn');
    const limitCount=badgeNode(countRow,'b');
    const confirmedRow=make(reportBox,'likes');
    badgeNode(confirmedRow,'span','','Web xác nhận');
    const confirmedCount=badgeNode(confirmedRow,'b');
    const receiptRow=make(reportBox,'likes');
    const receiptLabel=badgeNode(receiptRow,'span');
    const receiptValue=badgeNode(receiptRow,'b');
    const sumRow=make(reportBox,'likes');
    const sumLabel=badgeNode(sumRow,'span');
    const sumValue=badgeNode(sumRow,'b');
    const likes=make(reportBox,'likes','Tim video');
    const range=badgeNode(likes,'b');const delta=badgeNode(likes,'span','delta');
    const journal=make(panel,'journal');journal.hidden=true;
    const end=make(panel,'end');end.hidden=true;
    btn(end,'Xuất CSV',()=>{accountTime();exportCSV()});
    btn(end,'Xóa thống kê',()=>{
        if(!active || !confirm('Xóa thống kê và lịch sử của @'+USER+' trên '+location.hostname+'?'))return;
        receiptNow=null;report=newReport();lastTick=idle()?null:Date.now();dirty=true;flush();
        logs.length=0;renderedLog=null;renderBadge();drawHistory(true);
    },'danger');
    const miniPause=btn(header,'Ⅱ',togglePause,'on');
    miniPause.hidden=true;
    function savePrefs(){return storeJSON(prefKey,prefs)}
    function drawStats(){
        const s=totalView?report.total:daily();
        const nums=[s.turns??s.ok,s.errors,s.reloads,fmtClock(s.ms/1000)];
        putText(confirmedCount,String(s.ok));
        nums.forEach((v,i)=>putText(values[i],String(v)));
        putText(clickCount,String(s.clicked||0));
        putText(limitCount,String(s.limited||0));
        dayBtn.className=totalView?'':'on';allBtn.className=totalView?'on':'';
        const fmt=n=>n==null?'—':n.toLocaleString('vi-VN')+' tim';
        putText(receiptLabel,receiptNow!==null?'Web báo gửi · trên trang':'Web báo gửi · lượt cuối');
        putText(receiptValue,fmt(receiptNow??s.lastAmount));
        const known=s.amountCount||0;
        putText(sumLabel,'Tổng tim web báo · '+known+'/'+s.ok+' xác nhận');
        putText(sumValue,known?fmt(s.amountSum):'—');
        putText(range,s.first==null?'Chưa có dữ liệu':s.first.toLocaleString('vi-VN')+' → '+s.last.toLocaleString('vi-VN'));
        const diff=s.last-s.first;
        putText(delta,s.first==null?'':(diff>0?'+':'')+diff.toLocaleString('vi-VN'));
        delta.className=diff<0?'delta down':'delta';
        putText(pauseBtn,stopped?'Tiếp tục':'Tạm dừng');
        putText(miniPause,stopped?'▶':'Ⅱ');miniPause.title=pauseBtn.textContent;
        if(diskError){hint.hidden=false;putText(hint,'Không lưu được dữ liệu. Kiểm tra quyền và dung lượng lưu trữ.')}
        drawHistory();
    }
    function drawHistory(force=false){
        end.hidden=journal.hidden;
        if(journal.hidden || (!force && lastHistory===report.events.at(-1)))return;
        lastHistory=report.events.at(-1);
        const frag=document.createDocumentFragment();
        make(frag,'hint','Video '+VIDEO_ID+' · Tối đa 1.000 sự kiện. Lượt gửi tính khi đã bấm gửi và thấy đồng hồ hoặc biên nhận. Một đồng hồ chỉ tính một lần. Web xác nhận và số tim được tính riêng theo biên nhận. Bộ đếm bấm gửi và giới hạn có từ R3.');
        for(const [time,kind,text] of report.events.slice(-histLimit).reverse()){
            const row=make(frag,'event '+kind);
            badgeNode(row,'small','',stamp(time));badgeNode(row,'span','',text);
        }
        if(histLimit<report.events.length)btn(frag,'Xem thêm',()=>{histLimit+=50;drawHistory(true)});
        journal.replaceChildren(frag);
    }
    function stopPending(){
        clearTimeout(timer);due=Infinity;
        if(reloadTask!==null){
            clearTimeout(reloadTask);reloadTask=null;reloadScheduled=false;
            try{sessionStorage.removeItem(turnReloadKey)}catch{}
        }
    }
    function reflectMode(){
        if(idle())stopPending();
        else schedule(100);
        lastTick=active&&!idle()?Date.now():null;
        renderBadge();flush();
    }
    function togglePause(){
        accountTime();stopped=!stopped;prefs.stop=stopped;savePrefs();
        if(active)record(stopped?'Đã tạm dừng':'Đã tiếp tục');
        reflectMode();
    }
    function editMode(open){
        accountTime();editing=open;editBox.hidden=!open;hint.hidden=!open;
        if(open){
            linkInput.value=VIDEO_URL;
            putText(hint,'Dán link đầy đủ của video TikTok. Lưu sẽ đổi video và tải lại riêng trang này.');
            linkInput.focus();linkInput.select();
        }
        reflectMode();clamp();
    }
    function saveVideo(){
        const next=parseVideo(linkInput.value);
        if(!next){hint.hidden=false;putText(hint,'Cần link dạng https://www.tiktok.com/@tên/video/ID. Hãy mở link rút gọn và sao chép địa chỉ đầy đủ.');return}
        if(next.url===VIDEO_URL){editMode(false);return}
        prefs.video=next.url;
        if(!savePrefs()){prefs.video=VIDEO_URL;drawStats();return}
        manualReload();
    }
    function manualReload(){
        if(reloadScheduled && reloadTask===null)return;
        stopPending();reloadScheduled=true;
        if(active){
            clearBreakState();
            clearStepError('break');
            record('Tải lại thủ công');countReload();
        }
        location.reload();
    }
    function countReload(){accountTime();plus('reloads');flush()}
    function position(x,y){
        const r=badge.getBoundingClientRect();
        badge.style.left=Math.max(5,Math.min(x,window.innerWidth-r.width-5))+'px';
        badge.style.top=Math.max(5,Math.min(y,window.innerHeight-r.height-5))+'px';
        badge.style.right='auto';
    }
    function clamp(){
        if(Number.isFinite(prefs.x)&&Number.isFinite(prefs.y))position(prefs.x,prefs.y);
    }
    function layout(){
        panel.className=(gold?'panel gold':'panel')+(mini?' mini':'');
        badge.style.width='min('+(mini?'272':'354')+'px,calc(100vw - 20px))';
        miniPause.hidden=!mini;putText(fold,mini?'+':'−');clamp();
    }
    let drag=null;
    header.addEventListener('pointerdown',e=>{
        if(e.button!==0||e.target.closest('button'))return;
        const r=badge.getBoundingClientRect();drag=[e.clientX-r.left,e.clientY-r.top];
        header.setPointerCapture(e.pointerId);
    });
    header.addEventListener('pointermove',e=>{
        if(!drag)return;
        prefs.x=e.clientX-drag[0];prefs.y=e.clientY-drag[1];clamp();
    });
    header.addEventListener('lostpointercapture',()=>{if(drag){drag=null;savePrefs()}});
    window.addEventListener('resize',clamp);
    if(typeof ResizeObserver==='function')new ResizeObserver(clamp).observe(panel);
    layout();



    function renderBadge() {
        // Chế độ --show vẫn vẽ bảng điều khiển đầy đủ.
        if (!liteMode) {
            if (!badge.isConnected) document.documentElement.appendChild(badge);
            drawStats();
            putText(clockNode, fmtClock(elapsedSec()));
        }
        const pct = !idle() && currentStatus.match(/(?:^|· )(\d{1,3}%)(?:\s|$)/);
        const wait = !idle() && currentStatus.match(/^Chờ lượt tiếp theo · (\d+:\d{2})$/);
        const error = errTagText().replace(/^\s*·\s*/, '');
        const phases = liteMode ? null : showBadgeStages();
        const title = currentStep==='Đang gửi tim' && pct?.[1]==='100%' ? 'Chờ web xác nhận' : currentStep;
        putText(stepNode, editing ? 'Đang sửa video' : stopped ? 'Đã tạm dừng' : wait ? 'Chờ lượt tiếp theo' : title);
        putText(metricNode, pct?.[1] || wait?.[1] || '');
        if (liteMode) {
            putText(errorNode, error);
            return;
        }
        metricNode.hidden = !metricNode.textContent;
        let detail = currentStatus;
        if (pct) {
            const stage = currentStatus.match(/\((\d+\/\d+)\)/);
            detail = '@' + USER + (stage && !phases ? '  ·  Bước ' + stage[1] : '');
            if (currentStatus.includes('Xử lý lâu')) detail += '  ·  Xử lý lâu';
        } else if (wait) {
            detail = '@' + USER + (currentStep.includes('sau khi gửi') ? '  ·  Web báo đã gửi' :
                report.turnCounted ? '  ·  Đã tính lượt · Chưa có biên nhận' : '  ·  Chưa xác nhận lượt mới');
        }
        putText(statusNode, idle() ? '@'+USER+' · Tạm ngưng thao tác' : detail);
        putText(errorNode, error);
        errorNode.hidden = !error;
        track.hidden = !pct;
        if (pct && fillNode.style.width !== pct[1]) fillNode.style.width = pct[1];

        const last = logs[logs.length - 1];
        if (renderedLog === last) return;
        renderedLog = last;
        logNode.hidden = !last;
        const fragment = document.createDocumentFragment();
        for (const item of logs) {
            const row = badgeNode(fragment, 'div', 'row ' + item.type);
            badgeNode(row, 'span', 'time', fmtMMSS(item.elapsed));
            badgeNode(row, 'span', 'dot');
            badgeNode(row, 'span', 'entry', item.text);
        }
        logNode.replaceChildren(fragment);
    }

    renderBadge();

    // ================= STORAGE =================
    // Chỉ giữ mốc trong tài liệu hiện tại. Sau F5, đọc lại đồng hồ thực trên trang.
    function setDeadline(t) { deadline = t; }

    // Không chia sẻ đồng hồ thử lại giữa các lần tải hoặc giữa các tab.
    function storedBreakUntil() { return memBreakUntil; }
    function storedBreakTried() { return memBreakTried; }
    function setBreakUntil(t) { memBreakUntil = t || 0; }
    function setBreakTried(t) { memBreakTried = t || 0; }
    function clearBreakState() { memBreakUntil = memBreakTried = 0; }

    // ================= ĐẾM LỖI RIÊNG TỪNG BƯỚC =================
    function loadStepErrors() {
        const result = {};
        const merge = (obj) => {
            if (!obj || typeof obj !== 'object') return;
            for (const [k, v] of Object.entries(obj)) {
                const num = Number(v);
                if (k && Number.isFinite(num) && num > 0) {
                    if (!result[k] || num > result[k]) result[k] = num;
                }
            }
        };
        try {
            const raw = localStorage.getItem(errMapKey);
            if (raw) merge(JSON.parse(raw));
        } catch {}
        try {
            const raw = sessionStorage.getItem(errMapKey);
            if (raw) merge(JSON.parse(raw));
        } catch {}
        // Không lấy lại lỗi gửi hoặc lỗi nghỉ từ bản cũ hoặc tab khác, kể cả khi storage chỉ đọc.
        delete result.send;
        delete result.break;
        merge(memStepErrors);
        return result;
    }

    function saveStepErrors(obj) {
        const clean = {};
        if (obj && typeof obj === 'object') {
            for (const [k, v] of Object.entries(obj)) {
                const num = Number(v);
                if (k && Number.isFinite(num) && num > 0) clean[k] = num;
            }
        }
        memStepErrors = { ...clean };
        delete clean.send;
        delete clean.break; // Hai bộ đếm này chỉ tồn tại đến khi tải lại.
        const raw = JSON.stringify(clean);
        const empty = Object.keys(clean).length === 0;
        try {
            if (empty) localStorage.removeItem(errMapKey);
            else localStorage.setItem(errMapKey, raw);
        } catch {}
        try {
            if (empty) sessionStorage.removeItem(errMapKey);
            else sessionStorage.setItem(errMapKey, raw);
        } catch {}
    }

    function clearStepErrors() {
        const cur = loadStepErrors();
        if (Object.keys(cur).length === 0 && Object.keys(memStepErrors).length === 0) return;
        saveStepErrors({});
    }

    function clearStepKeys(keys) {
        const cur = loadStepErrors();
        let changed = false;
        for (const k of keys) {
            if (cur[k]) {
                delete cur[k];
                changed = true;
            }
        }
        if (changed) saveStepErrors(cur);
    }

    function clearStepError(stepKey) {
        clearStepKeys([stepKey]);
    }

    function bumpStepError(stepKey, reason = '') {
        if (reloadScheduled) return true;
        const cur = loadStepErrors();
        plus('errors');
        const count = (cur[stepKey] || 0) + 1;
        cur[stepKey] = count;

        saveStepErrors(cur);
        if (count >= MAX_ERROR_RETRIES) {
            const label = stepKey === 'break' ? 'Lỗi dịch vụ' : 'Lỗi bước ' + stepName(stepKey);
            const message = label + ' ' + count + '/' + MAX_ERROR_RETRIES;
            setStep('Tải lại trang', message + ' · Đang tải lại...', 'err');
            reloadPage(message, 800);
            return true;
        }
        if (reason) logOnce(`${reason} (lỗi bước ${stepName(stepKey)}: ${count}/${MAX_ERROR_RETRIES})`, 'warn');
        return false;
    }

    function errTagText() {
        const errs = loadStepErrors();
        const entries = Object.entries(errs).filter(([, v]) => v > 0);
        if (!entries.length) return '';
        entries.sort((a, b) => b[1] - a[1]);
        const [topKey, topCount] = entries[0];
        let text = ` · Lỗi ${stepBadge(topKey)} ${topCount}/${MAX_ERROR_RETRIES}`;
        if (entries.length > 1) text += ` +${entries.length - 1}`;
        return text;
    }

    function reloadPage(reason, delay = 300) {
        if (reloadScheduled) return true;

        // Một trang đã mở đủ 3 giây luôn được tải lại ngay theo độ trễ yêu cầu.
        // performance.now() không bị ảnh hưởng khi đồng hồ hệ thống thay đổi.
        const uptime = Math.max(0, performance.now() - pageStartAt);
        let gapLeft = 0;
        if (uptime < RELOAD_GAP_MS) {
            try {
                const last = Number(sessionStorage.getItem(reloadKey));
                const age = Date.now() - last;
                if (Number.isFinite(last) && last > 0 && age >= 0 && age < RELOAD_GAP_MS) {
                    gapLeft = RELOAD_GAP_MS - Math.max(uptime, age);
                }
            } catch {}
        }
        const wait = Math.max(delay, Math.ceil(gapLeft));
        reloadScheduled = true;
        setDeadline(0);
        clearBreakState();
        clearStepErrors();
        if (reason) addLog(reason, 'info');
        if (gapLeft > delay) {
            updateStatus('Đã lên lịch tải lại sau ' + Math.ceil(wait / 1000) + ' giây', 'info');
        } else {
            updateStatus('Đang tải lại trang...');
        }
        reloadTask=setTimeout(() => {
            reloadTask=null;
            if(idle() || !active){reloadScheduled=false;return}
            countReload();
            try { sessionStorage.setItem(reloadKey, String(Date.now())); } catch {}
            location.reload();
        }, wait);
        return true;
    }

    // ================= HÀM HỖ TRỢ DOM =================
    function visible(el) {
        if (!el?.isConnected || el.closest('[hidden], [inert], [aria-hidden="true"]')) return false;
        if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
        const r = el.getBoundingClientRect();
        const css = getComputedStyle(el);
        return r.width > 5 && r.height > 5 && css.display !== 'none' &&
            css.visibility === 'visible' && css.opacity !== '0';
    }

    function enabled(el) {
        if (!visible(el) || el.closest(':disabled, [aria-disabled="true"], [aria-busy="true"]') ||
            getComputedStyle(el).pointerEvents === 'none') return false;
        if (el.matches('a[href]') && !el.getAttribute('href').startsWith('#')) return false;
        return true;
    }

    function countdown(text) {
        const t = compactDigits(tidyStats(text));
        const re = /(?:send again in|unlock(?:s)? in|try again in|come back in|available in|next free turn in|next turn in|free turn in|next likes for\s+@[\w.]+(?:\s+in)?|more likes for\s+@[\w.]+(?:\s+unlock\s+in)?|gửi lại sau|mở khóa sau)\s*[:\-]?\s*(?:(\d{1,2})\s*:\s*)?(\d{1,3})\s*:\s*([0-5]\d)(?![\d:])/gi;
        let seconds = null;
        for (const m of t.matchAll(re)) {
            if (m[1] && +m[2] >= 60) continue;
            const n = Number(m[1] || 0) * 3600 + Number(m[2]) * 60 + Number(m[3]);
            if (n >= 0 && n <= 24 * 3600) seconds = Math.max(seconds ?? 0, n);
        }
        return seconds;
    }

    // KHÔNG dùng .animate-pulse / .animate-spin vì chấm xanh "Service online" có animation
    function hasRealLoader() {
        if (document.readyState === 'loading') return true;
        const nodes = document.querySelectorAll('[role="progressbar"], [aria-busy="true"], .spinner, .loader, .skeleton');
        for (const n of nodes) {
            if (visible(n)) return true;
        }
        return false;
    }

    function findInput() {
        const fields = [...document.querySelectorAll('input')].filter(el => {
            if(!visible(el) || !/^(?:text|search|url)?$/i.test(el.type) || el.readOnly) return false;
            const hint=[el.placeholder,el.name,el.id,el.getAttribute('aria-label')].join(' ');
            return /tiktok\.com\/@|(?:video|clip|tiktok)[\s_-]*(?:url|link)|(?:url|link)[\s_-]*(?:video|clip|tiktok)|paste (?:the |your )?(?:url|link)|dán (?:link|liên kết)/i.test(hint) ||
                (el.type==='url' && /video|clip|tiktok/i.test(read(el.closest('form') || el.parentElement)));
        });
        return fields.length===1 ? fields[0] : null;
    }

    function searchButton(input) {
        const form=input.closest('form');
        const action=/^(?:find|search|preview|next|start|go|continue|check|look up|fetch|load|submit|tìm|kiểm tra)(?: (?:my |the |your |this )?(?:tiktok )?(?:video|clip|link|url))?[\s!→›»]*$/i;
        let scope=input.parentElement;
        for(let i=0;scope && i<7 && scope!==document.body;i++,scope=scope.parentElement){
            const list=[...scope.querySelectorAll(buttonSelector)].filter(b=>visible(b) && !b.matches('a[href]'));
            const matched=list.filter(b=>confirmLabel.test(label(b)) || action.test(label(b)));
            if(matched.length) return matched.length===1 && enabled(matched[0]) ? matched[0] : null;
            // TikFollowers có thể chỉ dùng biểu tượng mũi tên, bên cạnh nút dán.
            const arrows=list.filter(b=>!label(b) && b.querySelector?.('svg.lucide-arrow-right,svg.lucide-chevron-right,[data-icon="arrow-right"],[data-icon="arrowRight"]'));
            if(arrows.length===1 && enabled(arrows[0]))return arrows[0];
            if(scope===form){
                const submits=list.filter(b=>b.type==='submit');
                if(submits.length===1 && enabled(submits[0]) && !/log in|sign in|subscribe|notify|login|password/i.test(label(submits[0])))return submits[0];
                break;
            }
        }
        return null;
    }

    // Nếu trang chỉ hiện tên chủ video, cần có lần tra cứu chính link này trong tab.
    let submitted=false;
    function linkedVideos(scope,text) {
        // querySelectorAll chỉ tìm con, trong khi ID có thể ở chính khung xác nhận.
        const ownId = scope.getAttribute?.('data-video-id') || scope.getAttribute?.('data-aweme-id');
        const ids=[...text.matchAll(/\/video\/(\d{15,22})\b/g)].map(m=>m[1]);
        if (ownId) ids.push(ownId);
        for(const el of scope.querySelectorAll('a[href*="/video/"],[data-video-id],[data-aweme-id]')){
            if(!visible(el))continue;
            const id=el.getAttribute('data-video-id') || el.getAttribute('data-aweme-id') ||
                el.getAttribute('href')?.match(/\/video\/(\d{15,22})\b/)?.[1];
            if(id)ids.push(id);
        }
        return ids;
    }
    function videoMatches(scope,text){
        const ids=linkedVideos(scope,text);
        if(ids.length) return ids.every(id=>id===VIDEO_ID);
        return submitted || !!report.pending || Date.now()-(report.lastReceipt||0)<900000 && !!report.lastReceipt;
    }
    function confirmButton(){
        const buttons=[...document.querySelectorAll(buttonSelector)]
            .filter(b=>!b.matches('a[href]') && confirmLabel.test(label(b)) && enabled(b));
        if(buttons.length!==1)return null;
        const b=buttons[0];
        for(let box=b.parentElement;box;box=box.parentElement){
            const line=read(box);
            const authors=handles(line).filter(u=>u!=='username');
            if(authors.length){
                if(!authors.every(u=>u===USER) || !/\blikes?\b/i.test(line))return null;
                const ids=linkedVideos(box,line);
                return (ids.length ? ids.every(id=>id===VIDEO_ID) : submitted) ? b : null;
            }
            if(box===document.body || line.length>3500)break;
        }
        return null;
    }

    function fill(input) {
        try { input.focus(); } catch {}
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, VIDEO_URL);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    const retryLabel=/^(?:(?:please\s+)?(?:try again|retry|try once more|run again|restart|thử lại|chạy lại)(?:\s+now)?|try sending again|send again)[\s.!→›»↻⟳]*$/i;
    function findRetryButton(scope=document) {
        const matches=[...scope.querySelectorAll(buttonSelector)].filter(b=>
            !b.matches('a[href]') && retryLabel.test(label(b)) && visible(b));
        return matches.length===1 ? matches[0] : null;
    }
    function markAttempt(now,kind='lookup') {
        report.pending=now;
        report.pendingKind=kind;
        report.awaitTurn=kind==='send'?now:0;
        report.turnCounted=false;
        report.timerSeen=0;
        report.awaitAmount=0;
        if(kind==='send')plus('clicked',1,now);
        dirty=true;flush();
    }
    function retryService(now,paused,retry,input,modal) {
        loadingState=null;
        unknownSince=readySince=limitSince=returnSince=0;
        const title=paused?'Web tạm nghỉ':'Lỗi dịch vụ';
        const tried=storedBreakTried();
        if(tried && now-tried<RETRY_RESPONSE_MS){
            setStep('Chờ phản hồi thử lại','Đã bấm thử lại · Chờ web phản hồi');
            return 500;
        }
        const until=storedBreakUntil() || now+BREAK_WAIT;
        if(!storedBreakUntil()) {
            setBreakUntil(until);
            setStep(title,'Chờ 5 giây rồi thử lại','warn');
        }
        if(now<until) return showBreakWait(until,now,title);
        const field=input && enabled(input) ? input : null;
        if(field && field.value.trim() && parseVideo(field.value)?.url!==VIDEO_URL){
            setStep('Kiểm tra video','Link hiện tại khác video đã chọn','warn');
            return 1500;
        }
        if(!modal && !retry && field && !field.value.trim()){
            if(!filled || now-fillAt>=3000){
                if(filled && bumpStepError('submit','Ô nhập chưa nhận link'))return 10000;
                filled=true;fillAt=now;fill(field);
                setStep('Nhập lại link video','Đã điền lại link sau lỗi dịch vụ');
            }
            return 800;
        }
        const confirm=!modal && !retry && !input ? confirmButton() : null;
        const target=retry || (!modal && field ? searchButton(field) : confirm);
        if(target && enabled(target)){
            if(!field && submitted && !videoMatches(document.body,read(document.body))){
                setStep('Kiểm tra video','ID video không khớp · Tạm ngưng thử lại','warn');
                return 1500;
            }
            if(bumpStepError('break','Dịch vụ vẫn báo lỗi'))return 10000;
            // Xóa cờ của lần trước để form hoặc màn xác nhận vừa quay lại chạy ngay.
            filled=searched=sent=false;
            fillAt=searchAt=sentAt=0;
            if(!retry){
                submitted=true;
                if(confirm){sent=true;sentAt=now;}
                else {searched=true;searchAt=now;}
            }

            lastAction=now;
            setBreakTried(now);setBreakUntil(now+BREAK_WAIT);
            target.click();
            if(submitted)markAttempt(now,confirm?'send':retry?'retry':'lookup');
            setStep('Thử lại','Đã bấm '+(label(target)||'nút tìm video'),'info');
            return 600;
        }
        if(bumpStepError('break','Chưa có nút thử lại khả dụng'))return 10000;
        setBreakUntil(now+BREAK_WAIT);
        return showBreakWait(storedBreakUntil(),now,title);
    }

    function resetActionState() {
        filled = false; fillAt = 0;
        searched = false; searchAt = 0;
        submitted = false;
        loadingState = null;
    }

    function showWait(now, visibleTimer = false) {
        let n;
        if (previousSeconds !== null && previousSeconds > 0 && (visibleTimer || now - changedAt < 1500)) {
            n = previousSeconds;
        } else {
            n = Math.max(0, Math.ceil((deadline - now) / 1000));
        }
        updateStatus(`Chờ lượt tiếp theo · ${fmtMMSS(n)}`);
        return document.hidden ? Math.min(15_000, Math.max(1000, n * 1000)) : 1000;
    }

    function showBreakWait(until, now, prefix = 'Web tạm nghỉ') {
        const n = Math.max(0, Math.ceil((until - now) / 1000));
        const errs = loadStepErrors();
        const b = errs.break || 0;
        const tag = b > 0 ? ` (lỗi nghỉ ${b}/${MAX_ERROR_RETRIES})` : '';
        updateStatus(`${prefix} · Chờ ${fmtMMSS(n)} rồi thử lại${tag}`);
        return document.hidden ? 1000 : 500;
    }

    // ================= VÒNG LẶP CHÍNH =================
    function step() {
        if (idle() || reloadScheduled) return 10000;
        if (!validPage() || !document.body) {
            loadingState = null;
            setStep('Tạm dừng', 'Ngoài trang công cụ · Tạm dừng');
            return 5000;
        }

        const now = Date.now();
        const text = tidyStats(read(document.body));

        if(text.toLowerCase().includes('@'+USER) && videoMatches(document.body,text)) profileCount(text);
        const dialogs = [...document.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"]')].filter(visible);
        const modal=dialogs[0];
        const retryButton=findRetryButton(modal || document);
        const isServiceMessage = /service (?:is )?(?:temporarily )?unavailable|delivery service is busy|under maintenance right now|please try again in a few minutes|try again later|something went wrong|network error|request (?:failed|timed out)|failed to (?:fetch|send|load)|could(?:n't|n’t| not) (?:send|load|process|find)|unable to (?:send|load|process)|no response|unexpected error|server error|error occurred|please try again[.!]|không có phản hồi|đã xảy ra lỗi|tạm thời không khả dụng/i;
        const temporaryBreak = /deliveries are paused|taking a short break|taking a quick break|service is paused/i;
        const human=/verify you are human|checking your browser|security check|xác minh bạn là người|xem thêm nội dung|complete the captcha|confirm you are human/i;
        const retryDialog=dialogs.length===1 && retryButton && (isServiceMessage.test(read(modal)) || temporaryBreak.test(read(modal)));
        if ((modal && !retryDialog) || human.test(text)) {
            loadingState = null;
            if (typeof capturePopupInfo === 'function') capturePopupInfo(modal, human, text);
            setStep('Xác minh / Popup', 'Có hộp thoại hoặc yêu cầu xác minh · Chờ xử lý', 'warn');
            return 4000;
        }

        // ---- ĐỌC TRẠNG THÁI ----
        const seconds = countdown(text);
        const receipt=receiptForVideo(text);
        const done=!!receipt;
        // Một số giao diện tách chữ thành nhiều span hoặc chèn ký tự vô hình.
        const readyText = text.replace(/[\u200B-\u200D\u2060\uFEFF]/g, '');
        const readyToSend = /next\s*turn\s*is\s*open|you\s*can\s*send\s*again\s*now/i.test(readyText) ||
            (previousSeconds !== null && /\bgo for it\b/i.test(readyText));
        const limitText = /has used this tool in the last 15 minutes|had a turn within the last 15 minutes|(?:you can )?send again in|unlock(?:s)? in|next (?:free )?turn in|come back in a few minutes/i.test(text);

        const inputProbe = findInput();
        const liveForm = inputProbe && enabled(inputProbe);
        const paused = temporaryBreak.test(text);
        const serviceError = !done && !readyToSend && !limitText && (isServiceMessage.test(text) || !!retryButton);

        // =====================================================
        // 1) ĐỒNG HỒ ĐẾM NGƯỢC TRÊN WEB
        // =====================================================
        const previouslyConfirmed=report.total.ok;
        checkResult(text,now,paused,serviceError,seconds,receipt);
        if (seconds > 0) {

            loadingState = null;
            unknownSince = readySince = limitSince = 0;
            clearTurnReload();
            clearBreakState();
            clearStepErrors();

            if (seconds !== previousSeconds) {
                if (previousSeconds === null) {
                    resetActionState();
                    sent = false;
                    sentAt = terminalAt = 0;
                    addLog('Phát hiện đồng hồ web: ' + fmtMMSS(seconds), 'info');
                }
                previousSeconds = seconds;
                changedAt = now;
                const target = now + seconds * 1000 + 500;
                if (!deadline || Math.abs(target - deadline) > 800) setDeadline(target);
            }
            setStep(
                done ? 'Chờ đồng hồ (sau khi gửi)' : 'Chờ đồng hồ (giới hạn theo trang)',
                'Đang đồng bộ theo đồng hồ web...'
            );
            return showWait(now, true);
        }
        // Không khôi phục 15 phút từ lịch sử. Chỉ dùng dự phòng sau xác nhận mới.
        if(done && !deadline && report.total.ok>previouslyConfirmed && seconds===null && !readyToSend && !readySince){
            setDeadline(now+900000);
        }
        if(/access denied|temporarily blocked|too many requests/i.test(text)){
            setStep('Trang đang giới hạn','Đợi trang gỡ giới hạn · Không thao tác','warn');
            return 10000;
        }

        // =====================================================
        // 2) TẠM NGHỈ NGẮN / LỖI DỊCH VỤ (5 GIÂY)
        // =====================================================
        if(!readyToSend && seconds!==0 && !done && !limitText && (paused || serviceError)){
            return retryService(now,paused,retryButton,inputProbe,modal);
        }
        if(storedBreakUntil() || storedBreakTried())clearBreakState();
        if(deadline>now && !readyToSend && seconds!==0){
            setStep(done?'Chờ đồng hồ (sau khi gửi)':'Chờ đồng hồ (giới hạn theo trang)','Đang chờ theo giờ của lượt này');
            return showWait(now);
        }

        // Sau khi nhận đồng hồ, giữ riêng trạng thái chờ. Không xét nút cũ,
        // phần trăm quảng cáo hoặc spinner trước khi xử lý xong việc chuyển lượt.
        const observedTimer = previousSeconds !== null;
        const clockEnded = deadline > 0 && now >= deadline;
        const openTurn = readyToSend || seconds === 0 || clockEnded || readySince > 0;

        if (openTurn && !liveForm) {
            loadingState = null;
            limitSince = 0;
            if (turnReloaded) {
                if(!unknownSince)unknownSince=now;
                if(now-unknownSince>=UNKNOWN_TIMEOUT_MS){
                    unknownSince=now;
                    if(bumpStepError('load','Chưa thấy ô nhập sau khi tải lại'))return 10000;
                }
                setStep('Chờ biểu mẫu', 'Đã tải lại một lần · Chờ web hiện ô nhập');
                return 1000;
            }
            if (!readySince) {
                readySince = now;
                sent = false;
                sentAt = 0;
                resetActionState();
                clearStepErrors();
                if (deadline) setDeadline(0);
                addLog(readyToSend ? 'Web đã mở lượt mới' : 'Đồng hồ đã hết giờ', 'ok');
                setStep('Hết giờ chờ', 'Tự tải lại sau 1,5 giây nếu chưa có ô nhập');
            }
            const left = READY_WAIT_MS - (now - readySince);
            if (left > 0) return Math.min(500, left);
            try { sessionStorage.setItem(turnReloadKey, String(now)); } catch {}
            reloadPage('Hết giờ → Tải lại để bắt đầu lượt mới', 150);
            return 10000;
        }

        if (liveForm) {
            if (observedTimer || readySince || terminalAt || clockEnded || sent) {
                resetActionState();
                sent = false;
                sentAt = terminalAt = changedAt = 0;
                previousSeconds = null;
                if (deadline) setDeadline(0);
            }
            readySince = 0;
            clearTurnReload();
        }

        // Màn kết quả đôi khi vẫn giữ nút hoặc thanh 100% phía dưới.
        const finished = (done || limitText) && !liveForm;
        const preview = !finished && !liveForm && [...document.querySelectorAll(buttonSelector)]
            .some(b=>!b.matches('a[href]') && confirmLabel.test(label(b)) && visible(b));
        const scanHeading = /(?:tracking down|spotting|looking up|finding|scanning)\s+(?:(?:your|this|the) )?(?:@|video|clip|https:)/i.exec(text);
        const sendHeading = /your likes are flying|sending likes (?:to|for)|getting (?:the )?likes ready|launching your likes|preparing (?:the )?likes/i.exec(text);
        const scanText = !!scanHeading || lookupHints.some(re=>re.test(text));
        const sendText = !!sendHeading || /nearly done,?\s*hang tight|flying to @/i.test(text);
        const progressText = (sendHeading || scanHeading) ? text.slice((sendHeading || scanHeading).index) : text;
        const pct = progressText.match(/\b(100|[1-9]?\d)\s*%/);
        const progressPct = pct ? pct[1] + '%' : '';
        const stepMatch = phaseNumber(text);
        const stepNum = stepMatch ? stepMatch[1] + '/4' : '';
        const hasProgress = !!pct && (scanText || sendText || (!liveForm && !preview && (searched || sent)));
        const loading = !finished && (scanText || sendText || hasProgress || (!liveForm && !preview && hasRealLoader()));
        if(!preview || loading)confirmMissingSince=0;
        if(!liveForm || loading)searchMissingSince=0;
        if(!loading && loadingState){
            // Form hiện lại sau khi quét là một phản hồi mới.
            if(liveForm){searched=filled=sent=false;searchAt=fillAt=sentAt=0;}
            if(preview && sent && loadingState.key==='send')returnSince=now;
            loadingState=null;
        }
        if(!preview) returnSince=0;

        if(preview && !loading){
            unknownSince=readySince=limitSince=0;
            clearStepKeys(['submit','scan','load']);
            const retrying=sent;
            if(sent){
                const left=returnSince ? BREAK_WAIT-(now-returnSince) : SCAN_FREEZE_MS-(now-sentAt);
                if(left>0){
                    setStep('Chờ sau xác nhận','Chờ phản hồi · Kiểm tra lại sau '+Math.ceil(left/1000)+'s');
                    return Math.min(1000,left);
                }
            }
            const button=confirmButton();
            if(!button){
                if(!confirmMissingSince)confirmMissingSince=now;
                if(now-confirmMissingSince>=UNKNOWN_TIMEOUT_MS){
                    confirmMissingSince=now;
                    if(bumpStepError('unknown','Màn xác nhận chưa sẵn sàng'))return 10000;
                }
                setStep('Kiểm tra video','Chờ đúng video và nút gửi khả dụng · Chưa bấm');
                return 2000;
            }
            confirmMissingSince=0;
            clearStepError('unknown');
            if(retrying && bumpStepError('confirm','Đã bấm gửi nhưng web chưa phản hồi'))return 10000;
            if(!retrying)clearStepError('confirm');
            submitted=sent=true;sentAt=lastAction=now;returnSince=0;
            button.click();
            markAttempt(now,'send');
            setStep(retrying?'Thử gửi lại':'Xác nhận gửi tim','Đã bấm gửi · Video …'+VIDEO_ID.slice(-6)+' · @'+USER,'info');
            return 1400;
        }

        if(liveForm && !loading){
            unknownSince=readySince=limitSince=0;
            if(searched && now-searchAt<12000){
                setStep('Tìm video','Đã gửi link · Chờ phản hồi');
                return 1200;
            }
            const retrySearch=searched;
            if(retrySearch){
                searched=false;
                if(bumpStepError('submit','Đã bấm tìm nhưng chưa có phản hồi'))return 10000;
                lastAction=now;
            }
            const val=inputProbe.value.trim();
            if(!val){
                if(!filled || now-fillAt>=3000){
                    if(filled && bumpStepError('submit','Ô nhập chưa nhận link'))return 10000;
                    filled=true;fillAt=lastAction=now;
                    setStep('Nhập link video','@'+USER+' · '+VIDEO_ID);
                    fill(inputProbe);
                }
                return 800;
            }
            if(parseVideo(val)?.url!==VIDEO_URL){
                setStep('Link khác video đã chọn','Kiểm tra ô nhập hoặc đổi link trong mục Video','warn');
                return 2000;
            }
            const button=searchButton(inputProbe);
            const form=inputProbe.closest('form');
            const canSubmit=!button && form && typeof form.requestSubmit==='function' &&
                !form.querySelector('button,input[type="submit"],[role="button"]') &&
                new URL(form.action || location.href,location.href).origin===location.origin;
            if(!button && !canSubmit){
                if(!searchMissingSince)searchMissingSince=now;
                if(now-searchMissingSince>=UNKNOWN_TIMEOUT_MS){
                    searchMissingSince=now;
                    if(bumpStepError('unknown','Nút tìm video chưa sẵn sàng'))return 10000;
                }
                setStep('Tìm video','Chờ nút tra cứu khả dụng');
                return 1000;
            }
            searchMissingSince=0;
            clearStepError('unknown');
            searched=submitted=true;
            searchAt=lastAction=now;
            if(button)button.click();else form.requestSubmit();
            markAttempt(now);
            setStep('Tìm video',(retrySearch?'Đã bấm tìm lại ':'Đã bấm tìm ')+'@'+USER+' · …'+VIDEO_ID.slice(-6),'info');
            return 1200;
        }

        // =====================================================
        // 6) ĐANG QUÉT / ĐANG GỬI TIM / ĐANG TẢI
        // =====================================================
        if (loading) {
            unknownSince = 0;
            readySince = 0;
            limitSince = 0;

            const isPostSend = sendText || (sent && !scanText);
            const loadKey = isPostSend ? 'send' : (scanText || hasProgress ? 'scan' : 'load');
            const timeout = loadKey === 'load' ? MAX_LOADING_MS : SCAN_FREEZE_MS;
            const percent = pct ? Number(pct[1]) : -1;
            const stage = stepMatch ? Number(stepMatch[1]) : -1;

            if (loadingState?.key !== loadKey) {
                loadingState = { key: loadKey, percent, stage, since: now };
                if (isPostSend) clearStepKeys(['submit', 'confirm', 'load']);
                else if (loadKey === 'scan') clearStepKeys(['submit', 'load']);
                else clearStepError('submit');
                addLog(isPostSend ? 'Bắt đầu gửi tim (đang xử lý...)' :
                    (loadKey === 'scan' ? 'Bắt đầu quét video' : 'Đang tải trang...'), 'info');
            } else if (percent > loadingState.percent || stage > loadingState.stage) {
                // Bỏ qua thay đổi của mẹo, quảng cáo và các phần chữ ngoài thanh tiến độ.
                loadingState.percent = Math.max(loadingState.percent, percent);
                loadingState.stage = Math.max(loadingState.stage, stage);
                loadingState.since = now;
                clearStepError(loadKey);
            }

            if (now - loadingState.since >= timeout) {
                const reason = loadKey === 'load' ? 'Trang tải quá lâu, chưa thấy tiến độ' :
                    (isPostSend ? 'Gửi tim bị kẹt' : 'Quét video bị kẹt');
                if (bumpStepError(loadKey, reason)) return 10000;
                loadingState.since = now;
            }

            const errCount = loadStepErrors()[loadKey] || 0;
            const errTag = errCount > 0 ? ` (lỗi ${stepBadge(loadKey)} ${errCount}/${MAX_ERROR_RETRIES})` : '';
            const slow = errCount > 0;

            setStep(
                loadKey === 'send' ? 'Đang gửi tim' : (loadKey === 'scan' ? 'Đang quét video' : 'Đang tải trang'),
                `${loadKey === 'send' ? 'Web đang chuẩn bị tim' : (loadKey === 'scan' ? 'Đang quét' : 'Đang tải dữ liệu trang')}${progressPct ? ' · ' + progressPct : ''}${stepNum ? ' (' + stepNum + ')' : ''}${slow ? ' · Xử lý lâu' : ' · Chờ...'}${errTag}`
            );
            return 2000;
        }

        if (now - lastAction < 800) return 800;

        // =====================================================
        // 7) MÀN GIỚI HẠN CHƯA KỊP HIỆN SỐ ĐẾM NGƯỢC
        // =====================================================
        if (limitText && !done) {
            unknownSince = 0;

            if (!limitSince) {
                limitSince = now;
                addLog('Đang chờ đồng hồ giới hạn hiện trên trang...', 'info');
            }

            if (now - limitSince < LIMIT_GRACE_MS) {
                setStep('Chờ đồng hồ hiện', `Đang chờ số đếm ngược (${Math.ceil((LIMIT_GRACE_MS - (now - limitSince)) / 1000)}s)...`);
                return 500;
            }

            return reloadPage('Màn giới hạn không hiện đồng hồ sau 8s → Tải lại trang', 200);
        } else {
            limitSince = 0;
        }

        // =====================================================
        // 8) MÀN DONE KHÔNG CÒN ĐỒNG HỒ
        // =====================================================
        if (done) {
            unknownSince = 0;
            limitSince = 0;
            clearBreakState();
            setDeadline(0);
            clearStepErrors();

            if (!terminalAt) {
                terminalAt = now;
                addLog('Màn hình Done không còn đồng hồ → chuẩn bị tải lại', 'info');
            }
            if (now - terminalAt < 2500) {
                setStep('Đã gửi', 'Đã gửi · Chờ 2.5s rồi tải lại trang...');
                return 500;
            }
            return reloadPage('Hoàn tất màn Done → Tải lại trang cho lượt tiếp theo', 200);
        }

        // =====================================================
        // 9) KHÔNG NHẬN DIỆN ĐƯỢC TRẠNG THÁI
        // =====================================================
        if (!unknownSince) unknownSince = now;
        if (now - unknownSince > UNKNOWN_TIMEOUT_MS) {
            unknownSince = now;
            const reason = 'Trang đứng yên không rõ trạng thái';
            plus('errors');
            setStep('Tải lại trang', reason, 'err');
            reloadPage(reason);
            return 10000;
        }

        setStep(
            searched ? 'Chờ phản hồi' : 'Chờ biểu mẫu',
            searched ? 'Đã thao tác · Chờ web phản hồi' : 'Chờ biểu mẫu TikTok / đang chuyển cảnh...'
        );
        return 2000;
    }

    function schedule(delay) {
        if (!active || idle() || performance.now() + delay >= due) return;
        clearTimeout(timer);
        due = performance.now() + delay;
        timer = setTimeout(() => {
            due = Infinity;
            try {
                schedule(step());
            } catch (error) {
                console.warn('[nhtmod]', error);
                addLog(`Lỗi: ${error?.message || error}`, 'err');
                setStep('Lỗi script', 'Kiểm tra lại sau 5 giây', 'err');
                schedule(5_000);
            }
        }, delay);
    }

    function run() {
        report=loadJSON(reportKey,report);
        upgradeTurns();
        active = true;
        lastTick=idle()?null:Date.now();
        try { localStorage.removeItem(key); } catch {} // Bỏ mốc cũ của bản Tim v1.
        deadline=0; previousSeconds=null; readySince=changedAt=0;
        addLog(`Bắt đầu trên ${location.hostname}`, 'ok');
        observer.observe(document.body, {
            subtree: true, childList: true, characterData: true,
            attributes: true, attributeFilter: ['hidden', 'disabled', 'aria-disabled', 'aria-busy']
        });
        schedule(350);
    }

    function start() {
        if (request || active || !validPage()) return;
        if (!navigator.locks?.request) {
            run();
            return;
        }
        setStep('Chờ khóa tab', 'Chờ quyền chạy · Có thể đang mở tab khác cùng trang', 'warn');
        request = new AbortController();
        navigator.locks.request(key, { signal: request.signal }, () => new Promise(resolve => {
            releaseLock = resolve;
            run();
        })).catch(err => {
            if (err.name !== 'AbortError') {
                addLog('Không khóa được tab · Đã tạm dừng', 'err');
                setStep('Tạm dừng', 'Không khóa được tab');
            }
        });
    }

    const observer = new MutationObserver(() => schedule(liteMode || document.hidden ? 900 : 250));

    setInterval(() => {
        if (!active) return;
        accountTime();
        if(dirty && elapsedSec()%10===0) flush();
        renderBadge();
        if(idle())return;
        // Đánh thức vòng lặp khi hết giờ, không tạo thêm lượt chạy song song.
        if (!reloadScheduled && previousSeconds !== null && deadline && Date.now() >= deadline) schedule(0);
    }, 1000);

    window.addEventListener('pagehide', () => {
        if(active){accountTime();flush();}
        stopPending();
        active = false;
        clearTimeout(timer);
        due = Infinity;
        observer.disconnect();
        request?.abort();
        request = null;
        releaseLock?.();
        releaseLock = null;
    });
    window.addEventListener('pageshow', start);
    document.addEventListener('visibilitychange', () => {if(active){accountTime();flush()}schedule(100)});
    window.addEventListener('focus', () => schedule(100));

    if (document.body) start();
    else document.addEventListener('DOMContentLoaded', start, { once: true });
})();



