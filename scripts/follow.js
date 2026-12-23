// ==UserScript==
// @name         Auto TikTok Free Followers - nhtmod v1
// @namespace    http://tampermonkey.net/
// @version      1
// @author       nhtmod
// @description  TikFollowers & TikFames • Theo dõi tiến độ quét và gửi riêng, chỉ báo kẹt khi tiến độ ngừng thay đổi.
// @match        https://tikfollowers.com/free-tiktok-followers*
// @match        https://tikfames.com/free-tiktok-fans*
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
    const DEFAULT_USER = 'nhtzxje.711';
    const BREAK_WAIT = 5_000;           // chờ 5 giây rồi bấm lại khi lỗi/tạm nghỉ
    const RETRY_RESPONSE_MS = 2_500;    // chờ phản hồi sau khi bấm Try again
    const CHOOSE_TIMEOUT_MS = 8_000;    // chọn tài khoản quá 8s không chuyển bước = lỗi
    const SCAN_FREEZE_MS = 25_000;      // quét/gửi đứng yên 25s = tính 1 lần lỗi
    const UNKNOWN_TIMEOUT_MS = 20_000;  // không thấy form/trạng thái 20s = tính lỗi bước tải trang
    const LIMIT_GRACE_MS = 8_000;       // chờ 8s cho số đếm ngược kịp hiện trước khi reload
    const MAX_ERROR_RETRIES = 10;       // đủ 10 lần lỗi ở CÙNG MỘT BƯỚC thì reload
    const RELOAD_GAP_MS = 3_000;        // tối thiểu 3s giữa 2 lần reload
    const READY_WAIT_MS = 1_500;        // chờ khi thấy Ready / Your next turn is open
    const MAX_LOADING_MS = 10_000;      // chỉ dành cho màn tải chung không có tiến độ

    const PATHS = {
        'tikfollowers.com': '/free-tiktok-followers',
        'tikfames.com': '/free-tiktok-fans'
    };
    const validPage = () => location.protocol === 'https:' &&
        location.pathname.replace(/\/$/, '') === PATHS[location.hostname];

    const ID = 'nhtmod-tik-v1';
    if (window.top !== window || !validPage() || document.getElementById(ID)) return;

    // R6 • Tùy chọn riêng cho mỗi website. Không gửi dữ liệu ra ngoài.
    const prefKey = ID + ':R6:' + location.hostname;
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
    const validName = v => typeof v === 'string' && /^[a-z0-9_.]{1,24}$/.test(v) && !v.endsWith('.') && /[a-z0-9_]/.test(v);
    const prefs = loadJSON(prefKey, {});
    const USER = validName(prefs.user) ? prefs.user : DEFAULT_USER;
    const reportKey = prefKey + ':' + USER;
    const freshStats = () => ({ok:0, errors:0, reloads:0, ms:0, first:null, last:null});
    const newReport = () => ({ total:freshStats(), daily:{}, events:[], pending:0 });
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
        report.total[field]+=n; daily(t)[field]+=n; dirty=true;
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
    // Tách số của hồ sơ khỏi Amount trên biên nhận. Không suy ra tăng trưởng từ Amount.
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
            const v=lead.match(/^(?:\s|[:·|•✓]|public account|live from tiktok|verified)*(\d[\d,. ]*?)\s*followers(?=$|[^\w]|\d)/i);
            const n=exactNumber(v?.[1]);
            if(n!==null)return n;
        }
        return null;
    }
    function profileCount(text) {
        const clean=tidyStats(text);
        let n=readProfile(clean);
        // Đọc riêng các phần tử nếu web ghép liền username, số và nhãn.
        if(n===null && /following/i.test(clean) && clean.toLowerCase().includes('@'+USER) &&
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
                    if(!/followers/i.test(line) || /amount|delivery/i.test(line))continue;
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
        record('Follower hồ sơ · '+n,'followers');
        flush();
    }
    let lastProfileProbe=-Infinity, receiptNow=null;
    function checkResult(text,now,paused,serviceError) {
        receiptNow=null;
        const clean=tidyStats(text);
        const success=/done!\s*sent to|your followers are on (?:their|the) way|just got a boost|followers (?:were )?sent successfully/i;
        const invalid=paused || serviceError ||
            /had a turn within|has used this tool|come back in a few minutes|give it a few minutes/i.test(clean);
        if(report.pending && (now-report.pending>600000 || invalid)){
            report.pending=0;dirty=true;flush();
        }
        if(invalid || !success.test(clean))return;
        const target=clean.match(/done!\s*sent to\s*@([\w.]+)|@([\w.]+)\s*just got a boost/i);
        const ids=handles(clean);
        if(target ? (target[1]||target[2]).toLowerCase()!==USER : ids.length && !ids.includes(USER))return;
        const amount=clean.match(/amount[\s:·.…-]*(\d[\d,. ]*?)\s*followers(?=$|[^\w]|delivery)/i);
        receiptNow=exactNumber(amount?.[1]);
        if(report.pending){
            report.pending=0;plus('ok');
            report.awaitAmount=now;
            for(const st of [report.total,daily(now)])st.lastAmount=null;
            record('Web xác nhận gửi thành công','ok');dirty=true;
        }
        // Lượt đã ghi nhận mới được cộng 1 lần, kể cả khi Amount hiện trễ.
        if(report.awaitAmount && receiptNow!==null && now>=report.awaitAmount && now-report.awaitAmount<60000){
            for(const st of [report.total,daily(report.awaitAmount)]){
                st.amountSum=(st.amountSum||0)+receiptNow;
                st.amountCount=(st.amountCount||0)+1;
                st.lastAmount=receiptNow;
            }
            report.awaitAmount=0;
            record('Web báo gửi '+receiptNow+' follower','amount');
        }
        flush();
    }
    function exportCSV() {
        const rows=[['Website','Tài khoản','Ngày / giờ','Loại','Chi tiết','Lượt gửi','Lỗi','Tải lại','Giây chạy','Follower đầu','Follower cuối','Chênh lệch','Tổng Amount đọc được','Lượt có Amount','Amount lượt cuối']];
        const row=(label,s)=>rows.push([location.hostname,'@'+USER,label,'Thống kê','',s.ok,s.errors,s.reloads,Math.floor(s.ms/1000),s.first,s.last,s.first==null?'':s.last-s.first,s.amountSum??'',s.amountCount||0,s.lastAmount??'']);
        row('Tổng',report.total);
        for(const date of Object.keys(report.daily).sort())row(date,report.daily[date]);
        for(const [at,kind,text] of report.events)rows.push([location.hostname,'@'+USER,stamp(at),kind,text]);
        const quote=v=>{
            let x=String(v??'');
            if(typeof v==='string' && /^\s*[=+@-]/.test(x))x="'"+x;
            return '"'+x.replace(/"/g,'""')+'"';
        };
        const csv='\uFEFF'+rows.map(r=>r.map(quote).join(',')).join('\r\n');
        const a=document.createElement('a');
        a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
        a.download='AutoTik-'+location.hostname+'-'+USER+'-'+dayKey()+'.csv';
        a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),10000);
    }


    const key = ID + ':' + USER;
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
        submit: 'nhập/tìm tài khoản',
        choose: 'chọn tài khoản',
        scan: 'quét tài khoản',
        confirm: 'xác nhận gửi',
        send: 'đang gửi follower',
        load: 'tải trang',
        unknown: 'chờ biểu mẫu'
    };
    const STEP_BADGE = {
        break: 'nghỉ',
        submit: 'tìm',
        choose: 'chọn',
        scan: 'quét',
        confirm: 'xác nhận',
        send: 'gửi',
        load: 'tải',
        unknown: 'chờ'
    };
    function stepName(k) { return STEP_NAMES[k] || k; }
    function stepBadge(k) { return STEP_BADGE[k] || k; }

    const buttonSelector = 'button, [role="button"], input[type="submit"], input[type="button"], a[href]';
    const scopeSelector = 'form, [role="group"], section, article, main, div';

    const confirmLabel = /^(?:send my followers|get followers now)[\s!→›»]*$/i;
    const normalize = s => (s || '').replace(/\s+/g, ' ').trim();
    const read = el => normalize(el.innerText ?? el.textContent);
    const label = el => read(el) || normalize(el.value) || normalize(el.getAttribute('aria-label'));
    const username = s => s.trim().replace(/^@/, '').toLowerCase();
    const handles = text => (text.match(/@[\w.]+/g) || []).map(username);
    const onlyTarget = text => {
        const ids = handles(text);
        return ids.length > 0 && ids.every(id => id === USER);
    };
    const compactDigits = s => s.replace(/(\d)\s+(?=\d)/g, '$1').replace(/\s*:\s*/g, ':');

    // ================= STATE =================
    let deadline = 0;
    let memBreakUntil = 0;
    let memBreakTried = 0;
    let memStepErrors = {};

    // Xóa dữ liệu tạm của R6, giữ các bước khác và thống kê riêng.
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
    let lastTextSig = '';

    let filled = false, fillAt = 0;
    let searched = false, searchAt = 0;
    let chosen = false, chosenAt = 0, chooseAttempts = 0;
    let sent = false, sentAt = 0;
    let chooseEnterAt = 0;
    let lastChooseBumpAt = 0;
    let lastConfirmBumpAt = 0;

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
    badgeIcon(badgeNode(header,'div','mark'), 'M3 13h4l3-9 4 16 3-9h4');
    badgeNode(header, 'span', 'site', gold ? 'TikFames' : 'TikFollowers');
    badgeNode(header, 'span', 'version', 'nhtmod v1 · R6.2');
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
    const lookupLabels = ['Kết nối với TikTok', 'Tìm tài khoản', 'Đọc hồ sơ công khai',
        'Đếm follower và lượt thích', 'Chuẩn bị bản xem trước'];
    const sendLabels = ['Kiểm tra tài khoản', 'Chuẩn bị follower', 'Gửi follower', 'Hoàn tất'];
    const lookupHints = [/connecting to tiktok/i, /finding\s+@[\w.]*\w/i,
        /reading the public profile/i, /counting followers and likes/i, /preparing your preview/i];
    const sendHints = [/checking\s+@[\w.]*\w/i, /preparing the followers/i,
        /sending followers(?!\s+to\b)/i, /finishing up/i];
    const stageList = badgeNode(panel, 'div', 'stages');
    stageList.hidden = true;
    let stageKey = '';

    function badgeProgress(percent) {
        const text = read(document.body);
        const sending = currentStep === 'Đang gửi follower' ||
            /sending followers to\s+@|preparing the followers|finishing up\W*$/i.test(text);
        if (!sending && currentStep !== 'Đang quét tài khoản') return null;
        const labels = sending ? sendLabels : lookupLabels;
        const hints = sending ? sendHints : lookupHints;
        const count = labels.length;
        // TikFames cho biết trực tiếp bước hiện tại, ví dụ 03/05.
        const numbered = text.match(/\b(\d{1,2})\s*\/\s*(\d{1,2})\s*(?:spotting|looking up|sending|flying)\b/i)
            || currentStatus.match(/\((\d{1,2})\/(\d{1,2})\)/);
        if (numbered && +numbered[1] >= 1 && +numbered[1] <= +numbered[2]) {
            if (+numbered[2] !== count) return null;
            return { labels, active: Number(numbered[1]) - 1 };
        }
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
        // Không có chỉ báo riêng của web, ghi rõ đây là ước tính theo phần trăm.
        return { labels, active: Math.min(count - 1, Math.floor(percent * count / 100)), estimated: true };
    }

    function showBadgeStages(pct) {
        const state = pct && document.body ? badgeProgress(parseInt(pct, 10)) : null;
        stageList.hidden = !state;
        if (!state) {
            stageKey = '';
            return null;
        }
        const { labels, active, estimated } = state;
        const key = labels.length + '/' + active + '/' + !!estimated;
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
                badgeNode(row, 'span', 'index', (estimated ? 'Ước tính ' : 'Bước ') + (i + 1) + '/' + labels.length);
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
        .followers {color:#b9c1d5;font-size:11.5px;display:flex;gap:5px;align-items:center}
        .followers + .followers {margin-top:5px}
        .followers b {margin-left:auto;color:#eff2ff}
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
    const settingsBtn=btn(actions,'Tài khoản',()=>editMode(!editing));
    const historyBtn=btn(actions,'Lịch sử',()=>{journal.hidden=!journal.hidden;historyBtn.className=journal.hidden?'':'on';histLimit=30;drawHistory(true);clamp();});
    const editBox=make(panel,'edit');editBox.hidden=true;
    const nameInput=badgeNode(editBox,'input');nameInput.placeholder='@username';nameInput.maxLength=25;
    nameInput.setAttribute('aria-label','Tên tài khoản TikTok');
    nameInput.autocomplete='off';nameInput.spellcheck=false;
    btn(editBox,'Lưu',saveUser,'on');btn(editBox,'Hủy',()=>editMode(false));
    nameInput.addEventListener('keydown',e=>{e.stopPropagation();if(e.key==='Enter')saveUser();if(e.key==='Escape')editMode(false)});
    const hint=make(panel,'hint');hint.hidden=true;
    const reportBox=make(panel,'report');
    const tabs=make(reportBox,'tabs');badgeNode(tabs,'strong','','@'+USER);
    const dayBtn=btn(tabs,'Hôm nay',()=>{totalView=false;drawStats()});
    const allBtn=btn(tabs,'Tổng',()=>{totalView=true;drawStats()});
    const grid=make(reportBox,'grid');
    const values=['Lượt gửi','Lỗi','Tải lại','Giờ chạy'].map(label=>{
        const box=make(grid,'cell');const value=badgeNode(box,'b');badgeNode(box,'span','',label);return value;
    });
    const receiptRow=make(reportBox,'followers');
    const receiptLabel=badgeNode(receiptRow,'span');
    const receiptValue=badgeNode(receiptRow,'b');
    const sumRow=make(reportBox,'followers');
    const sumLabel=badgeNode(sumRow,'span');
    const sumValue=badgeNode(sumRow,'b');
    const followers=make(reportBox,'followers','Follower hồ sơ');
    const range=badgeNode(followers,'b');const delta=badgeNode(followers,'span','delta');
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
        const nums=[s.ok,s.errors,s.reloads,fmtClock(s.ms/1000)];
        nums.forEach((v,i)=>putText(values[i],String(v)));
        dayBtn.className=totalView?'':'on';allBtn.className=totalView?'on':'';
        const fmt=n=>n==null?'—':n.toLocaleString('vi-VN')+' follower';
        putText(receiptLabel,receiptNow!==null?'Web báo gửi · trên trang':'Web báo gửi · lượt cuối');
        putText(receiptValue,fmt(receiptNow??s.lastAmount));
        const known=s.amountCount||0;
        putText(sumLabel,'Tổng web báo · '+known+'/'+s.ok+' lượt');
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
        make(frag,'hint','Theo giờ máy · Tối đa 1.000 sự kiện. Lượt gửi = số lần web báo thành công. Tổng chỉ cộng các lượt đọc được Amount từ R6.2. Follower hồ sơ là số chung của tài khoản, không tách được theo web.');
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
            nameInput.value=USER;
            putText(hint,'Tạm ngưng thao tác. Lưu sẽ tải lại và đổi tài khoản riêng trên web này.');
            nameInput.focus();nameInput.select();
        }
        reflectMode();clamp();
    }
    function saveUser(){
        const next=username(nameInput.value);
        if(!validName(next)){hint.hidden=false;putText(hint,'Nhập 1–24 ký tự a–z, số, _ hoặc dấu chấm. Không kết thúc bằng dấu chấm.');return}
        if(next===USER){editMode(false);return}
        prefs.user=next;
        if(!savePrefs()){prefs.user=USER;drawStats();return}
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
        const phases = liteMode ? null : showBadgeStages(pct?.[1]);
        const title = phases?.labels === sendLabels ? 'Đang gửi follower' : currentStep;
        putText(stepNode, editing ? 'Đang sửa tài khoản' : stopped ? 'Đã tạm dừng' : wait ? 'Chờ lượt tiếp theo' : title);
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
            detail = '@' + USER + (currentStep.includes('sau khi gửi') ? '  ·  Web báo đã gửi' : '  ·  Giới hạn theo trang');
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
    function storedDeadline() {
        try {
            const t = Number(localStorage.getItem(key));
            return Number.isFinite(t) && t > Date.now() ? t : 0;
        } catch { return 0; }
    }

    function setDeadline(t) {
        deadline = t;
        try {
            if (t) localStorage.setItem(key, String(t));
            else localStorage.removeItem(key);
        } catch {}
    }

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
        const t = compactDigits(normalize(text));
        const re = /(?:send again in|unlock(?:s)? in|try again in|come back in|available in|next free turn in|next turn in|free turn in|next followers for\s+@[\w.]+(?:\s+in)?|more followers for\s+@[\w.]+(?:\s+unlock\s+in)?|gửi lại sau|mở khóa sau)\s*[:\-]?\s*(?:(\d{1,2})\s*:\s*)?(\d{1,3})\s*:\s*([0-5]\d)(?![\d:])/gi;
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
        if (document.querySelector('[role="progressbar"], [aria-busy="true"]')) return true;
        const nodes = document.querySelectorAll('.spinner, .loader, .skeleton');
        for (const n of nodes) {
            if (visible(n)) return true;
        }
        return false;
    }

    function findInput(requireName = false) {
        const allInputs = [...document.querySelectorAll('input:not([type]), input[type="text"], input[type="search"]')]
            .filter(el => !el.readOnly && visible(el));
        if (!allInputs.length) return null;

        const noPassword = allInputs.filter(el => {
            const form = el.form || el.closest('form') || el.parentElement;
            return !(form && form.querySelector && form.querySelector('input[type="password"]'));
        });
        if (!noPassword.length) return null;

        const named = noPassword.filter(el => {
            const hint = [el.id, el.name, el.placeholder, el.getAttribute('aria-label'),
                ...Array.from(el.labels || [], read)].join(' ');
            return /user[\s_-]*name|tiktok\s*(?:id|handle)|tên người dùng|^ *@|handle/i.test(hint) &&
                !/email|password|coupon|captcha|search\s+video/i.test(hint);
        });
        if (named.length === 1) return named[0];
        if (named.length > 1) {
            return named.find(el => /tiktok/i.test(el.placeholder || el.getAttribute('aria-label') || '')) || named[0];
        }
        if (!requireName && noPassword.length === 1) return noPassword[0];
        return null;
    }

    function searchButton(input) {
        const form = input.closest('form');
        if (form?.querySelector('input[type="password"]')) return null;

        const ir = input.getBoundingClientRect();
        const inputMidY = ir.top + ir.height / 2;
        const candidates = new Set();

        if (form) form.querySelectorAll(buttonSelector).forEach(b => candidates.add(b));

        let box = input.parentElement;
        for (let depth = 0; box && box !== document.body && depth < 4; depth++, box = box.parentElement) {
            box.querySelectorAll(buttonSelector).forEach(b => {
                if (b !== input) candidates.add(b);
            });
        }

        let sib = input.nextElementSibling;
        for (let i = 0; sib && sib !== document.body && i < 3; i++, sib = sib.nextElementSibling) {
            if (sib.matches?.(buttonSelector)) candidates.add(sib);
            sib.querySelectorAll?.(buttonSelector).forEach(b => candidates.add(b));
        }

        const arr = [...candidates].filter(b => b !== input && visible(b));
        if (!arr.length) return null;

        const excluded = /^(?:log\s*in|login|menu|home|tools|blog|packages|faq|allow|close|try again|retry|thử lại|đóng|not now|no thanks|visit|all tools|show all|notify me|visit tikfames|search again)\b/i;
        const preferredText = /^(?:→|›|»|search(?: account)?|find(?: my)? account|continue|next|get followers(?: now)?|send my followers|tìm kiếm|tiếp tục)$/i;

        const scored = arr.map(b => {
            let score = 0;
            const text = label(b);
            const br = b.getBoundingClientRect();
            const midY = br.top + br.height / 2;

            if (excluded.test(text)) return { b, score: -999 };
            if (preferredText.test(text)) score += 120;
            if (b.type === 'submit') score += 100;
            if (form && b.form === form) score += 60;
            if (b.tagName === 'BUTTON') score += 20;
            if (b.querySelector('svg')) score += 40;
            if (Math.abs(midY - inputMidY) <= 45) score += 60;
            if (br.left >= ir.right - 30) score += 90;
            if (b.parentElement === input.parentElement) score += 50;
            if (br.width > 420 || br.height > 120) score -= 80;
            if (getComputedStyle(b).cursor === 'pointer') score += 10;
            return { b, score };
        }).filter(x => x.score > 0);

        scored.sort((a, b) => b.score - a.score);
        return scored[0]?.b || null;
    }

    function fill(input) {
        try { input.focus(); } catch {}
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, USER);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    // Only match a complete handle. A label can span multiple nested nodes.
    function findAccountCard() {
        const clean = text => normalize(text.replace(/[\u200B-\u200D\u2060\uFEFF]/g, ''))
            .replace(/@\s+(?=[\w.])/g, '@').toLowerCase();
        const rows = new Set();
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        for (let node; (node = walker.nextNode());) {
            const seed = node.parentElement;
            if (!seed || seed.closest('#' + ID + ',script,style,noscript,[hidden],[inert],[aria-hidden="true"]')) continue;
            if (!node.data.includes('@') && clean(node.data) !== USER) continue;

            for (let row = seed; row && row !== document.body; row = row.parentElement) {
                if (!visible(row)) continue;
                let text = clean(row.innerText || '');
                if (!text || text.length > 500) break;
                const direct = row.matches(buttonSelector);
                const buttons = [...row.querySelectorAll(buttonSelector)].filter(visible);
                if (!direct && buttons.length > 1) break;
                // innerText can join an inline handle to the adjacent button label.
                if (buttons.length === 1 && !buttons[0].contains(seed)) {
                    const range = document.createRange();
                    range.selectNodeContents(row);
                    range.setEndBefore(buttons[0]);
                    const before = range.toString();
                    range.selectNodeContents(row);
                    range.setStartAfter(buttons[0]);
                    text = clean(before + ' ' + range.toString());
                }
                const ids = handles(text);
                // Do not let a name without @ match inside another user's card.
                if (ids.some(id => id !== USER)) {
                    if (direct || buttons.length) break;
                    continue;
                }
                const explicit = ids.includes(USER);
                const plain = !ids.length && clean(seed.innerText || '') === USER;
                if (!explicit && !plain) continue;
                const actionable = direct || buttons.length || row.onclick ||
                    row.hasAttribute('tabindex') || getComputedStyle(row).cursor === 'pointer' &&
                    getComputedStyle(row.parentElement).cursor !== 'pointer';
                const arrow = /→|›|»/.test(text) || row.querySelector('svg');
                if (!actionable && !(explicit && arrow)) continue;
                if (plain && !(direct || buttons.length === 1)) continue;
                if (!enabled(row) || !accountClickTarget(row)) break;
                rows.add(row);
                break;
            }
        }
        // Multiple matching rows are ambiguous. Leave selection to the user.
        return rows.size === 1 ? rows.values().next().value : null;
    }

    function accountClickTarget(card) {
        if (!card) return null;
        const selectable = b => enabled(b) &&
            handles(label(b)).every(id => id === USER) &&
            !/wrong account|search again|new search|log in|menu|notify|visit tikfames/i.test(label(b));
        if (card.matches(buttonSelector)) return selectable(card) ? card : null;

        const cr = card.getBoundingClientRect();
        const buttons = [...card.querySelectorAll(buttonSelector)].filter(visible);

        if (buttons.length) {
            const pool = buttons.filter(selectable);
            if (!pool.length) return null;
            pool.sort((a, b) => {
                const ra = a.getBoundingClientRect();
                const rb = b.getBoundingClientRect();
                const scoreA = ra.right + (a.querySelector('svg') || /→|›|»/.test(label(a)) ? 100 : 0);
                const scoreB = rb.right + (b.querySelector('svg') || /→|›|»/.test(label(b)) ? 100 : 0);
                return scoreB - scoreA;
            });
            return pool[0];
        }

        const arrow = [...card.querySelectorAll('div, span, svg, i')].find(el => {
            if (!visible(el)) return false;
            const r = el.getBoundingClientRect();
            const t = (el.innerText || '').trim();
            return r.width >= 14 && r.height >= 14 &&
                (t.includes('→') || t.includes('›') || t.includes('»') || el.tagName.toLowerCase() === 'svg') &&
                r.left >= cr.left + cr.width * 0.45;
        });

        if (arrow) {
            const btn = arrow.closest('button, [role="button"], a');
            if (btn) return selectable(btn) ? btn : null;
            return typeof arrow.click === 'function' && enabled(arrow) ? arrow : card;
        }

        return card;
    }

    function clickAccount(target) {
        if (!target || !enabled(target)) return false;
        try { target.scrollIntoView({ block: 'center', inline: 'center' }); } catch {}
        try { target.click(); return true; } catch { return false; }
    }

    function confirmButton() {
        const buttons = [...document.querySelectorAll(buttonSelector)]
            .filter(b => confirmLabel.test(label(b)) && visible(b));
        if (buttons.length !== 1 || !enabled(buttons[0])) return null;
        const button = buttons[0];
        let box = button.parentElement?.closest(scopeSelector);
        for (let depth = 0; box && depth < 7; depth++, box = box.parentElement?.closest(scopeSelector)) {
            const text = read(box);
            if (text.length > 1600) break;
            if (handles(text).length) return onlyTarget(text) ? button : null;
            if (box.matches('main, article')) break;
        }
        return null;
    }

    function findRetryButton() {
        const byText = [...document.querySelectorAll(buttonSelector)]
            .find(b => visible(b) && /^(?:try again|retry|thử lại)[\s!→›»]*$/i.test(label(b)));
        if (byText) return byText;

        const blocks = [...document.querySelectorAll('div, section, article')]
            .filter(el => visible(el) && /Taking a short break|Service temporarily unavailable/i.test(read(el)));
        blocks.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);

        for (const block of blocks) {
            const btn = [...block.querySelectorAll(buttonSelector)].find(b => visible(b));
            if (btn) return btn;
        }
        return null;
    }

    function findResendButton() {
        const input = findInput();
        if (input) {
            const val = username(input.value);
            if (val !== USER) return null;
            return searchButton(input);
        }
        return [...document.querySelectorAll(buttonSelector)]
            .find(b => visible(b) &&
                /^(?:send my followers|get followers now|get followers|continue|tiếp tục)[\s!→›»]*$/i.test(label(b)));
    }

    let lastPopupCloseAt = 0;
    function dismissPopup(text) {
        const hasAd = /xem thêm nội dung|xem một quảng cáo ngắn/i.test(text);
        if (!hasAd) return false;
        const now = Date.now();
        if (now - lastPopupCloseAt < 2500) return false;

        const closeSelectors = [
            'button[aria-label="Close"]', 'button[aria-label="Đóng"]', 'button[aria-label="close"]',
            'button.close', '.close-btn', '.modal-close', '[role="dialog"] button'
        ];
        for (const sel of closeSelectors) {
            const btn = [...document.querySelectorAll(sel)].find(b => visible(b));
            if (btn) {
                lastPopupCloseAt = now;
                btn.click();
                addLog('Đã đóng popup quảng cáo', 'info');
                return true;
            }
        }
        return false;
    }

    function resetActionState() {
        filled = false; fillAt = 0;
        searched = false; searchAt = 0;
        chosen = false; chosenAt = 0; chooseAttempts = 0;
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
        const text = read(document.body);

        profileCount(text);
        const textSig = text.length + '|' + text.slice(0, 140);
        if (textSig !== lastTextSig) {
            lastTextSig = textSig;
            unknownSince = now;
        }

        if (dismissPopup(text)) {
            loadingState = null;
            return 1500;
        }

        const modal = [...document.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"]')].find(visible);
        const human = /verify you are human|checking your browser|security check|xác minh bạn là người|xem thêm nội dung/i;
        if (modal || human.test(text)) {
            loadingState = null;
            if (typeof capturePopupInfo === 'function') capturePopupInfo(modal, human, text);
            setStep('Xác minh / Popup', 'Có hộp thoại hoặc yêu cầu xác minh · Chờ xử lý', 'warn');
            return 4000;
        }

        // ---- ĐỌC TRẠNG THÁI ----
        const seconds = countdown(text);
        const done = /done!\s*sent to|your followers are on|just got a boost|next followers for/i.test(text);
        // Một số giao diện tách chữ thành nhiều span hoặc chèn ký tự vô hình.
        const readyText = text.replace(/[\u200B-\u200D\u2060\uFEFF]/g, '');
        const readyToSend = /next\s*turn\s*is\s*open|you\s*can\s*send\s*again\s*now/i.test(readyText) ||
            (previousSeconds !== null && /\bgo for it\b/i.test(readyText));
        const limitText = /has used this tool in the last 15 minutes|had a turn within the last 15 minutes|(?:you can )?send again in|unlock(?:s)? in|next (?:free )?turn in|come back in a few minutes/i.test(text);

        const paused = /deliveries are paused|taking a short break|too many requests|access denied|temporarily blocked/i.test(text);
        const serviceError = /service temporarily unavailable|delivery service is busy|under maintenance right now|please try again in a few minutes|try again later|something went wrong/i.test(text);

        // =====================================================
        // 1) ĐỒNG HỒ ĐẾM NGƯỢC TRÊN WEB
        // =====================================================
        checkResult(text,now,paused,serviceError);
        if (seconds > 0) {
            if(report.pending){report.pending=0;dirty=true;flush()}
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

        // =====================================================
        // 2) TẠM NGHỈ NGẮN / LỖI DỊCH VỤ (5 GIÂY)
        // =====================================================
        const brUntil = storedBreakUntil();
        const brTried = storedBreakTried();
        const waitingRetry = brTried > 0 && now - brTried < RETRY_RESPONSE_MS;

        if (paused || serviceError || waitingRetry) {
            loadingState = null;
            unknownSince = 0;
            readySince = 0;
            limitSince = 0;
            chosen = false;

            if (!paused && !serviceError && waitingRetry) {
                setStep('Chờ phản hồi thử lại', 'Đã bấm thử lại · Chờ web phản hồi');
                return 1000;
            }

            const prefix = paused ? 'Web tạm nghỉ' : 'Dịch vụ tạm lỗi';
            const stepLabel = paused ? 'Tạm nghỉ (5s)' : 'Lỗi dịch vụ (5s)';

            if (!brUntil) {
                const until = now + BREAK_WAIT;
                setBreakUntil(until);
                setBreakTried(0);
                setStep(stepLabel, `${prefix} · Bắt đầu chờ 5s rồi thử lại`, 'warn');
                return showBreakWait(until, now, prefix);
            }

            if (now < brUntil) {
                setStep(stepLabel, currentStatus);
                return showBreakWait(brUntil, now, prefix);
            }

            if (!brTried) {
                const retryBtn = findRetryButton();
                const resendBtn = retryBtn ? null : findResendButton();
                const targetBtn = retryBtn || resendBtn;

                if (targetBtn) {
                    if (bumpStepError('break', `Bấm thử lại (${label(targetBtn) || 'Try again'})`)) {
                        return 10000;
                    }
                    sent = false;
                    sentAt = 0;
                    setBreakTried(now);
                    updateStatus(`Hết 5s · Bấm ${label(targetBtn) || 'Try again'}`, 'warn');
                    targetBtn.click();
                    return 1500;
                }

                if (bumpStepError('break', 'Không thấy nút thử lại')) return 10000;
                const until = now + BREAK_WAIT;
                setBreakUntil(until);
                setBreakTried(0);
                return showBreakWait(until, now, prefix);
            }

            if (now - brTried < RETRY_RESPONSE_MS) {
                setStep('Chờ phản hồi thử lại', 'Đã bấm thử lại · Chờ web phản hồi');
                return 1000;
            }

            const until = now + BREAK_WAIT;
            setBreakUntil(until);
            setBreakTried(0);
            return showBreakWait(until, now, prefix);
        }

        if (brUntil || brTried) clearBreakState();

        // Sau khi nhận đồng hồ, giữ riêng trạng thái chờ. Không xét nút cũ,
        // phần trăm quảng cáo hoặc spinner trước khi xử lý xong việc chuyển lượt.
        const observedTimer = previousSeconds !== null;
        const clockEnded = observedTimer && deadline > 0 && now >= deadline;
        const openTurn = readyToSend || seconds === 0 || clockEnded || readySince > 0;
        const inputProbe = findInput(openTurn || observedTimer);
        const liveForm = inputProbe && enabled(inputProbe);

        if (openTurn && !liveForm) {
            loadingState = null;
            unknownSince = limitSince = 0;
            if (turnReloaded) {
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

        if (observedTimer && !liveForm && deadline > now &&
            (limitText || !/(?:spotting|looking up)\s+@/i.test(text))) {
            loadingState = null;
            return showWait(now);
        }

        if (liveForm || observedTimer) {
            if (observedTimer || readySince || terminalAt || (sent && now - sentAt > 10_000)) {
                resetActionState();
                sent = false;
                sentAt = terminalAt = changedAt = 0;
                previousSeconds = null;
                if (deadline) setDeadline(0);
            }
            readySince = 0;
            clearTurnReload();
        }

        const chooseScreen = /choose your account|pick the right account/i.test(text);
        const hasConfirmButton = [...document.querySelectorAll(buttonSelector)]
            .some(b => confirmLabel.test(label(b)) && visible(b));
        const previewReal = !liveForm && !chooseScreen && hasConfirmButton &&
            /wrong account\??\s*try another|send my followers|get followers now/i.test(text);

        // TikFames liệt kê "Setting the stage" ngay từ đầu màn tìm tài khoản.
        const scanHeading = /(?:spotting|looking up)\s+@/i.exec(text);
        const scanText = !!scanHeading || /preparing your preview|reading the public profile|connecting to tiktok|counting followers|reaching out to tiktok|spotlight on @|tallying fans|peeking at the public profile/i.test(text);
        const sendText = /your followers are flying|getting the followers ready|flying to @/i.test(text);
        const progressText = scanHeading ? text.slice(scanHeading.index) : text;
        const pct = progressText.match(/\b(100|[1-9]?\d)\s*%/);
        const progressPct = pct ? pct[1] + '%' : '';
        const stepMatch = text.match(/\b(\d{1,2})\s*\/\s*(\d{1,2})\b/);
        const stepNum = stepMatch ? stepMatch[1] + '/' + stepMatch[2] : '';
        const hasProgress = !!pct && /followers|profile|tiktok/i.test(text);
        const hasMainAction = chooseScreen || previewReal || !!liveForm || hasConfirmButton;
        const loading = !hasMainAction && (scanText || sendText || hasProgress || hasRealLoader());
        // Các nhánh bên dưới có thể return sớm. Không mang thời gian chờ qua màn mới.
        if (!loading) loadingState = null;

        // =====================================================
        // 3) MÀN CHỌN TÀI KHOẢN (ƯU TIÊN TRƯỚC LOADING)
        // =====================================================
        if (chooseScreen) {
            unknownSince = 0;
            readySince = 0;
            limitSince = 0;
            if (chooseEnterAt === 0) chooseEnterAt = now;

            // Try again có thể quay về bước chọn. Giữ lỗi dịch vụ đến khi có kết quả.
            clearStepKeys(['submit', 'scan', 'load']);
            sent = false;

            if (chosen) {
                if (now - chosenAt < CHOOSE_TIMEOUT_MS) {
                    setStep('Chọn tài khoản', 'Đã chọn tài khoản · Chờ chuyển bước');
                    return 2000;
                }

                chosen = false;
                chooseAttempts++;

                if (bumpStepError('choose', `Chọn @${USER} lần ${chooseAttempts} không chuyển bước`)) {
                    return 10000;
                }
                lastChooseBumpAt = now;

                const errN = loadStepErrors().choose || 0;
                updateStatus(`Chọn lại lần ${chooseAttempts} (lỗi chọn ${errN}/${MAX_ERROR_RETRIES})`, 'warn');
            }

            const card = findAccountCard();
            if (!card) {
                if (now - chooseEnterAt > 3000 && now - lastChooseBumpAt > 4000) {
                    lastChooseBumpAt = now;
                    if (bumpStepError('choose', 'Không tìm thấy hàng/card tài khoản')) return 10000;
                }
                setStep('Chọn tài khoản', `Chưa thấy hàng/card @${USER} rõ ràng · Chờ thêm`, 'warn');
                return 2500;
            }

            const target = accountClickTarget(card);
            if (!clickAccount(target)) {
                if (now - chooseEnterAt > 3000 && now - lastChooseBumpAt > 4000) {
                    lastChooseBumpAt = now;
                    if (bumpStepError('choose', 'Không có nút bấm trong card tài khoản')) return 10000;
                }
                setStep('Chọn tài khoản', `Đã thấy @${USER} nhưng không có nút bấm · Chờ thêm`, 'warn');
                return 2500;
            }

            chosen = true;
            chosenAt = now;
            lastAction = now;
            setStep('Chọn tài khoản', `Đã bấm chọn @${USER}`, 'ok');
            return 1500;
        } else {
            chooseEnterAt = 0;
        }

        // =====================================================
        // 4) MÀN PREVIEW / XÁC NHẬN THẬT (ƯU TIÊN TRƯỚC LOADING)
        // =====================================================
        if (previewReal) {
            unknownSince = 0;
            readySince = 0;
            limitSince = 0;
            clearStepKeys(['submit', 'scan', 'choose', 'load', 'unknown']);

            if (sent) {
                if (now - sentAt < 15_000) {
                    setStep('Chờ sau xác nhận', 'Đã xác nhận · Chờ web xử lý');
                    return 2000;
                }
                sent = false;
                addLog('Sau xác nhận đứng lâu · Cho phép bấm lại', 'warn');
            }

            const button = confirmButton();
            if (!button) {
                if (now - lastConfirmBumpAt > 5000) {
                    lastConfirmBumpAt = now;
                    if (bumpStepError('confirm', 'Không thấy nút xác nhận')) return 10000;
                }
                setStep('Màn hình xác nhận', 'Chưa xác minh được tài khoản hoặc nút xác nhận · Không bấm', 'err');
                return 3000;
            }

            clearStepError('confirm');
            report.awaitAmount=0;report.pending=now;dirty=true;flush();
            sent = true;
            sentAt = now;
            lastAction = now;
            setStep('Xác nhận gửi', `Đã bấm xác nhận cho @${USER} · Chờ kết quả`, 'ok');
            button.click();
            return 1500;
        }

        // =====================================================
        // 5) BƯỚC 1: Ô NHẬP USERNAME / TÌM TÀI KHOẢN (ƯU TIÊN TRƯỚC LOADING)
        // =====================================================
        if (liveForm) {
            unknownSince = 0;
            readySince = 0;
            limitSince = 0;
            chosen = false;

            if (searched && now - searchAt > 8000) {
                searched = false;
                if (bumpStepError('submit', 'Tìm tài khoản quá 8s không phản hồi')) return 10000;
            }

            if (filled && inputProbe.value.trim() === '' && now - fillAt > 2500) filled = false;

            const val = inputProbe.value.trim();
            if (!val) {
                if (!filled) {
                    filled = true;
                    fillAt = now;
                    lastAction = now;
                    setStep('Nhập username', `Điền @${USER}`, 'info');
                    fill(inputProbe);
                    return 800;
                }
                updateStatus('Đang chờ ô tên nhận giá trị...');
                return 800;
            }

            if (username(val) !== USER) {
                if (now - lastAction > 1000) {
                    lastAction = now;
                    updateStatus(`Điền lại đúng @${USER}`, 'warn');
                    fill(inputProbe);
                }
                return 1000;
            }

            if (searched) {
                setStep('Tìm tài khoản', 'Đã gửi tìm kiếm · Chờ web phản hồi');
                return 2000;
            }

            const button = searchButton(inputProbe);
            if (button) {
                searched = true;
                searchAt = now;
                lastAction = now;
                setStep('Tìm tài khoản', `Bấm nút tìm @${USER}`, 'info');
                button.click();
                return 1200;
            }

            if (now - lastAction > 1500) {
                searched = true;
                searchAt = now;
                lastAction = now;
                setStep('Tìm tài khoản', `Không thấy nút, nhấn Enter tìm @${USER}`, 'warn');
                inputProbe.focus();
                inputProbe.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
                inputProbe.dispatchEvent(new KeyboardEvent('keypress', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
                inputProbe.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
                const f = inputProbe.closest('form');
                if (f && f.requestSubmit) { try { f.requestSubmit(); } catch {} }
                return 1500;
            }

            setStep('Tìm tài khoản', 'Đang tìm nút tìm tài khoản...');
            return 1000;
        }

        // =====================================================
        // 6) ĐANG QUÉT / ĐANG GỬI FOLLOWER / ĐANG TẢI
        // =====================================================
        if (loading) {
            unknownSince = 0;
            readySince = 0;
            limitSince = 0;

            const isPostSend = !scanHeading && (sent || sendText);
            const loadKey = isPostSend ? 'send' : (scanText || hasProgress ? 'scan' : 'load');
            // Một lần quét đã bắt đầu là phản hồi cho yêu cầu tìm trước đó.
            // Nếu web quay về form, không tính toàn bộ thời gian quét là lỗi tìm.
            if (loadKey === 'scan' && searched) {
                searched = filled = false;
                searchAt = fillAt = 0;
            }
            const timeout = loadKey === 'load' ? MAX_LOADING_MS : SCAN_FREEZE_MS;
            const percent = pct ? Number(pct[1]) : -1;
            const stage = stepMatch ? Number(stepMatch[1]) : -1;

            if (loadingState?.key !== loadKey) {
                loadingState = { key: loadKey, percent, stage, since: now };
                if (isPostSend) clearStepKeys(['submit', 'choose', 'confirm', 'load']);
                else if (loadKey === 'scan') clearStepKeys(['submit', 'load']);
                else clearStepError('submit');
                addLog(isPostSend ? 'Bắt đầu gửi follower (đang xử lý...)' :
                    (loadKey === 'scan' ? 'Bắt đầu quét tài khoản' : 'Đang tải trang...'), 'info');
            } else if (percent > loadingState.percent || stage > loadingState.stage) {
                // Bỏ qua thay đổi của mẹo, quảng cáo và các phần chữ ngoài thanh tiến độ.
                loadingState.percent = Math.max(loadingState.percent, percent);
                loadingState.stage = Math.max(loadingState.stage, stage);
                loadingState.since = now;
                clearStepError(loadKey);
            }

            if (now - loadingState.since >= timeout) {
                const reason = loadKey === 'load' ? 'Trang tải quá lâu, chưa thấy tiến độ' :
                    (isPostSend ? 'Gửi follower bị kẹt' : 'Quét tài khoản bị kẹt');
                if (bumpStepError(loadKey, reason)) return 10000;
                loadingState.since = now;
            }

            const errCount = loadStepErrors()[loadKey] || 0;
            const errTag = errCount > 0 ? ` (lỗi ${stepBadge(loadKey)} ${errCount}/${MAX_ERROR_RETRIES})` : '';
            const slow = errCount > 0;

            setStep(
                loadKey === 'send' ? 'Đang gửi follower' : (loadKey === 'scan' ? 'Đang quét tài khoản' : 'Đang tải trang'),
                `${loadKey === 'send' ? 'Web đang chuẩn bị followers' : (loadKey === 'scan' ? 'Đang quét' : 'Đang tải dữ liệu trang')}${progressPct ? ' · ' + progressPct : ''}${stepNum ? ' (' + stepNum + ')' : ''}${slow ? ' · Xử lý lâu' : ' · Chờ...'}${errTag}`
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
            searched || chosen ? 'Chờ phản hồi' : 'Chờ biểu mẫu',
            searched || chosen ? 'Đã thao tác · Chờ web phản hồi' : 'Chờ biểu mẫu TikTok / đang chuyển cảnh...'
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
        active = true;
        lastTick=idle()?null:Date.now();
        deadline = Math.max(deadline, storedDeadline());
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
    window.addEventListener('storage', e => {
        if (e.key === key) {
            deadline = Math.max(deadline, storedDeadline());
            schedule(100);
        }
    });
    document.addEventListener('visibilitychange', () => {if(active){accountTime();flush()}schedule(100)});
    window.addEventListener('focus', () => schedule(100));

    if (document.body) start();
    else document.addEventListener('DOMContentLoaded', start, { once: true });
})();
