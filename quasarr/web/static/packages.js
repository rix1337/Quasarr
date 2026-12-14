// Background refresh - fetches content via AJAX, waits 5s between refresh cycles
let refreshPaused = false;
let slowConnection = false;
let refreshTimer = null;
let isFetching = false;
const SCROLL_STORAGE_KEY = 'quasarr_packages_scroll_y';

function saveScrollPosition() {
    sessionStorage.setItem(SCROLL_STORAGE_KEY, String(window.scrollY || 0));
}

function restoreScrollPosition() {
    const saved = Number(sessionStorage.getItem(SCROLL_STORAGE_KEY) || '0');
    if (!Number.isFinite(saved)) return;

    window.scrollTo(0, saved);
}

async function refreshContent() {
    if (refreshPaused) return;
    if (isFetching) return;

    isFetching = true;
    const startTime = Date.now();
    const warningEl = document.getElementById('slow-warning');

    // Save scroll position before refresh
    saveScrollPosition();

    // Show warning after 5s if still loading
    const slowTimer = setTimeout(() => {
        slowConnection = true;
        if (warningEl) warningEl.hidden = false;
    }, 5000);

    try {
        const response = await quasarrApiFetch('/api/packages/content');
        const elapsed = Date.now() - startTime;

        clearTimeout(slowTimer);

        // Update slow connection state
        if (elapsed < 5000) {
            slowConnection = false;
            if (warningEl) warningEl.hidden = true;
        } else {
            slowConnection = true;
            if (warningEl) warningEl.hidden = false;
        }

        if (response.ok && !response.redirected) {
            const html = await response.text();
            const container = document.getElementById('packages-content');
            if (container && html && !refreshPaused) {
                // This endpoint returns the same server-rendered fragment as the initial page.
                const fragment = new DOMParser().parseFromString(html, 'text/html');
                container.replaceChildren(...fragment.body.childNodes);
                restoreCollapseState();
                // Restore scroll position after content update
                restoreScrollPosition();
                requestAnimationFrame(restoreScrollPosition);
            }
        }
    } catch (e) {
        clearTimeout(slowTimer);
    } finally {
        isFetching = false;
    }

    // Only schedule next refresh if not paused
    if (!refreshPaused) {
        if (refreshTimer) clearTimeout(refreshTimer);
        refreshTimer = setTimeout(refreshContent, 5000);
    }
}

function restoreCollapseState() {
    const otherDetails = document.getElementById('otherPackagesDetails');
    const otherSummary = document.getElementById('otherPackagesSummary');
    if (otherDetails && otherSummary) {
        const count = otherSummary.dataset.count;
        setMessage(otherSummary, 'Show other packages ({count})', {count});
        if (localStorage.getItem('otherPackagesOpen') === 'true') {
            otherDetails.open = true;
            setMessage(otherSummary, 'Hide other packages ({count})', {count});
        }
        // Re-attach event listener
        otherDetails.addEventListener('toggle', function() {
            localStorage.setItem('otherPackagesOpen', this.open);
            const summaryEl = document.getElementById('otherPackagesSummary');
            if (summaryEl) {
                setMessage(summaryEl, this.open ? 'Hide other packages ({count})' : 'Show other packages ({count})', {count});
            }
        });
    }
}

// Initial collapse state setup
restoreCollapseState();
restoreScrollPosition();
window.addEventListener('scroll', saveScrollPosition, { passive: true });

// Clear status message from URL after display and auto-hide after 5s
if (window.location.search.includes('deleted=')) {
    const url = new URL(window.location);
    url.searchParams.delete('deleted');
    window.history.replaceState({}, '', url);

    // Hide the status message after 5 seconds
    const statusMsg = document.querySelector('.status-message');
    if (statusMsg) {
        setTimeout(() => {
            statusMsg.style.transition = 'opacity 0.3s';
            statusMsg.style.opacity = '0';
            setTimeout(() => statusMsg.remove(), 300);
        }, 5000);
    }

}
refreshTimer = setTimeout(refreshContent, 5000);

function packageModal(title, content, buttons) {
    clearTimeout(refreshTimer);
    refreshPaused = true;
    const dialog = showModal(title, content, buttons);
    dialog.addEventListener('close', () => {
        refreshPaused = false;
        refreshContent();
    });
}

function confirmDelete(packageId, packageName) {
    const content = uiNode('div');
    content.append(uiNode('p', 'modal-package-name', packageName),
        uiNode('p', 'modal-warning', 'This will permanently delete the package AND all associated files from disk. This action cannot be undone!'));
    packageModal('Delete Package?', content, [
        modalButton('Back'),
        modalButton('Delete Package & Files', () =>
            submitBrowserAction('/packages/delete/' + encodeURIComponent(packageId), packageName), 'danger')
    ]);
}

function showPackageDetails({id, name, category, isArchive, extractionStatus, eta, size, percentage, status, storage, isCaptcha}) {
    const content = uiNode('dl', 'package-facts');
    function fact(label, value, localize = false) {
        const description = uiNode('dd', '', value);
        if (localize) description.dataset.ui = '';
        else description.translate = false;
        content.append(uiNode('dt', '', label), description);
    }
    fact('Name:', name);
    if (storage) fact('Storage:', storage);
    fact('ID:', id);
    fact('Status:', status, true);
    if (percentage) fact('Percentage:', percentage + '%');
    if (size) fact('Size:', size);
    if (eta) fact('ETA:', eta);
    fact('Category:', category);
    fact('Archive:', isArchive);
    if (extractionStatus) fact('Extraction Status:', extractionStatus, true);
    const buttons = [modalButton('Back')];
    if (isCaptcha) buttons.push(modalButton('Solve CAPTCHA', () => solvePackage(id), 'primary', 'solve-package'));
    packageModal('Package Details', content, buttons);
}

function solvePackage(id) {
    location.href = '/captcha?package_id=' + encodeURIComponent(id);
}

// The list is replaced during refresh, so keep one listener on its parent.
document.getElementById('packages-content').addEventListener('click', event => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    const details = JSON.parse(button.closest('[data-package]').dataset.package);
    switch (button.dataset.action) {
        case 'info': showPackageDetails(details); break;
        case 'delete': confirmDelete(details.id, details.name); break;
        case 'solve': solvePackage(details.id); break;
    }
});
