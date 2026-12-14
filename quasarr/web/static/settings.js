const settingsConfig = JSON.parse(document.getElementById('settings-config').textContent);
showSiteIssues(settingsConfig.issue_count);
renderSiteRequirements(document.getElementById('site-requirements'), settingsConfig.requirements, false);

let siteRevision = 0;
document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshSiteHealth();
});
async function refreshSiteHealth() {
    const revision = ++siteRevision;
    try {
        const response = await quasarrApiFetch('/api/sites', {cache: 'no-store'});
        const data = await response.json();
        if (revision !== siteRevision) return;
        if (!response.ok || !data.success) throw new Error();
        showSiteIssues(data.issue_count);
        renderSiteRequirements(document.getElementById('site-requirements'), data.sites, false);
        const health = document.getElementById('site-health');
        const total = data.sites.length;
        const working = data.sites.filter(site => site.state === 'ok').length;
        health.className = !working ? 'error' : working === total ? 'success' : 'warning';
        if (total) setMessage(health.querySelector('dd'), '{working}/{total} sites working', {working, total});
        else setMessage(health.querySelector('dd'), 'No sites added');
    } catch {
        if (revision !== siteRevision) return;
        const target = document.getElementById('site-requirements');
        target.hidden = false;
        target.replaceChildren(uiMessage('Could not refresh site status. Reload the page to check your settings.'));
    }
}

(function() {
    var urlInput = document.getElementById('urlInput');
    var copyUrlBtn = document.getElementById('copyUrl');
    var apiInput = document.getElementById('apiKeyInput');
    var toggleBtn = document.getElementById('toggleKey');
    var copyKeyBtn = document.getElementById('copyKey');

    function showCopied(button, callback) {
        const restore = busyButton(button, 'Copied!');
        setTimeout(() => {
            restore();
            if (callback) callback();
        }, 1500);
    }

    function copyToClipboard(text, button, callback) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function() {
                showCopied(button, callback);
            }).catch(function() {
                fallbackCopy(text, button, callback);
            });
        } else {
            fallbackCopy(text, button, callback);
        }
    }

    function fallbackCopy(text, button, callback) {
        var textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        try {
            if (document.execCommand('copy')) showCopied(button, callback);
            else showModal('Error', 'Copy failed. Please copy manually.');
        } catch (e) {
            showModal('Error', 'Copy failed. Please copy manually.');
        }
        document.body.removeChild(textarea);
    }

    if (copyUrlBtn) {
        copyUrlBtn.onclick = function() {
            copyToClipboard(urlInput.value, copyUrlBtn);
        };
    }

    if (copyKeyBtn) {
        copyKeyBtn.onclick = function() {
            copyToClipboard(apiInput.value, copyKeyBtn, function() {
                // Re-hide the API Key after copying
                apiInput.type = 'password';
                toggleBtn.innerText = 'Show';
            });
        };
    }

    if (toggleBtn) {
        toggleBtn.onclick = function() {
            if (apiInput.type === 'password') {
                apiInput.type = 'text';
                toggleBtn.innerText = 'Hide';
            } else {
                apiInput.type = 'password';
                toggleBtn.innerText = 'Show';
            }
        };
    }
})();

function confirmRegenerateApiKey() {
    showModal(
        'Regenerate API Key?',
        'Are you sure you want to regenerate the API Key? This will invalidate the current key.',
        [modalButton('Cancel'), modalButton('Regenerate', () => submitBrowserAction('/regenerate-api-key'), 'primary')]
    );
}

function setStatus(id, message, state = 'pending') {
    const element = document.getElementById(id);
    element.dataset.state = state;
    setMessage(element, message);
}

const deviceSection = document.getElementById('jd-device-section');
const jdUser = document.getElementById('jd-user');
const jdPass = document.getElementById('jd-pass');

function resetVerification() {
    deviceSection.hidden = true;
    setStatus('jd-status', '');
    setStatus('jd-save-status', '');
}
jdUser.addEventListener('input', resetVerification);
jdPass.addEventListener('input', resetVerification);

async function verifyJDCredentials() {
    const user = jdUser.value;
    const pass = jdPass.value;
    const button = document.getElementById('verifyJDCredentials');
    button.disabled = true;
    resetVerification();
    setStatus('jd-status', 'Verifying...');
    try {
        const response = await quasarrApiFetch('/api/jdownloader/verify', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user, pass})
        });
        const data = await response.json();
        if (jdUser.value !== user || jdPass.value !== pass) return;
        if (!data.success) {
            setStatus('jd-status', data.message || 'Verification failed', 'error');
            return;
        }
        const current = document.getElementById('jd-current-device').value;
        const select = document.getElementById('jd-device-select');
        select.replaceChildren(...data.devices.map(name => new Option(name, name, false, name === current)));
        deviceSection.hidden = false;
        setStatus('jd-status', 'Credentials verified', 'success');
    } catch (error) {
        if (jdUser.value === user && jdPass.value === pass) setStatus('jd-status', error.message, 'error');
    } finally {
        button.disabled = false;
    }
}

async function saveJDSettings() {
    const button = document.getElementById('saveJDSettings');
    const device = document.getElementById('jd-device-select').value;
    button.disabled = true;
    setStatus('jd-save-status', 'Saving...');
    try {
        const response = await quasarrApiFetch('/api/jdownloader/save', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user: jdUser.value, pass: jdPass.value, device})
        });
        const data = await response.json();
        setStatus('jd-save-status', data.message, data.success ? 'success' : 'error');
        if (data.success) {
            setTimeout(() => window.location.reload(), 1500);
            return;
        }
    } catch (error) {
        setStatus('jd-save-status', error.message, 'error');
    }
    button.disabled = false;
}

var notificationCases = settingsConfig.notification_cases;
var timeoutSlowModeKeys = settingsConfig.timeout_slow_mode_keys;
var timeoutSlowModeDefinitions = settingsConfig.timeout_slow_mode_definitions;

function collectNotificationPayload() {
    var payload = {
        discord_webhook: document.getElementById('notification-discord-webhook').value.trim(),
        telegram_bot_token: document.getElementById('notification-telegram-token').value.trim(),
        telegram_chat_id: document.getElementById('notification-telegram-chat-id').value.trim(),
        pushover_api_token: document.getElementById('notification-pushover-token').value.trim(),
        pushover_user_key: document.getElementById('notification-pushover-user-key').value.trim(),
        toggles: {},
        silent: {}
    };

    settingsConfig.notification_providers.forEach(function(provider) {
        payload.toggles[provider] = {};
        payload.silent[provider] = {};
        notificationCases.forEach(function(notificationCase) {
            var input = document.getElementById('notif-' + provider + '-' + notificationCase);
            var silentInput = document.getElementById('notif-' + provider + '-' + notificationCase + '-silent');
            payload.toggles[provider][notificationCase] = !!(input && input.checked);
            payload.silent[provider][notificationCase] = !!(silentInput && silentInput.checked);
        });
    });

    return payload;
}

async function persistNotificationSettings(showSuccessMessage) {
    var saveButton = document.getElementById('notificationSaveBtn');
    setStatus('notification-save-status', 'Saving notification settings...');

    if (saveButton) {
        saveButton.disabled = true;
        saveButton.textContent = 'Saving...';
    }

    try {
        var response = await quasarrApiFetch('/api/notifications/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(collectNotificationPayload())
        });
        var data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to save notification settings');
        }

        if (showSuccessMessage) {
            setStatus('notification-save-status', data.message, 'success');
        } else {
            setStatus('notification-save-status', '');
        }

        return { success: true, data: data };
    } catch (error) {
        setStatus('notification-save-status', error.message, 'error');
        return { success: false, error: error.message };
    } finally {
        if (saveButton) {
            saveButton.disabled = false;
            saveButton.textContent = 'Save Notification Settings';
        }
    }
}

async function saveNotificationSettings() {
    await persistNotificationSettings(true);
}

async function sendNotificationTest(provider) {
    var statusId = 'notification-' + provider + '-status';

    setStatus(statusId, 'Saving settings before test...');

    var saveResult = await persistNotificationSettings(false);
    if (!saveResult.success) {
        setStatus(statusId, 'Save failed. Fix settings and retry.', 'error');
        return;
    }

    setStatus(statusId, 'Sending test message...');

    try {
        var response = await quasarrApiFetch('/api/notifications/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider: provider })
        });
        var data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to send test message');
        }

        setStatus(statusId, data.message, 'success');
    } catch (error) {
        setStatus(statusId, error.message, 'error');
    }
}

async function saveRadarrSettings() {
    var saveButton = document.getElementById('radarrSaveBtn');
    var urlInput = document.getElementById('radarrUrl');
    var apiKeyInput = document.getElementById('radarrApiKey');
    setStatus('radarr-save-status', 'Saving Radarr settings...');

    if (saveButton) {
        saveButton.disabled = true;
        saveButton.textContent = 'Saving...';
    }

    try {
        var response = await quasarrApiFetch('/api/radarr/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                url: urlInput ? urlInput.value : '',
                api_key: apiKeyInput ? apiKeyInput.value : ''
            })
        });
        var data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to save Radarr settings');
        }
        setStatus('radarr-save-status', data.message, 'success');
        refreshSiteHealth();
    } catch (error) {
        setStatus('radarr-save-status', error.message, 'error');
    } finally {
        if (saveButton) {
            saveButton.disabled = false;
            saveButton.textContent = 'Save Radarr Settings';
        }
    }
}

function confirmClearRadarrSettings() {
    showModal(
        'Clear Radarr Settings?',
        'This removes the saved Radarr URL and API key. Sites that require Radarr will stop working until you configure it again.',
        [modalButton('Cancel'), modalButton('Clear', () => { closeModal(); clearRadarrSettings(); }, 'primary')]
    );
}

async function clearRadarrSettings() {
    var clearButton = document.getElementById('radarrClearBtn');
    var saveButton = document.getElementById('radarrSaveBtn');
    var urlInput = document.getElementById('radarrUrl');
    var apiKeyInput = document.getElementById('radarrApiKey');
    setStatus('radarr-save-status', 'Clearing Radarr settings...');

    if (clearButton) {
        clearButton.disabled = true;
        clearButton.textContent = 'Clearing...';
    }
    if (saveButton) { saveButton.disabled = true; }

    try {
        var response = await quasarrApiFetch('/api/radarr/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: '', api_key: '' })
        });
        var data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to clear Radarr settings');
        }
        if (urlInput) { urlInput.value = ''; }
        if (apiKeyInput) { apiKeyInput.value = ''; }
        setStatus('radarr-save-status', 'Radarr settings cleared', 'success');
        refreshSiteHealth();
    } catch (error) {
        setStatus('radarr-save-status', error.message, 'error');
    } finally {
        if (clearButton) {
            clearButton.disabled = false;
            clearButton.textContent = 'Clear';
        }
        if (saveButton) { saveButton.disabled = false; }
    }
}

async function saveSonarrSettings() {
    var saveButton = document.getElementById('sonarrSaveBtn');
    var urlInput = document.getElementById('sonarrUrl');
    var apiKeyInput = document.getElementById('sonarrApiKey');
    setStatus('sonarr-save-status', 'Saving Sonarr settings...');

    if (saveButton) {
        saveButton.disabled = true;
        saveButton.textContent = 'Saving...';
    }

    try {
        var response = await quasarrApiFetch('/api/sonarr/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                url: urlInput ? urlInput.value : '',
                api_key: apiKeyInput ? apiKeyInput.value : ''
            })
        });
        var data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to save Sonarr settings');
        }
        setStatus('sonarr-save-status', data.message, 'success');
        refreshSiteHealth();
    } catch (error) {
        setStatus('sonarr-save-status', error.message, 'error');
    } finally {
        if (saveButton) {
            saveButton.disabled = false;
            saveButton.textContent = 'Save Sonarr Settings';
        }
    }
}

function confirmClearSonarrSettings() {
    showModal(
        'Clear Sonarr Settings?',
        'This removes the saved Sonarr URL and API key. Sites that require Sonarr will stop working until you configure it again.',
        [modalButton('Cancel'), modalButton('Clear', () => { closeModal(); clearSonarrSettings(); }, 'primary')]
    );
}

async function clearSonarrSettings() {
    var clearButton = document.getElementById('sonarrClearBtn');
    var saveButton = document.getElementById('sonarrSaveBtn');
    var urlInput = document.getElementById('sonarrUrl');
    var apiKeyInput = document.getElementById('sonarrApiKey');
    setStatus('sonarr-save-status', 'Clearing Sonarr settings...');

    if (clearButton) {
        clearButton.disabled = true;
        clearButton.textContent = 'Clearing...';
    }
    if (saveButton) { saveButton.disabled = true; }

    try {
        var response = await quasarrApiFetch('/api/sonarr/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: '', api_key: '' })
        });
        var data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to clear Sonarr settings');
        }
        if (urlInput) { urlInput.value = ''; }
        if (apiKeyInput) { apiKeyInput.value = ''; }
        setStatus('sonarr-save-status', 'Sonarr settings cleared', 'success');
        refreshSiteHealth();
    } catch (error) {
        setStatus('sonarr-save-status', error.message, 'error');
    } finally {
        if (clearButton) {
            clearButton.disabled = false;
            clearButton.textContent = 'Clear';
        }
        if (saveButton) { saveButton.disabled = false; }
    }
}

function collectTimeoutSlowModePayload() {
    var settings = {};
    timeoutSlowModeKeys.forEach(function(timeoutKey) {
        var checkbox = document.getElementById('timeout-slow-' + timeoutKey);
        settings[timeoutKey] = !!(checkbox && checkbox.checked);
    });
    return { settings: settings };
}

function renderTimeoutSlowModeValue(timeoutKey) {
    var meta = timeoutSlowModeDefinitions[timeoutKey];
    var checkbox = document.getElementById('timeout-slow-' + timeoutKey);
    var valueElement = document.getElementById('timeout-slow-mode-value-' + timeoutKey);
    if (!meta || !checkbox || !valueElement) {
        return;
    }

    var effectiveSeconds = checkbox.checked
        ? meta.slow_seconds
        : meta.base_seconds;
    var modeLabel = checkbox.checked ? 'Slow Mode' : 'Normal';
    setMessage(valueElement, 'Current: {seconds}s ({mode})', {seconds: effectiveSeconds, mode: modeLabel});
}

function bindTimeoutSlowModePreview() {
    timeoutSlowModeKeys.forEach(function(timeoutKey) {
        var checkbox = document.getElementById('timeout-slow-' + timeoutKey);
        if (!checkbox) {
            return;
        }

        renderTimeoutSlowModeValue(timeoutKey);
        checkbox.addEventListener('change', function() {
            renderTimeoutSlowModeValue(timeoutKey);
        });
    });
}

async function saveTimeoutSlowModeSettings() {
    var saveButton = document.getElementById('timeoutSlowModeSaveBtn');
    setStatus('timeout-slow-mode-status', 'Saving timeout settings...');

    if (saveButton) {
        saveButton.disabled = true;
        saveButton.textContent = 'Saving...';
    }

    try {
        var response = await quasarrApiFetch('/api/timeouts/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(collectTimeoutSlowModePayload())
        });
        var data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Failed to save timeout settings');
        }

        if (data.settings && typeof data.settings === 'object') {
            timeoutSlowModeKeys.forEach(function(timeoutKey) {
                if (Object.prototype.hasOwnProperty.call(data.settings, timeoutKey)) {
                    var checkbox = document.getElementById('timeout-slow-' + timeoutKey);
                    if (checkbox) {
                        checkbox.checked = !!data.settings[timeoutKey];
                    }
                }
                renderTimeoutSlowModeValue(timeoutKey);
            });
        }

        setStatus('timeout-slow-mode-status', data.message, 'success');
    } catch (error) {
        setStatus('timeout-slow-mode-status', error.message, 'error');
    } finally {
        if (saveButton) {
            saveButton.disabled = false;
            saveButton.textContent = 'Save Timeout Settings';
        }
    }
}

async function saveCrypterSettings() {
    var saveButton = document.getElementById('crypterSaveBtn');
    var keys = settingsConfig.link_protection_keys;
    var checkboxes = keys.map(function(key) {
        return document.getElementById('crypter-enabled-' + key);
    });
    setStatus('crypter-status', 'Saving...');

    if (saveButton) {
        saveButton.disabled = true;
        saveButton.textContent = 'Saving...';
    }
    checkboxes.forEach(function(checkbox) {
        if (checkbox) checkbox.disabled = true;
    });

    try {
        var enabled = {};
        keys.forEach(function(key, index) {
            enabled[key] = !!(checkboxes[index] && checkboxes[index].checked);
        });
        var response = await quasarrApiFetch('/api/crypters/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: enabled })
        });
        var data = await response.json();
        if (!response.ok || !data.success) {
            throw new Error(data.message || 'Could not save kill switches');
        }

        keys.forEach(function(key, index) {
            if (checkboxes[index]) checkboxes[index].checked = !!data.enabled[key];
        });
        setStatus('crypter-status', data.message, 'success');
    } catch (error) {
        setStatus('crypter-status', error.message, 'error');
    } finally {
        if (saveButton) {
            saveButton.disabled = false;
            saveButton.textContent = 'Save Kill Switches';
        }
        checkboxes.forEach(function(checkbox) {
            if (checkbox) checkbox.disabled = false;
        });
    }
}

bindTimeoutSlowModePreview();

document.getElementById('confirmRegenerateApiKey').addEventListener('click', () => confirmRegenerateApiKey());
document.getElementById('timeoutSlowModeSaveBtn').addEventListener('click', () => saveTimeoutSlowModeSettings());
document.getElementById('verifyJDCredentials').addEventListener('click', () => verifyJDCredentials());
document.getElementById('saveJDSettings').addEventListener('click', () => saveJDSettings());
document.getElementById('radarrSaveBtn').addEventListener('click', () => saveRadarrSettings());
document.getElementById('radarrClearBtn').addEventListener('click', () => confirmClearRadarrSettings());
document.getElementById('sonarrSaveBtn').addEventListener('click', () => saveSonarrSettings());
document.getElementById('sonarrClearBtn').addEventListener('click', () => confirmClearSonarrSettings());
document.getElementById('crypterSaveBtn').addEventListener('click', () => saveCrypterSettings());
document.getElementById('notificationSaveBtn').addEventListener('click', () => saveNotificationSettings());
for (const button of document.querySelectorAll('[data-test-provider]')) {
    button.addEventListener('click', () => sendNotificationTest(button.dataset.testProvider));
}
