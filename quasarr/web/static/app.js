// Setup and the first visit to a CAPTCHA provider both require a short read-through.
function showCountdown(label, seconds, complete) {
    const end = Date.now() + seconds * 1000;
    function tick() {
        const remaining = Math.ceil((end - Date.now()) / 1000);
        if (remaining <= 0) {
            clearInterval(timer);
            complete();
            return;
        }
        setMessage(label, 'Continue in {seconds} s', {seconds: remaining});
    }
    const timer = setInterval(tick, 1000);
    tick();
    return timer;
}

(() => {
    const toggle = document.querySelector('.menu-toggle');
    if (!toggle) return;
    const bar = toggle.closest('header');
    const expanded = () => toggle.getAttribute('aria-expanded') === 'true';
    const setOpen = value => toggle.setAttribute('aria-expanded', String(value));
    toggle.addEventListener('click', () => setOpen(!expanded()));
    const sites = document.querySelector('.sites-shortcut');
    if (document.getElementById('sites')) {
        sites.href = '#sites';
    } else if (document.getElementById('wizard')) {
        sites.target = '_blank';
        sites.rel = 'noopener';
    }
    // Sites and Overview already load the assessment used for their checklists.
    if (!document.getElementById('site-requirements') && browserKey) {
        refreshSiteIssues();
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) refreshSiteIssues();
        });
    }
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && expanded() && toggle.offsetWidth) {
            setOpen(false);
            toggle.focus();
        }
    });
    document.addEventListener('click', event => {
        if (!bar.contains(event.target)) setOpen(false);
    });
    window.matchMedia('(max-width: 920px)').addEventListener('change', () => setOpen(false));
})();

(() => {
    const group = document.getElementById('category-switch');
    if (!group) return;
    const buttons = [...group.querySelectorAll('button')];
    function select(button) {
        for (const option of buttons) {
            option.setAttribute('aria-pressed', String(button === option));
            document.getElementById(option.getAttribute('aria-controls')).hidden = option !== button;
        }
    }
    for (const button of buttons) button.onclick = () => select(button);
    group.hidden = false;
    select(buttons[0]);
})();

(() => {
    const field = document.getElementById('package-filter');
    if (!field) return;
    const list = document.getElementById('packages-content');
    function filter() {
        const query = field.value.trim().toLowerCase();
        let found = false;
        for (const card of list.querySelectorAll('.package-card')) {
            card.hidden = !card.querySelector('.package-name').textContent.toLowerCase().includes(query);
            if (!card.hidden) found = true;
        }
        document.getElementById('no-packages-found').hidden = !query || found;
    }
    field.oninput = filter;
    new MutationObserver(filter).observe(list, {childList:true});
})();

// Only the runtime navigation needs the queue count. Never reload an open form.
(() => {
    const badge = document.getElementById('captcha-badge');
    if (!badge) return;
    const empty = document.getElementById('queue-empty');
    let timer, pending = false;
    function display(count) {
        if (!Number.isSafeInteger(count) || count < 0) return;
        showNavCount('captcha', count);
        if (empty) {
            empty.hidden = count > 0;
            document.getElementById('queue-arrived').hidden = count === 0;
        }
        const tile = document.querySelector('.captcha-status');
        if (tile) {
            setMessage(tile, count ? '{count} waiting' : 'Nothing waiting', {count});
            tile.closest('.tile').querySelector('.status-light').className = 'status-light ' + (count ? 'warn' : 'ok');
        }
    }
    async function refresh() {
        clearTimeout(timer);
        if (document.hidden || pending || !browserKey) return;
        pending = true;
        const controller = new AbortController();
        const abort = setTimeout(() => controller.abort(), 10000);
        try {
            const response = await quasarrApiFetch('/api/captcha/pending', {
                cache: 'no-store', signal: controller.signal
            });
            if (response.ok) display((await response.json()).count);
        } catch {
            // A failed refresh gives no evidence that the queue is empty.
        } finally {
            clearTimeout(abort);
            pending = false;
            if (!document.hidden) timer = setTimeout(refresh, 30000);
        }
    }
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
    refresh();
})();

// iOS keeps the layout viewport under the keyboard, so a fixed bottom sheet would sit
// behind it. Expose the keyboard inset and the visible height to CSS from the visual viewport.
(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    const sync = () => {
        const keyboard = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
        root.style.setProperty('--keyboard-inset', keyboard + 'px');
        root.style.setProperty('--viewport-height', viewport.height + 'px');
    };
    viewport.addEventListener('resize', sync);
    viewport.addEventListener('scroll', sync);
    window.addEventListener('resize', sync);
    sync();
})();

// The link at the top of a subpage names the page it leads to. Arriving from its parent
// or from another section goes back in history, which keeps the scroll position. Pages of
// the same section, such as two sites or two settings, are no way back: they lead up.
(() => {
    const crumb = document.querySelector('.crumb-up');
    if (!crumb) return;

    const section = path => path.split('/')[1];
    const from = document.referrer ? new URL(document.referrer) : null;
    const inApp = from?.origin === location.origin && history.length > 1;
    const fromParent = inApp && from.pathname === new URL(crumb.href).pathname;
    const fromElsewhere = inApp && !fromParent && section(from.pathname) !== section(location.pathname);

    if (fromElsewhere) {
        const page = [...document.querySelectorAll('.primary-nav a')]
            .find(link => link.getAttribute('href') === from.pathname);
        crumb.setAttribute('href', from.pathname + from.search);
        window.setMessage(crumb.querySelector('[data-ui]'), page?.querySelector('[data-ui]').textContent || 'Back');
    }

    crumb.addEventListener('click', event => {
        if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey
            || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (fromParent || fromElsewhere) history.back();
        else location.replace(crumb.href);
    });

    // a jump inside the page must not become the step that history.back() undoes
    document.addEventListener('click', event => {
        const jump = event.target.closest('a[href^="#"]');
        if (!jump || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey
            || event.shiftKey || event.altKey) return;
        event.preventDefault();
        location.replace(jump.hash);
    });
})();
