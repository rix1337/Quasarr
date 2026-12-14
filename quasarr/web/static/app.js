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

// Keep the original forms mounted as the viewport changes, including unsaved edits.
(() => {
    const menu = document.getElementById('settings-menu');
    if (!menu) return;
    const workspace = menu.closest('.settings-workspace');
    const sections = [...workspace.querySelectorAll('.settings-panels > .section > details')];
    const wide = matchMedia('(min-width: 1020px)');
    let selected = sections[0];
    const buttons = sections.map(section => {
        const label = section.querySelector('summary');
        const button = document.createElement('button');
        button.type = 'button';
        button.setAttribute('aria-controls', section.id);
        for (const child of label.children) button.append(child.cloneNode(true));
        button.onclick = () => { selected = section; render(); };
        section.addEventListener('toggle', () => { if (!wide.matches && section.open) selected = section; });
        menu.append(button);
        return button;
    });
    function render() {
        workspace.classList.toggle('split', wide.matches);
        menu.hidden = !wide.matches;
        sections.forEach((section, index) => {
            const label = section.querySelector('summary');
            if (wide.matches) {
                section.open = section === selected;
                label.tabIndex = -1;
            } else label.removeAttribute('tabindex');
            buttons[index].setAttribute('aria-pressed', String(section === selected));
        });
    }
    function revealSetting() {
        const target = document.getElementById(location.hash.slice(1));
        const section = target?.closest('details');
        if (!sections.includes(section)) return;
        selected = section;
        section.open = true;
        render();
        const focus = target === section ? section.querySelector('input') : target;
        focus.focus({preventScroll: true});
        (target.closest('.notification-provider-card') || section).scrollIntoView({block: 'start'});
    }
    wide.addEventListener('change', render);
    window.addEventListener('hashchange', revealSetting);
    document.getElementById('site-requirements').addEventListener('click', event => {
        if (event.target.closest('a')?.hash === location.hash) revealSetting();
    });
    render();
    revealSetting();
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
    const action = document.getElementById('captcha-action');
    const empty = document.getElementById('queue-empty');
    let timer, pending = false;
    function display(count) {
        if (!Number.isSafeInteger(count) || count < 0) return;
        const text = String(count);
        showNavCount('captcha', count);
        if (empty) {
            empty.hidden = count > 0;
            document.getElementById('queue-arrived').hidden = count === 0;
        }
        if (action) {
            action.querySelector('.captcha-count').textContent = text;
            action.hidden = count === 0;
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
    if (action) {
        display(Number(action.querySelector('.captcha-count').textContent));
        if (browserKey) timer = setTimeout(refresh, 30000);
    } else refresh();
})();
