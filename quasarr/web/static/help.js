// Copy the pyLoad script from the built-in guide.
(() => {
    const button = document.getElementById('pyload-script-copy');
    const code = document.getElementById('pyload-script');
    const status = document.getElementById('pyload-script-status');
    if (!button || !code) return;

    // Browsers offer the clipboard API only over HTTPS or on localhost.
    function fallbackCopy() {
        const selection = window.getSelection();
        if (!selection) return false;
        const range = document.createRange();
        range.selectNodeContents(code);
        selection.removeAllRanges();
        selection.addRange(range);
        try {
            const copied = document.execCommand('copy');
            // A failed copy leaves the script selected for a manual one.
            if (copied) selection.removeAllRanges();
            return copied;
        } catch {
            return false;
        }
    }

    button.addEventListener('click', async () => {
        let copied;
        try {
            await navigator.clipboard.writeText(code.textContent);
            copied = true;
        } catch {
            copied = fallbackCopy();
        }
        Groups.note(status, copied ? 'success' : 'error',
            copied ? 'Copied!' : 'Copy failed. Please copy manually.');
    });
})();
