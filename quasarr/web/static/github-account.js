(() => {
    function isPlainClick(event) {
        return !event.defaultPrevented && !event.metaKey && !event.ctrlKey
            && !event.shiftKey && !event.altKey;
    }

    function openExternal(url) {
        const tab = window.open(url, '_blank');
        if (tab) tab.opener = null;
        else location.assign(url);
    }

    const keyLink = document.getElementById('twocaptcha-key-link');
    keyLink?.addEventListener('click', event => {
        if (event.defaultPrevented) return;
        const destination = new URL(keyLink.href);
        destination.searchParams.set('from', '27506687');
        keyLink.href = destination.href;

        if (!isPlainClick(event)) return;
        event.preventDefault();
        openExternal(destination.href);
    });

    const balanceLine = document.getElementById('twocaptcha-balance');
    if (balanceLine) {
        fetch('/settings/github/balance', {headers: {'Accept': 'application/json'}})
            .then(response => (response.ok ? response.json() : null))
            .then(data => {
                if (!data || !data.available) return;
                window.setMessage(balanceLine, '{credits} credits remaining', {credits: data.credits});
            })
            .catch(() => {});
    }

    const account = document.getElementById('github-account');
    const code = document.getElementById('github-device-code');
    if (!account || !code) return;

    const copyButton = document.getElementById('github-device-copy');
    const copyStatus = document.getElementById('github-copy-status');
    const openLink = account.querySelector('.github-device-open');

    function fallbackCopy() {
        const selection = window.getSelection();
        if (!selection) return false;
        const range = document.createRange();
        range.selectNodeContents(code);
        selection.removeAllRanges();
        selection.addRange(range);
        try {
            const copied = document.execCommand('copy');
            if (copied) selection.removeAllRanges();
            return copied;
        } catch {
            return false;
        }
    }

    copyButton?.addEventListener('click', async () => {
        let copied;
        try {
            await navigator.clipboard.writeText(code.textContent.trim());
            copied = true;
        } catch {
            copied = fallbackCopy();
        }
        Groups.note(copyStatus, copied ? 'success' : 'error',
            copied ? 'Copied!' : 'Copy failed. Please copy manually.');
    });

    const POLL_INTERVAL = 2000;
    const POLL_WINDOW = 120000;
    let deadline = Date.now() + POLL_WINDOW;
    let polling = false;

    async function checkOnce() {
        try {
            const response = await fetch('/settings/github', {
                method: 'POST',
                body: new URLSearchParams({
                    csrf: account.querySelector('input[name="csrf"]')?.value || '',
                    action: 'check',
                }),
            });
            if (!response.ok || response.redirected) return false;
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const updated = page.getElementById('github-account');
            if (!updated) return false;
            if (!updated.querySelector('#github-device-code')) {
                account.replaceChildren(...updated.childNodes);
                return true;
            }
            const notice = updated.querySelector('[role="status"]');
            const current = account.querySelector('[role="status"]');
            if (notice && current) current.replaceWith(notice);
        } catch {
            // Retry brief network interruptions while the authorization page is open.
        }
        return false;
    }

    async function poll() {
        if (polling) return;
        polling = true;
        try {
            while (Date.now() < deadline) {
                if (await checkOnce()) return;
                if (Date.now() >= deadline) break;
                await new Promise(resolve => window.setTimeout(resolve, POLL_INTERVAL));
            }
        } finally {
            polling = false;
        }
    }

    function startPolling() {
        deadline = Date.now() + POLL_WINDOW;
        poll();
    }

    openLink?.addEventListener('click', startPolling);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden && Date.now() < deadline) poll();
    });

    startPolling();
})();
