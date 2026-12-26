// @section logging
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

// @section recovery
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
            if (holdCloudflare()) {
                reloadScheduled = false;
                schedule(500);
                return;
            }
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

    // Read only the visible verification UI. Never interact with a challenge.
    const cfSelector = 'iframe[src^="https://challenges.cloudflare.com/"],' +
        'iframe[title*="cloudflare security" i],.cf-turnstile';
    const CF_SCRIPT_GRACE_MS = 2_500;
    let cfSample = '', cfSampleAt = 0, cfElement = null, cfPause = null, cfMountSince = 0;
    function cfWidget() {
        return [...document.querySelectorAll(cfSelector)].find(visible);
    }

    function cfScriptPending(now) {
        if (cfWidget()) return false;
        if (!document.querySelector('script[src*="challenges.cloudflare.com/turnstile"]')) {
            cfMountSince = 0;
            return false;
        }
        cfMountSince ||= now;
        if (now - cfMountSince < CF_SCRIPT_GRACE_MS) {
            setStep('Chờ Cloudflare', 'Đang kiểm tra khung xác minh…');
            return true;
        }
        return false;
    }

    function sampleCloudflare(state) {
        cfSample = state;
        cfSampleAt = performance.now();
        cfElement = state ? cfWidget() : null;
    }

    // Preserve the elapsed part of each step. Site countdowns are wall-clock deadlines.
    function resumeTimers(ms) {
        if (searchAt) searchAt += ms;
        if (sentAt) sentAt += ms;
        if (fillAt) fillAt += ms;
        if (lastAction) lastAction += ms;
        if (unknownSince) unknownSince += ms;
        if (limitSince) limitSince += ms;
        if (readySince) readySince += ms;
        if (terminalAt) terminalAt += ms;
        if (cfMountSince) cfMountSince += ms;
        if (loadingState) loadingState.since += ms;
        if (memBreakUntil) memBreakUntil += ms;
        if (memBreakTried) memBreakTried += ms;
        if (typeof chosenAt !== 'undefined') {
            if (chosenAt) chosenAt += ms;
            if (chooseEnterAt) chooseEnterAt += ms;
            if (lastChooseBumpAt) lastChooseBumpAt += ms;
            if (lastConfirmBumpAt) lastConfirmBumpAt += ms;
        } else {
            if (returnSince) returnSince += ms;
            if (confirmMissingSince) confirmMissingSince += ms;
            if (searchMissingSince) searchMissingSince += ms;
        }
    }

    function holdCloudflare() {
        const widget = cfWidget();
        const now = performance.now();
        let state = cfSample;
        // A replacement widget must get its own observation.
        if (widget && widget !== cfElement) state = 'waiting';
        if (state === 'success' && now - cfSampleAt > 3500) state = 'waiting';
        if (!state && widget) state = 'waiting';
        if (!state && document.body) {
            // Cloudflare may also present a full-page check without an iframe.
            const text = read(document.body);
            if (/\bcloudflare\b/i.test(text)) {
                if (/verify (?:that )?you(?: are|'re) (?:a )?human|xác minh bạn là (?:con )?người/i.test(text))
                    state = 'manual';
                else if (/checking your browser|verifying(?: you are human)?(?:…|\.\.\.)|đang xác minh/i.test(text))
                    state = 'waiting';
            }
        }
        if (!state && cfPause) {
            // Ignore brief gaps when the website swaps frames.
            cfPause.gone ??= now;
            if (now - cfPause.gone < 1500) return true;
        } else if (cfPause) {
            cfPause.gone = null;
        }
        if (!state || state === 'success') {
            if (cfPause) {
                resumeTimers(now - cfPause.start);
                const prior = cfPause;
                cfPause = null;
                setStep(prior.step, prior.status);
            }
            return false;
        }
        cfPause ??= {start: now, step: currentStep, status: currentStatus};
        if (cfPause.state !== state) {
            cfPause.state = state;
            if (state === 'manual') setStep('Cloudflare cần xác minh', 'Chờ bạn xác minh trên trang', 'warn');
            else setStep('Chờ Cloudflare', 'Chờ trang xác minh · Tạm ngừng thao tác');
        }
        return true;
    }

    const verification = /verify you are human|checking your browser|security check|xác minh bạn là người|complete the captcha|confirm you are human/i;
    const human = new RegExp(verification.source + '|xem thêm nội dung', 'i');

    // A pending search can leave the original form enabled for tens of seconds.
    // In background mode return control to the scheduler instead of submitting again.
    function waitingForSearch(now, label) {
        if (!searched) return false;
        if (now - searchAt < 45_000) {
            setStep(label, 'Đã gửi tìm kiếm · Chờ web phản hồi');
            return true;
        }
        if (!liteMode) return false;
        if (currentStep !== 'Tìm kiếm quá hạn') {
            plus('errors');
            setStep('Tìm kiếm quá hạn', 'Không có phản hồi sau 45s · Không gửi lại trong lượt này', 'warn');
        }
        return true;
    }

    function enabled(el) {
        if (!visible(el) || el.closest(':disabled, [aria-disabled="true"], [aria-busy="true"]') ||
            getComputedStyle(el).pointerEvents === 'none') return false;
        if (el.matches('a[href]') && !el.getAttribute('href').startsWith('#')) return false;
        return true;
    }

// @section waiting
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

// @section scheduler
    function schedule(delay) {
        if (!active || idle() || performance.now() + delay >= due) return;
        clearTimeout(timer);
        due = performance.now() + delay;
        timer = setTimeout(() => {
            due = Infinity;
            try {
                schedule(holdCloudflare() ? 500 : step());
            } catch (error) {
                console.warn('[nhtmod]', error);
                addLog(`Lỗi: ${error?.message || error}`, 'err');
                setStep('Lỗi script', 'Kiểm tra lại sau 5 giây', 'err');
                schedule(5_000);
            }
        }, delay);
    }
