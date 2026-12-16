// The overview of settings keeps its lights current when the tab is shown again.
const settingsConfig = JSON.parse(document.getElementById('settings-config').textContent);

let statusRevision = 0;
async function refreshStatus() {
    const revision = ++statusRevision;
    try {
        const response = await quasarrApiFetch(settingsConfig.status_url, {cache: 'no-store'});
        const data = await response.json();
        if (revision !== statusRevision || !response.ok || !data.success) return;
        for (const [slug, entry] of Object.entries(data.status)) {
            const row = document.getElementById('card-' + slug);
            if (!row) continue;
            const value = row.querySelector('.row-value');
            let dot = value.querySelector('.status-light');
            if (entry.state && !dot) {
                dot = document.createElement('span');
                dot.setAttribute('aria-hidden', 'true');
                value.prepend(dot);
            }
            if (dot) dot.className = 'status-light ' + entry.state;
            setMessage(row.querySelector('.card-status'), entry.key, entry.values || {});
        }
    } catch {
        // Keep the lights that are shown; nothing here is worth an error.
    }
}
document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshStatus();
});
window.addEventListener('pageshow', event => {
    if (event.persisted) refreshStatus();
});
