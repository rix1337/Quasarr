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

    const account = document.getElementById('github-account');
    const submit = account?.querySelector('button[name="action"][value="check"]');
    const form = submit?.form;
    if (!form) return;

    const copyButton = document.getElementById('github-device-copy');
    const code = document.getElementById('github-device-code');
    const copyStatus = document.getElementById('github-copy-status');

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

    async function poll() {
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                body: new URLSearchParams(new FormData(form, submit)),
            });
            if (!response.ok || response.redirected) return;
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const updated = page.getElementById('github-account');
            if (!updated) return;
            account.querySelector('[role="status"]').replaceWith(
                updated.querySelector('[role="status"]'),
            );
            if (!updated.querySelector('button[name="action"][value="check"]')) {
                account.replaceChildren(...updated.childNodes);
                return;
            }
        } catch {
            // Retry brief network interruptions while the authorization page is open.
        }
        window.setTimeout(poll, 5000);
    }

    window.setTimeout(poll, 5000);
})();
