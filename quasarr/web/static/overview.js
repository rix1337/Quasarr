const settingsConfig = JSON.parse(document.getElementById('settings-config').textContent);

// Old links pointed at a section of this page; each section now has its own page.
(() => {
    const page = settingsConfig.anchors[decodeURIComponent(location.hash.slice(1))];
    if (page) location.replace('/settings/' + page + location.hash);
})();

showSiteIssues(settingsConfig.issue_count);

// The tile shows how long Quasarr has been running, in the language of the page.
function showUptime() {
    const element = document.getElementById('quasarr-uptime');
    if (!element) return;
    const started = Date.parse(element.dataset.started);
    if (!started) return;
    const seconds = Math.max(0, (Date.now() - started) / 1000);
    const units = [['day', 86400], ['hour', 3600], ['minute', 60]];
    const [unit, size] = units.find(([, size]) => seconds >= size) || units[2];
    const format = new Intl.RelativeTimeFormat(document.documentElement.lang || undefined, {numeric: 'auto'});
    const when = format.format(-Math.floor(seconds / size), unit);
    setMessage(element, 'Started {when}', {when});
}
showUptime();
setInterval(showUptime, 60000);

let siteRevision = 0;
document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshSiteHealth();
});
async function refreshSiteHealth() {
    const revision = ++siteRevision;
    try {
        const response = await quasarrApiFetch('/api/sites?view=list', {cache: 'no-store'});
        const data = await response.json();
        if (revision !== siteRevision) return;
        if (!response.ok || !data.success) throw new Error();
        showSiteIssues(data.issue_count);
        const tile = document.getElementById('tile-sites');
        const total = data.sites.length;
        const working = data.sites.filter(site => site.state === 'ok').length;
        const needs = data.issue_count;
        // red only when a site is broken; a site that needs you, or none added yet, is amber
        const broken = data.sites.filter(site => site.state === 'error').length;
        tile.querySelector('.status-light').className = 'status-light ' + (!total || broken ? (broken ? 'error' : 'warn') : needs || working !== total ? 'warn' : 'ok');
        const status = tile.querySelector('.tile-status');
        if (!total) setMessage(status, 'No sites added');
        else if (!needs) setMessage(status, '{working} working', {working});
        else if (!working) setMessage(status, needs === 1 ? '1 needs you' : '{count} need you', {count: needs});
        else if (needs === 1) setMessage(status, '{working} working · 1 needs you', {working});
        else setMessage(status, '{working} working · {count} need you', {working, count: needs});
    } catch {
        // The tile keeps its last text; the Sites page shows the details.
    }
}

// Packages: what JDownloader is doing right now, from the same status the Packages page uses.
let packageRevision = 0;
async function refreshPackages() {
    const revision = ++packageRevision;
    const tile = document.getElementById('tile-packages');
    try {
        const response = await quasarrApiFetch('/api/packages/status', {cache: 'no-store'});
        const data = await response.json();
        if (revision !== packageRevision || !response.ok) return;
        let state = 'none';
        let key = 'Needs JDownloader';
        let values = {};
        if (data.connected) {
            state = data.queue_count ? 'ok' : 'none';
            key = data.queue_count ? '{count} downloading' : 'Nothing downloading';
            values = {count: data.queue_count};
        }
        tile.querySelector('.status-light').className = 'status-light ' + state;
        setMessage(tile.querySelector('.packages-status'), key, values);
    } catch {
        // The tile keeps its last text; the Packages page shows the details.
    }
}
refreshPackages();
document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshPackages();
});
