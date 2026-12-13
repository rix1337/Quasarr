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
        if (warningEl) warningEl.style.display = 'block';
    }, 5000);

    try {
        const response = await quasarrApiFetch('/api/packages/content');
        const elapsed = Date.now() - startTime;

        clearTimeout(slowTimer);

        // Update slow connection state
        if (elapsed < 5000) {
            slowConnection = false;
            if (warningEl) warningEl.style.display = 'none';
        } else {
            slowConnection = true;
            if (warningEl) warningEl.style.display = 'block';
        }

        if (response.ok) {
            const html = await response.text();
            const container = document.getElementById('packages-content');
            if (container && html) {
                container.innerHTML = html;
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
        const count = otherSummary.textContent.match(/\d+/)?.[0] || '0';
        setMessage(otherSummary, 'Show other packages ({count})', {count});
        if (localStorage.getItem('otherPackagesOpen') === 'true') {
            otherDetails.open = true;
            setMessage(otherSummary, 'Hide other packages ({count})', {count});
        }
        // Re-attach event listener
        otherDetails.onclick = null;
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

    // Reset refresh - start fresh 5s countdown after delete
    setTimeout(refreshContent, 5000);
} else {
    // Normal start - 5s delay
    setTimeout(refreshContent, 5000);
}

// Delete modal
let deletePackageId = null;
let deletePackageName = null;

function confirmDelete(packageId, packageName) {
    // Stop any pending refresh
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshPaused = true;

    deletePackageId = packageId;
    deletePackageName = packageName;

    const content = `
        <p class="modal-package-name" style="font-weight: 500; word-break: break-word; padding: 10px; background: var(--code-bg, #f5f5f5); border-radius: 6px; margin: 10px 0;">${packageText(packageName)}</p>
        <div class="modal-warning" style="background: var(--error-msg-bg, #ffebee); color: var(--error-msg-color, #c62828); padding: 12px; border-radius: 6px; margin: 15px 0; font-size: 0.9em; text-align: left;">
            <strong>⛔ Warning:</strong> This will permanently delete the package AND all associated files from disk. This action cannot be undone!
        </div>
    `;

    const buttons = `
        <button class="btn-secondary" onclick="closeModal()">Back</button>
        <button class="btn-danger" onclick="performDelete()">🗑️ Delete Package & Files</button>
    `;

    showModal('🗑️ Delete Package?', content, buttons);
}

function performDelete() {
    if (deletePackageId) {
        submitBrowserAction('/packages/delete/' + encodeURIComponent(deletePackageId), deletePackageName);
    }
}

// Show package details modal
function showPackageDetails({id, name, category, isArchive, extractionStatus, eta, size, percentage, status, storage, isCaptcha}) {
    // Stop any pending refresh
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshPaused = true;

    let captchaBtn = '';
    if (isCaptcha) {
        captchaBtn = `<button class="btn-small primary-thin" id="solve-package">🔓 Solve CAPTCHA</button>`;
    }

    const content = `
        <div style="text-align: left; padding: 10px;">
            <p style="margin-bottom: 8px;"><strong>Name:</strong></p><p style="font-family: monospace; text-align: center; background: var(--code-bg, #eee); padding: 4px; border-radius: 4px; word-break: break-word;">${packageText(name)}</p>
            ${storage ? `<p style="margin-bottom: 4px;"><strong>Storage:</strong></p><p style="margin-bottom: 8px; font-family: monospace; text-align: center; background: var(--code-bg, #eee); padding: 4px; border-radius: 4px; word-break: break-all;">${packageText(storage)}</p>` : ''}
            <p style="margin-bottom: 4px;"><strong>ID:</strong></p><p style="margin-bottom: 8px; font-family: monospace; text-align: center; background: var(--code-bg, #eee); padding: 4px; border-radius: 4px;">${packageText(id)}</p>
            <p style="margin-bottom: 8px;"><strong>Status:</strong> ${packageText(status)}</p>
            ${percentage ? `<p style="margin-bottom: 8px;"><strong>Percentage:</strong> ${packageText(percentage)}%</p>` : ''}
            ${size ? `<p style="margin-bottom: 8px;"><strong>Size:</strong> ${packageText(size)}</p>` : ''}
            ${eta ? `<p style="margin-bottom: 8px;"><strong>ETA:</strong> ${packageText(eta)}</p>` : ''}
            <p style="margin-bottom: 8px;"><strong>Category:</strong> ${packageText(category)}</p>
            <p style="margin-bottom: 8px;"><strong>Archive:</strong> ${packageText(isArchive)}</p>
            ${extractionStatus ? `<p style="margin-bottom: 8px;"><strong>Extraction Status:</strong> ${packageText(extractionStatus)}</p>` : ''}
        </div>
    `;

    const buttons = `
        <button class="btn-secondary" onclick="closeModal()">Back</button>
        ${captchaBtn}
    `;

    showModal('ℹ️ Package Details', content, buttons);
    if (isCaptcha) document.getElementById('solve-package').onclick = () => solvePackage(id);
}

// Hook into modal closing to resume refresh
document.addEventListener('DOMContentLoaded', function() {
    const baseCloseModal = window.closeModal;
    window.closeModal = function() {
        if (baseCloseModal) baseCloseModal();

        // Clear any existing timer to prevent duplicates
        if (refreshTimer) clearTimeout(refreshTimer);

        refreshPaused = false;
        refreshContent();
    };
});

function packageText(value) {
    const node = document.createElement('span');
    node.textContent = value;
    return node.innerHTML;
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
