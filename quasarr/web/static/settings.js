const settingsConfig = JSON.parse(document.getElementById('settings-config').textContent);
(function() {
    var urlInput = document.getElementById('urlInput');
    var copyUrlBtn = document.getElementById('copyUrl');
    var apiInput = document.getElementById('apiKeyInput');
    var toggleBtn = document.getElementById('toggleKey');
    var copyKeyBtn = document.getElementById('copyKey');

    function copyToClipboard(text, button, callback) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function() {
                var originalText = button.innerText;
                button.innerText = 'Copied!';
                setTimeout(function() {
                    button.innerText = originalText;
                    if (callback) callback();
                }, 1500);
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
            document.execCommand('copy');
            var originalText = button.innerText;
            button.innerText = 'Copied!';
            setTimeout(function() {
                button.innerText = originalText;
                if (callback) callback();
            }, 1500);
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
        `<button class="btn-secondary" onclick="closeModal()">Cancel</button>
         <button class="btn-primary" onclick="submitBrowserAction('/regenerate-api-key')">Regenerate</button>`
    );
}

function handleFlareSolverrSubmit(form) {
    var btn = document.getElementById('fsSubmitBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Saving...'; }
    return true;
}

function verifyJDCredentials() {
    var user = document.getElementById('jd-user').value;
    var pass = document.getElementById('jd-pass').value;
    var statusDiv = document.getElementById('jd-status');

    statusDiv.textContent = 'Verifying...';
    statusDiv.style.color = 'var(--text-muted, #666)';

    quasarrApiFetch('/api/jdownloader/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user: user, pass: pass })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            var select = document.getElementById('jd-device-select');
            select.innerHTML = '';
            var currentDevice = document.getElementById('jd-current-device').value;
            data.devices.forEach(device => {
                var opt = document.createElement('option');
                opt.value = device;
                opt.textContent = device;
                if (device === currentDevice) {
                    opt.selected = true;
                }
                select.appendChild(opt);
            });

            document.getElementById('jd-device-section').style.display = 'block';
            statusDiv.textContent = '✅ Credentials verified';
            statusDiv.style.color = 'var(--status-success-color, #2e7d32)';
        } else {
            statusDiv.textContent = '❌ ' + (data.message || 'Verification failed');
            statusDiv.style.color = 'var(--status-error-color, #c62828)';
            document.getElementById('jd-device-section').style.display = 'none';
        }
    })
    .catch(error => {
        statusDiv.textContent = '❌ Error: ' + error.message;
        statusDiv.style.color = 'var(--status-error-color, #c62828)';
    });
}

function saveJDSettings() {
    var user = document.getElementById('jd-user').value;
    var pass = document.getElementById('jd-pass').value;
    var device = document.getElementById('jd-device-select').value;
    var statusDiv = document.getElementById('jd-save-status');

    statusDiv.textContent = 'Saving...';
    statusDiv.style.color = 'var(--text-muted, #666)';

    quasarrApiFetch('/api/jdownloader/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user: user, pass: pass, device: device })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            statusDiv.textContent = '✅ ' + data.message;
            statusDiv.style.color = 'var(--status-success-color, #2e7d32)';
            setTimeout(function() {
                window.location.reload();
            }, 1000);
        } else {
            statusDiv.textContent = '❌ ' + data.message;
            statusDiv.style.color = 'var(--status-error-color, #c62828)';
        }
    })
    .catch(error => {
        statusDiv.textContent = '❌ Error: ' + error.message;
        statusDiv.style.color = 'var(--status-error-color, #c62828)';
    });
}

var notificationCases = settingsConfig.notification_cases;
var timeoutSlowModeKeys = settingsConfig.timeout_slow_mode_keys;
var timeoutSlowModeDefinitions = settingsConfig.timeout_slow_mode_definitions;

function setNotificationStatus(elementId, message, isSuccess) {
    var statusElement = document.getElementById(elementId);
    if (!statusElement) {
        return;
    }

    statusElement.textContent = message || '';
    if (!message) {
        statusElement.style.color = '';
        return;
    }

    statusElement.style.color = isSuccess
        ? 'var(--status-success-color, #2e7d32)'
        : 'var(--status-error-color, #c62828)';
}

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
    setNotificationStatus('notification-save-status', 'Saving notification settings...', true);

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
            setNotificationStatus('notification-save-status', '✅ ' + data.message, true);
        } else {
            setNotificationStatus('notification-save-status', '', true);
        }

        return { success: true, data: data };
    } catch (error) {
        setNotificationStatus('notification-save-status', '❌ ' + error.message, false);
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

    setNotificationStatus(statusId, 'Saving settings before test...', true);

    var saveResult = await persistNotificationSettings(false);
    if (!saveResult.success) {
        setNotificationStatus(statusId, '❌ Save failed. Fix settings and retry.', false);
        return;
    }

    setNotificationStatus(statusId, 'Sending test message...', true);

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

        setNotificationStatus(statusId, '✅ ' + data.message, true);
    } catch (error) {
        setNotificationStatus(statusId, '❌ ' + error.message, false);
    }
}

async function saveRadarrSettings() {
    var saveButton = document.getElementById('radarrSaveBtn');
    var urlInput = document.getElementById('radarrUrl');
    var apiKeyInput = document.getElementById('radarrApiKey');
    setNotificationStatus('radarr-save-status', 'Saving Radarr settings...', true);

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
        setNotificationStatus('radarr-save-status', '✅ ' + data.message, true);
    } catch (error) {
        setNotificationStatus('radarr-save-status', '❌ ' + error.message, false);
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
        `<button class="btn-secondary" onclick="closeModal()">Cancel</button>
         <button class="btn-primary" onclick="closeModal(); clearRadarrSettings();">Clear</button>`
    );
}

async function clearRadarrSettings() {
    var clearButton = document.getElementById('radarrClearBtn');
    var saveButton = document.getElementById('radarrSaveBtn');
    var urlInput = document.getElementById('radarrUrl');
    var apiKeyInput = document.getElementById('radarrApiKey');
    setNotificationStatus('radarr-save-status', 'Clearing Radarr settings...', true);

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
        setNotificationStatus('radarr-save-status', '✅ Radarr settings cleared', true);
    } catch (error) {
        setNotificationStatus('radarr-save-status', '❌ ' + error.message, false);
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
    setNotificationStatus('sonarr-save-status', 'Saving Sonarr settings...', true);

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
        setNotificationStatus('sonarr-save-status', '✅ ' + data.message, true);
    } catch (error) {
        setNotificationStatus('sonarr-save-status', '❌ ' + error.message, false);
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
        `<button class="btn-secondary" onclick="closeModal()">Cancel</button>
         <button class="btn-primary" onclick="closeModal(); clearSonarrSettings();">Clear</button>`
    );
}

async function clearSonarrSettings() {
    var clearButton = document.getElementById('sonarrClearBtn');
    var saveButton = document.getElementById('sonarrSaveBtn');
    var urlInput = document.getElementById('sonarrUrl');
    var apiKeyInput = document.getElementById('sonarrApiKey');
    setNotificationStatus('sonarr-save-status', 'Clearing Sonarr settings...', true);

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
        setNotificationStatus('sonarr-save-status', '✅ Sonarr settings cleared', true);
    } catch (error) {
        setNotificationStatus('sonarr-save-status', '❌ ' + error.message, false);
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
    setNotificationStatus('timeout-slow-mode-status', 'Saving timeout settings...', true);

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

        setNotificationStatus('timeout-slow-mode-status', '✅ ' + data.message, true);
    } catch (error) {
        setNotificationStatus('timeout-slow-mode-status', '❌ ' + error.message, false);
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
    setNotificationStatus('crypter-status', 'Saving...', true);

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
        setNotificationStatus('crypter-status', '✅ ' + data.message, true);
    } catch (error) {
        setNotificationStatus('crypter-status', '❌ ' + error.message, false);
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
