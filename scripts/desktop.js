    // Các tuỳ chọn hiển thị chỉ tác động lên trang, không đi vào shadow DOM của bảng.
    const webMode = typeof __autoTikWebMode === 'undefined' ? 'normal' : __autoTikWebMode;
    const ultra = webMode === 'ultra';
    function applyWebStyle(css) {
        const style = document.createElement('style');
        style.textContent = css;
        (document.head || document.documentElement).appendChild(style);
    }
    if (webMode !== 'normal') applyWebStyle(`
        :root, :root *, :root *::before, :root *::after, :root *::backdrop {
            animation-duration: 1ms !important;
            animation-delay: 0s !important;
            animation-iteration-count: 1 !important;
            transition-duration: 1ms !important;
            transition-delay: 0s !important;
            scroll-behavior: auto !important;
            backdrop-filter: none !important;
            will-change: auto !important;
        }
        :root :where(div,section,article,header,footer,nav,aside,main):not(:focus-within),
        :root *::before, :root *::after {
            box-shadow: none !important;
            text-shadow: none !important;
        }
    `);
    if (ultra) applyWebStyle(`
        body [data-countdown] .flow-digit.is-flip {
            animation: none !important;
            transition: none !important;
        }
        body :is(.flow-blip, [data-decorative="true"]):not(:focus-within) {
            content-visibility: hidden !important;
            background-image: none !important;
        }
        body :is(.ad-unit, .t3-ticker, [data-faq], footer):not(:focus-within) {
            content-visibility: auto;
            contain-intrinsic-size: auto 100px;
        }
        body :is(.flow-blip, .flow-scan-face:not(:last-child),
            canvas[aria-hidden="true"], img[aria-hidden="true"][src*=".gif" i],
            video[aria-hidden="true"]:not([controls]), [data-decorative="true"]):not(:focus-within) {
            visibility: hidden !important;
            pointer-events: none !important;
        }
        body :is(.t3-ticker-track, .flow-digit, .flow-blip, .flow-scan-face,
            [data-decorative="true"], [aria-hidden="true"]):not(:focus-within),
        body :is(header,footer,main,section,article,aside,nav)::before,
        body :is(header,footer,main,section,article,aside,nav)::after {
            filter:none !important;
            text-shadow:none !important;
            mix-blend-mode:normal !important;
        }
        body :is(.ad-unit, .t3-ticker, .flow-digit, .flow-blip, .flow-scan-face) {
            contain:paint;
        }
    `);

    if (ultra) {
        function quietVideo(video) {
            if (video instanceof HTMLVideoElement && video.muted && video.autoplay &&
                !video.controls && !video.paused && video.matches('[aria-hidden="true"],[data-decorative="true"]') &&
                !video.closest('form,dialog,[role="dialog"]')) video.pause();
        }
        document.querySelectorAll('video[autoplay]').forEach(quietVideo);
        document.addEventListener('playing', event => quietVideo(event.target), true);
        for (const el of document.querySelectorAll('[data-decorative="true"],.flow-blip')) {
            if (el.closest('form,dialog,[role="dialog"],a,button')) continue;
            for (const animation of el.getAnimations()) {
                if (animation.playState==='running' && animation.effect?.getTiming().iterations===Infinity)
                    animation.pause();
            }
        }
    }

    // Chỉ từ chối lời mời bật thông báo của trang, không thay đổi quyền trình duyệt.
    const noticeScope = 'dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"],[popover]';
    const noticeControls = 'button,[role="button"],input[type="button"],input[type="submit"]';
    const noticeText = el => (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g,' ').trim();
    const noticeClicks = new WeakMap();
    function dismissNotification() {
        const dialogs = [...document.querySelectorAll(noticeScope)].filter(visible);
        if (dialogs.length > 1) return false;
        const title = /^turn on notifications[.!?]?$/i;
        const hasTitle = box => [...box.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"],strong')]
            .some(h => title.test(noticeText(h)) && visible(h));
        const candidates = dialogs.length ? dialogs : [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"],strong')]
            .filter(h => title.test(noticeText(h)) && visible(h))
            .map(h => {
                for (let box=h.parentElement; box && box!==document.body; box=box.parentElement) {
                    if (box.querySelectorAll(noticeControls).length>=2) return box;
                }
            }).filter(Boolean);
        for (const box of candidates) {
            // Hai trang dùng tiêu đề khác nhau nhưng cùng đánh dấu lời mời thông báo.
            if (box.querySelector('input[type="password"],iframe,form[method="post"]')) continue;
            const notify = box.matches('dialog[open][data-notify-ask]');
            if (!notify) {
                const text = noticeText(box);
                if (text.length>500 || !/turn on notifications\b/i.test(text)) continue;
                const exact = /know when your tools are ready again/i.test(text);
                if (!exact && (!dialogs.length || !hasTitle(box))) continue;
            }
            const controls = [...box.querySelectorAll(noticeControls)].filter(b =>
                visible(b) && (dialogs.length ? b.closest(noticeScope)===box : !b.closest(noticeScope)));
            const decline = controls.filter(b => /^not now$/i.test(noticeText(b)));
            if (decline.length!==1 || !controls.some(b=>/^allow$/i.test(noticeText(b)))) continue;
            if (notify && (!decline[0].matches('button[data-ask-no][data-ask-for~="ready"]:not([data-ask-go])') ||
                !controls.some(b => b.matches('button[data-ask-go]') && /^allow$/i.test(noticeText(b))))) continue;
            // Chờ cả khi nút chưa khả dụng hoặc hộp thoại đang đóng.
            const btn = decline[0];
            if (btn.matches(':disabled,[aria-disabled="true"]') ||
                btn.closest('a[href]') || getComputedStyle(btn).pointerEvents==='none') return 'waiting';
            // Cho phép thử lại nếu web chưa gắn sự kiện hoặc mở lại cùng một nút.
            const now = Date.now();
            if (noticeClicks.has(btn) && now - noticeClicks.get(btn) < 1500) return 'waiting';
            noticeClicks.set(btn, now);
            btn.click();
            if (visible(btn)) return 'waiting';
            return 'closed';
        }
        return false;
    }

    // Chỉ dùng đường đọc nhanh khi đồng hồ duy nhất khớp với kết quả quét đầy đủ.
    function readDigits(node){
        const digits=node.textContent.replace(/\s+/g,'');
        if(!/^(?:\d{1,2}:)?\d{1,2}:[0-5]\d$/.test(digits))return NaN;
        return digits.split(':').reduce((total,n)=>60*total+Number(n),0);
    }

    let cachedClock = null;
    function rememberClock(now, seconds) {
        if (!ultra || seconds <= 6) return;
        const nodes = document.querySelectorAll('[data-countdown]');
        if (nodes.length === 1 && visible(nodes[0]) && readDigits(nodes[0]) === seconds)
            cachedClock = {node:nodes[0], checked:now};
    }
    function useClock(now) {
        if (!cachedClock) return false;
        const {node, checked} = cachedClock;
        cachedClock = null;
        if (!currentStep.startsWith("Chờ đồng hồ") || !node.isConnected || now < checked || now-checked >= 20000 ||
            deadline-now <= 6000 || !visible(node) || cfPause) return false;
        const seconds = readDigits(node);
        if (!(seconds > 6 && seconds <= previousSeconds &&
              Math.abs(seconds*1000-(deadline-now)) < 2000)) return false;
        if (seconds !== previousSeconds) {
            previousSeconds = seconds;
            changedAt = now;
            const target = now + seconds*1000 + 500;
            if (Math.abs(target-deadline)>800) setDeadline(target);
            showWait(now, true);
        }
        cachedClock = {node, checked};
        return true;
    }
    function pageChanged(changes) {
        if (cachedClock) {
            const {node} = cachedClock;
            if (node.isConnected && changes.every(c => node.contains(c.target) &&
                (c.type==='characterData' ||
                 (c.type==='attributes' && c.attributeName==='class' && c.target.matches('.flow-digit')) ||
                 (c.type==='childList' && [...c.addedNodes,...c.removedNodes].every(n=>n.nodeType===3))))) return;
            cachedClock = null;
            schedule(100);
        } else schedule(liteMode || document.hidden ? 900 : 250);
    }
