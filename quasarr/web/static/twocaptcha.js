// The 2Captcha account on the overview, the settings and the CAPTCHA solving page. Pages render
// the last known balance; this asks for the current one after they are shown.
(() => {
    document.addEventListener('click', event => {
        const link = event.target.closest?.('a[data-twocaptcha]');
        if (!link || event.defaultPrevented) return;
        const destination = new URL(link.href);
        destination.searchParams.set('from', '27506687');
        link.href = destination.href;

        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const tab = window.open(destination.href, '_blank');
        if (tab) tab.opener = null;
        else location.assign(destination.href);
    });

    function showStatus(status) {
        const places = [
            ['tile-github', '.tile-status'],
            ['card-github', '.card-status'],
            ['solving-status', '[data-msg]'],
        ];
        for (const [id, text] of places) {
            const place = document.getElementById(id);
            if (!place) continue;
            place.querySelector('.status-light').className = 'status-light ' + status.state;
            setMessage(place.querySelector(text), status.key, status.values || {});
        }
    }

    function showAlert(alert) {
        const box = document.getElementById('solving-alert');
        if (!box) return;
        if (alert) {
            box.className = 'solving-alert ' + alert.state;
            setMessage(box.querySelector('.solving-alert-text'), alert.key, alert.values || {});
            setMessage(box.querySelector('a > span'), alert.action);
        }
        box.hidden = !alert;
    }

    function showBalance(balance) {
        const line = document.getElementById('twocaptcha-balance');
        if (!line || !balance) return;
        line.dataset.state = balance.state;
        setMessage(line, balance.key, balance.values || {});
    }

    let revision = 0;
    async function refresh() {
        const current = ++revision;
        try {
            const response = await fetch('/settings/github/balance', {
                headers: {'Accept': 'application/json'}, cache: 'no-store',
            });
            if (!response.ok || response.redirected) return;
            const data = await response.json();
            if (current !== revision || !data.available) return;
            showStatus(data.status);
            showAlert(data.alert);
            showBalance(data.balance);
        } catch {
            // The page keeps the last known balance.
        }
    }
    window.refreshTwocaptcha = refresh;

    document.addEventListener('DOMContentLoaded', refresh);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) refresh();
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) refresh();
    });
})();
