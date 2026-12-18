(() => {
    const account = document.getElementById('github-account');
    const form = account?.querySelector('input[name="action"][value="check"]')?.form;
    if (!form) return;

    async function poll() {
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                body: new URLSearchParams(new FormData(form)),
            });
            if (!response.ok || response.redirected) return;
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const updated = page.getElementById('github-account');
            if (!updated) return;
            account.querySelector('[role="status"]').replaceWith(
                updated.querySelector('[role="status"]'),
            );
            if (!updated.querySelector('input[name="action"][value="check"]')) {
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
