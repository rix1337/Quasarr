(() => {
    const result = document.querySelector('[data-clear]');
    if (result?.dataset.clear) localStorage.removeItem('captcha_attempts_' + result.dataset.clear);

    const hint = document.getElementById('sponsors-hint');
    if (hint) {
        setMessage(hint.querySelector('span'), 'Manual CAPTCHAs today: {today}. Last 30 days: {month}, roughly {minutes} minutes.', hint.dataset);
        hint.hidden = localStorage.getItem('sponsorsHintHidden') === new Date().toDateString();
        hint.querySelector('button').onclick = () => {
            localStorage.setItem('sponsorsHintHidden', new Date().toDateString());
            hint.hidden = true;
        };
    }

    const challenge = document.querySelector('.challenge');
    if (!challenge) return;
    const guide = document.getElementById('setup-guide');
    const ready = document.getElementById('script-ready');
    const countdown = document.getElementById('script-countdown');
    let timer;
    const open = document.getElementById('open-provider');
    const manual = document.getElementById('bypass-form');
    const submit = manual.querySelector('[type=submit]');
    const attempts = 'captcha_attempts_' + challenge.dataset.package;
    const warning = document.getElementById('failed-attempts-warning');

    function refresh() {
        ready.checked = localStorage.getItem(challenge.dataset.guide) === 'true';
        clearInterval(timer);
        ready.disabled = !ready.checked;
        countdown.hidden = ready.checked;
        if (!ready.checked) {
            timer = showCountdown(countdown, 5, () => {
                countdown.hidden = true;
                ready.disabled = false;
            });
        }
        guide.open = !ready.checked;
        open.disabled = !ready.checked;
        submit.disabled = false;
        warning.hidden = Number(localStorage.getItem(attempts)) < 2;
    }
    function recordAttempt() {
        localStorage.setItem(attempts, String(Number(localStorage.getItem(attempts)) + 1));
    }
    ready.onchange = () => {
        open.disabled = !ready.checked;
        if (!ready.checked) {
            localStorage.removeItem(challenge.dataset.guide);
            refresh();
        }
    };
    open.onclick = () => {
        localStorage.setItem(challenge.dataset.guide, 'true');
        recordAttempt();
        open.disabled = true;
        const destination = new URL(open.dataset.destination);
        const language = document.documentElement.lang;
        if (document.getElementById('ui-language')?.value === language) {
            destination.search += (destination.search ? '&' : '?') + 'quasarr_lang=' + language;
        }
        location.assign(destination.href);
    };
    manual.onsubmit = event => {
        if (submit.disabled) return event.preventDefault();
        submit.disabled = true;
        recordAttempt();
    };
    window.addEventListener('pageshow', refresh);
})();
