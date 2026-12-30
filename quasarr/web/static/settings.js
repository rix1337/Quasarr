const settingsConfig = JSON.parse(document.getElementById('settings-config').textContent);
const settingsPage = document.getElementById('settings-page');
const $ = id => document.getElementById(id);

// Every change is applied as soon as it is made. A note under the group says "Saved" for two
// seconds or why it did not work; the values stay as the user typed them.
function note(id, state, key, values) {
    Groups.note($(id), state, key, values);
}
function saved(id) {
    Groups.saved($(id));
}
async function send(path, body, options = {}) {
    const response = await quasarrApiFetch(path, {
        method: options.method || 'POST',
        headers: options.headers || {'Content-Type': 'application/json'},
        body: options.raw ? body : JSON.stringify(body)
    });
    let data = {};
    try { data = await response.json(); } catch {}
    return {ok: response.ok && data.success !== false, data, response};
}
function failure(data, fallback) {
    return (data && data.message) || fallback;
}

// The line under the title follows what was saved, without a reload. A preference has words and
// no light; the page that only shows values has no line at all.
function showPageStatus(state, key, values) {
    const target = $('page-status');
    let dot = target.querySelector('.status-light');
    if (!state) {
        if (dot) dot.remove();
    } else {
        if (!dot) {
            dot = document.createElement('span');
            dot.setAttribute('aria-hidden', 'true');
            target.prepend(dot);
        }
        dot.className = 'status-light ' + state;
    }
    let line = target.querySelector('[data-message]');
    if (!line) {
        line = document.createElement('span');
        target.append(line);
    }
    setMessage(line, key, values || {});
    target.hidden = false;
}
async function refreshPageStatus() {
    try {
        const response = await quasarrApiFetch(settingsConfig.status_url, {cache: 'no-store'});
        const data = await response.json();
        const entry = data.status && data.status[settingsPage.dataset.slug];
        const target = $('page-status');
        if (!response.ok || !data.success || !entry || target.hidden) return;
        delete target.dataset.pending;
        showPageStatus(entry.state, entry.page_key || entry.key, entry.values);
    } catch {
        // The saved value stays correct; only the summary line keeps its old text.
    }
}

// The Disconnect group is there while something is connected. While sites need the service the
// row stays, off, and the footer under it names them.
function showDisconnect(button, on) {
    button.closest('.group').hidden = !on;
}

// A secret field is a text field drawn masked, so a browser does not offer to save or generate a
// password for it. Where the browser cannot draw it masked, it is a password field instead.
const drawsMasked = window.CSS && CSS.supports('-webkit-text-security', 'disc');
function setMasked(input, masked) {
    if (drawsMasked) input.classList.toggle('masked', masked);
    else input.type = masked ? 'password' : 'text';
}
for (const input of document.querySelectorAll('input[data-secret]')) setMasked(input, true);
for (const button of document.querySelectorAll('[data-reveal]')) {
    button.addEventListener('click', () => {
        const input = $(button.dataset.reveal);
        const hidden = drawsMasked ? input.classList.contains('masked') : input.type === 'password';
        setMasked(input, !hidden);
        setMessage(button, hidden ? 'Hide' : 'Show');
    });
}

// The Connect row checks a connection that is there and has not changed; after an edit it connects.
function connectLabel(button, connected) {
    setMessage(button, connected ? 'Test connection' : 'Connect');
}

// --- the values for Radarr and Sonarr ----------------------------------------------
(function() {
    var urlInput = $('urlInput');
    var copyUrlBtn = $('copyUrl');
    var apiInput = $('apiKeyInput');
    var toggleBtn = $('toggleKey');
    var copyKeyBtn = $('copyKey');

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
                setMessage(toggleBtn, 'Show');
            });
        };
    }

    if (toggleBtn) {
        toggleBtn.onclick = function() {
            const hidden = apiInput.type === 'password';
            apiInput.type = hidden ? 'text' : 'password';
            setMessage(toggleBtn, hidden ? 'Hide' : 'Show');
        };
    }
})();

// The page that follows a new key shows it once (the server uses the flag up), with Copy ready.
if (settingsPage.dataset.fresh && $('copyKey')) {
    note('arr-connection-status', 'success', 'New API key created. Copy it into your apps.');
    $('copyKey').focus({preventScroll: true});
}

// A new key breaks every app that still uses the old one, so this one asks first.
function confirmRegenerateApiKey() {
    showModal(
        'New API key?',
        'Apps that use the current key stop working until you enter the new one.',
        [modalButton('Cancel'), modalButton('Create new key', () => submitBrowserAction('/regenerate-api-key'), 'primary')]
    );
}

// --- JDownloader ---------------------------------------------------------------------
const jdUser = $('jd-user');
const jdPass = $('jd-pass');

const selectJD = $('select-jdownloader');
// Only there while another downloader is in use.
const jdClear = $('jdClearBtn');
function resetVerification() {
    ++jdList;
    if (selectJD) selectJD.disabled = true;
    $('jd-device-section').hidden = true;
    // "Choose a device" belonged to the list that is gone
    if ($('page-status').dataset.pending) refreshPageStatus();
    connectLabel($('verifyJDCredentials'), false);
    note('jd-status', '', '');
    note('jd-save-status', '', '');
}

// Choosing a device saves it like a switch does: one save at a time, the newest choice wins and a
// failure puts the radios back on the device the server last confirmed.
// Device saves of every list, old and new, wait for each other; a list that was replaced by a
// newer one (Connect again) still saves in turn but no longer touches the screen.
let jdSaves = Promise.resolve();
let jdList = 0;
function showDevices(names, chosen) {
    const generation = ++jdList;
    const current = () => generation === jdList;
    const user = jdUser.value;
    const pass = jdPass.value;
    const list = $('jd-devices');
    const radios = () => [...list.querySelectorAll('input')];
    let run;
    list.replaceChildren(...names.map(name => {
        const row = document.createElement('label');
        row.className = 'row';
        const radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'jd-device';
        radio.value = name;
        radio.checked = name === chosen;
        radio.addEventListener('change', () => run());
        const text = document.createElement('span');
        text.className = 'row-label';
        text.translate = false;
        text.textContent = name;
        row.append(radio, text);
        return row;
    }));
    // what the server has now is what a failed choice goes back to
    run = Groups.autosave(
        () => (radios().find(radio => radio.checked) || {}).value || '',
        device => {
            if (selectJD) selectJD.disabled = true;
            const task = jdSaves.then(async () => {
                if (current()) note('jd-save-status', '', 'Saving...');
                const {ok, data} = await send('/api/jdownloader/save', {user, pass, device});
                if (ok) $('jd-current-device').value = device;
                return {ok, message: failure(data, 'Could not save')};
            });
            jdSaves = task.catch(() => {});
            return task;
        },
        (confirmed, message) => {
            if (!current()) return;
            radios().forEach(radio => { radio.checked = radio.value === confirmed; });
            note('jd-save-status', 'error', message);
        },
        () => {
            if (!current()) return;
            if (selectJD) selectJD.disabled = false;
            connectLabel($('verifyJDCredentials'), true);
            saved('jd-save-status');
            if (jdClear) showDisconnect(jdClear, true);
            refreshPageStatus();
        },
        $('jd-current-device').value
    );
    $('jd-device-section').hidden = false;
    return run;
}

// When JDownloader is connected the devices are listed at once with the current one checked;
// choosing another one saves it with the stored account, no Connect needed.
async function listJDDevices() {
    const user = jdUser.value;
    const pass = jdPass.value;
    // a list Connect showed meanwhile is newer than this one
    const generation = jdList;
    try {
        const {data} = await send('/api/jdownloader/verify', {user, pass});
        if (generation !== jdList || !data.success || jdUser.value !== user || jdPass.value !== pass) return;
        showDevices(data.devices, $('jd-current-device').value);
    } catch {
        // Without the list the account group still works.
    }
}

// Forgets the account and the device, so Quasarr stops contacting JDownloader. Undo saves them
// again without a connection, because JDownloader is often switched off by then.
async function disconnectJD(event) {
    const name = 'JDownloader';
    const keyboard = Groups.byKeyboard(event);
    jdClear.disabled = true;
    try {
        // no device save may land after this
        for (let seen; seen !== jdSaves;) { seen = jdSaves; await seen; }
        const before = {user: jdUser.value, pass: jdPass.value, device: $('jd-current-device').value};
        const {ok, data} = await send('/api/jdownloader/disconnect', {});
        if (!ok) {
            note('jd-status', 'error', failure(data, 'Could not disconnect {name}'), {name});
            return;
        }
        const show = values => {
            jdUser.value = values.user;
            jdPass.value = values.pass;
            $('jd-current-device').value = values.device;
            resetVerification();
            showDisconnect(jdClear, Boolean(values.device));
            refreshPageStatus();
        };
        show({user: '', pass: '', device: ''});
        Groups.toast('{name} disconnected', {name}, async () => {
            const back = await send('/api/jdownloader/save', {...before, restore: true});
            if (!back.ok) {
                note('jd-status', 'error', failure(back.data, 'Could not connect to {name}'), {name});
                return {error: failure(back.data, uiText('Could not connect to {name}', {name}))};
            }
            show(before);
            if (selectJD) selectJD.disabled = false;
            listJDDevices();
        }, {focus: keyboard, returnFocus: jdUser});
    } catch (error) {
        note('jd-status', 'error', error.message);
    } finally {
        jdClear.disabled = false;
    }
}

async function verifyJDCredentials() {
    const user = jdUser.value;
    const pass = jdPass.value;
    const button = $('verifyJDCredentials');
    button.disabled = true;
    resetVerification();
    note('jd-status', '', 'Verifying...');
    try {
        const {data} = await send('/api/jdownloader/verify', {user, pass});
        if (jdUser.value !== user || jdPass.value !== pass) return;
        if (!data.success) {
            note('jd-status', 'error', data.message || 'Verification failed');
            return;
        }
        // the device saves still on their way, and any queued meanwhile, decide what the server has now
        for (let seen; seen !== jdSaves;) { seen = jdSaves; await seen; }
        if (jdUser.value !== user || jdPass.value !== pass) return;
        const current = $('jd-current-device').value;
        const chosen = data.devices.includes(current) ? current : data.devices.length === 1 ? data.devices[0] : '';
        const save = showDevices(data.devices, chosen);
        note('jd-status', 'success', 'Credentials verified');
        // The credentials are good: keep them, and the device when there is no choice to make.
        if (chosen) await save();
        else {
            // Put the next step alongside the device list while another downloader stays active.
            if (settingsConfig.selected_downloader !== 'jdownloader') {
                note('jd-status', '', 'Choose a device');
            } else {
                $('page-status').dataset.pending = 'device';
                showPageStatus('warn', 'Choose a device');
            }
            const first = $('jd-devices').querySelector('input');
            if (first) first.focus();
        }
    } catch (error) {
        if (jdUser.value === user && jdPass.value === pass) note('jd-status', 'error', error.message);
    } finally {
        button.disabled = false;
    }
}

// --- Radarr and Sonarr -----------------------------------------------------------------
// Connect checks the connection and saves it; Disconnect clears it and can be undone.
function setupArr(name) {
    const lower = name.toLowerCase();
    const url = $(lower + 'Url');
    const key = $(lower + 'ApiKey');
    const status = lower + '-save-status';
    const connect = $(lower + 'SaveBtn');
    const clear = $(lower + 'ClearBtn');
    let kept = {url: url.value, api_key: key.value};
    const sync = () => connectLabel(connect, Boolean(kept.url) && url.value === kept.url && key.value === kept.api_key);
    url.addEventListener('input', sync);
    key.addEventListener('input', sync);

    async function apply(values) {
        const {ok, data} = await send('/api/' + lower + '/settings', values);
        return {ok, data};
    }
    connect.addEventListener('click', async () => {
        if (!url.value.trim() && !key.value.trim()) {
            note(status, 'error', 'Enter the URL and API key');
            return;
        }
        connect.disabled = true;
        note(status, '', 'Connecting...');
        try {
            const {ok, data} = await apply({url: url.value, api_key: key.value});
            if (!ok) {
                note(status, 'error', failure(data, 'Could not connect to {name}'), {name});
                return;
            }
            kept = {url: url.value, api_key: key.value};
            sync();
            showDisconnect(clear, Boolean(kept.url));
            saved(status);
            refreshSiteIssues();
            refreshPageStatus();
        } catch (error) {
            note(status, 'error', error.message);
        } finally {
            connect.disabled = false;
        }
    });
    clear.addEventListener('click', async event => {
        const before = kept;
        const keyboard = Groups.byKeyboard(event);
        const {ok, data} = await apply({url: '', api_key: ''});
        if (!ok) {
            note(status, 'error', failure(data, 'Could not disconnect {name}'), {name});
            return;
        }
        url.value = key.value = '';
        kept = {url: '', api_key: ''};
        sync();
        showDisconnect(clear, false);
        note(status, '', '');
        refreshSiteIssues();
        refreshPageStatus();
        Groups.toast('{name} disconnected', {name}, async () => {
            const back = await apply(before);
            if (!back.ok) {
                note(status, 'error', failure(back.data, 'Could not connect to {name}'), {name});
                return {error: failure(back.data, uiText('Could not connect to {name}', {name}))};
            }
            url.value = before.url;
            key.value = before.api_key;
            kept = before;
            sync();
            showDisconnect(clear, Boolean(before.url));
            refreshSiteIssues();
            refreshPageStatus();
        }, {focus: keyboard, returnFocus: url});
    });
}

function setupCrypters() {
    const keys = settingsConfig.link_protection_keys;
    const boxes = keys.map(key => $('crypter-enabled-' + key));
    const run = Groups.autosave(
        () => Object.fromEntries(keys.map((key, index) => [key, boxes[index].checked])),
        async enabled => {
            const {ok, data} = await send('/api/crypters/settings', {enabled});
            return {ok, message: failure(data, 'Could not save')};
        },
        (confirmed, message) => {
            keys.forEach((key, index) => Groups.setSwitch(boxes[index], confirmed[key]));
            note('crypter-status', 'error', message);
        },
        () => {
            saved('crypter-status');
            refreshPageStatus();
        }
    );
    for (const box of boxes) box.addEventListener('change', run);
}

// --- slow sites --------------------------------------------------------------------------
function setupTimeouts() {
    const keys = settingsConfig.timeout_slow_mode_keys;
    const boxes = keys.map(key => $('timeout-slow-' + key));
    const run = Groups.autosave(
        () => Object.fromEntries(keys.map((key, index) => [key, boxes[index].checked])),
        async settings => {
            const {ok, data} = await send('/api/timeouts/settings', {settings});
            return {ok, message: failure(data, 'Could not save')};
        },
        (confirmed, message) => {
            keys.forEach((key, index) => Groups.setSwitch(boxes[index], confirmed[key]));
            note('timeout-slow-mode-status', 'error', message);
        },
        () => {
            saved('timeout-slow-mode-status');
            refreshPageStatus();
        }
    );
    for (const box of boxes) box.addEventListener('change', run);
}

// --- notifications -----------------------------------------------------------------------
function setupNotifications() {
    const fields = {
        discord: {discord_webhook: 'notification-discord-webhook'},
        telegram: {telegram_bot_token: 'notification-telegram-token', telegram_chat_id: 'notification-telegram-chat-id'},
        slack: {slack_bot_token: 'notification-slack-token', slack_channel_id: 'notification-slack-channel-id'},
        pushover: {pushover_api_token: 'notification-pushover-token', pushover_user_key: 'notification-pushover-user-key'}
    };
    const names = {discord: 'Discord', telegram: 'Telegram', pushover: 'Pushover', slack: 'Slack'};
    const cases = settingsConfig.notification_cases;
    const providers = settingsConfig.notification_providers;
    // What the server holds. Typing changes a field; only Test and Remove change this.
    let stored = {};
    for (const provider of providers) {
        for (const [name, id] of Object.entries(fields[provider])) stored[name] = $(id).value.trim();
    }
    const typed = provider => Object.fromEntries(Object.entries(fields[provider]).map(([name, id]) => [name, $(id).value.trim()]));
    const complete = (provider, values) => Object.keys(fields[provider]).every(name => values[name]);
    const unsaved = provider => Object.entries(typed(provider)).some(([name, value]) => value !== (stored[name] || ''));

    // Every save of notifications goes through this line, one after the other. Each one reads the
    // stored channels and the switches when its turn comes, so none can undo what another did.
    let line = Promise.resolve();
    const exclusive = task => {
        const run = line.then(task);
        line = run.catch(() => {});
        return run;
    };

    function payload(values) {
        const body = {...values, toggles: {}, silent: {}};
        for (const provider of providers) {
            body.toggles[provider] = {};
            body.silent[provider] = {};
            for (const kind of cases) {
                body.toggles[provider][kind] = $('notif-' + provider + '-' + kind).checked;
                body.silent[provider][kind] = $('notif-' + provider + '-' + kind + '-silent').checked;
            }
        }
        return body;
    }
    const post = values => send('/api/notifications/settings', payload(values));

    function show(provider) {
        const on = complete(provider, stored);
        const row = $('channel-' + provider);
        setMessage(row.querySelector('.channel-state'), on ? 'On' : 'Off');
        row.querySelector('.status-light').className = 'status-light ' + (on ? 'ok' : 'none');
        $('events-' + provider).hidden = !on;
        $('silent-' + provider).hidden = provider === 'slack' || !on || !cases.some(kind => $('notif-' + provider + '-' + kind).checked);
        $('clear-' + provider).hidden = !on;
        setMessage($('test-' + provider), on ? 'Test and save' : 'Test and turn on');
    }
    function fill(provider, values) {
        for (const [name, id] of Object.entries(fields[provider])) $(id).value = values[name] || '';
    }
    // A channel's fields that were typed and not saved say so.
    function mark(provider) {
        const status = 'notification-' + provider + '-status';
        if (unsaved(provider)) note(status, '', 'Not saved. Press Test to save it.');
        else note(status, '', '');
    }

    for (const button of document.querySelectorAll('[data-provider]')) {
        button.addEventListener('click', () => {
            const panel = $(button.getAttribute('aria-controls'));
            const open = button.getAttribute('aria-expanded') !== 'true';
            button.setAttribute('aria-expanded', String(open));
            panel.hidden = !open;
        });
    }
    for (const provider of providers) {
        for (const id of Object.values(fields[provider])) $(id).addEventListener('input', () => mark(provider));
    }

    // The event switches save with the channels as they are stored, not as they are being typed.
    const switches = providers.flatMap(provider => cases.flatMap(kind => {
        const base = 'notif-' + provider + '-' + kind;
        return [$(base), $(base + '-silent')];
    }));
    // Silent delivery lists the events that are on; with none on the list has nothing to show.
    const showSilent = box => {
        if (box.id.endsWith('-silent')) return;
        const [, provider, kind] = box.id.match(/^notif-(\w+?)-(.+)$/);
        $('silent-row-' + provider + '-' + kind).hidden = !box.checked;
        $('silent-' + provider).hidden = provider === 'slack' || !complete(provider, stored) || !cases.some(other => $('notif-' + provider + '-' + other).checked);
    };
    const run = Groups.autosave(
        () => Object.fromEntries(switches.map(box => [box.id, box.checked])),
        () => exclusive(async () => {
            const {ok, data} = await post(stored);
            return {ok, message: failure(data, 'Failed to save notification settings')};
        }),
        (confirmed, message) => {
            for (const box of switches) {
                Groups.setSwitch(box, confirmed[box.id]);
                showSilent(box);
            }
            note('notification-save-status', 'error', message);
        },
        () => {
            // A saved switch is not a saved channel: while a channel has changes that are not saved, say so
            if (providers.some(unsaved)) note('notification-save-status', '', 'Saved. Changes to a channel are not saved yet.');
            else saved('notification-save-status');
            refreshPageStatus();
        }
    );
    for (const box of switches) {
        box.addEventListener('change', () => {
            showSilent(box);
            run();
        });
    }
    const lockSwitches = on => switches.forEach(box => { box.disabled = on; });

    // Test sends a message with the values as typed and keeps them only when it arrives.
    for (const button of document.querySelectorAll('[data-test-provider]')) {
        const provider = button.dataset.testProvider;
        const status = 'notification-' + provider + '-status';
        button.addEventListener('click', async () => {
            const values = typed(provider);
            if (provider === 'pushover' && Object.values(values).some(value => value && value.length !== 30)) {
                note(status, 'error', 'A Pushover token or key has 30 characters');
                return;
            }
            button.disabled = true;
            lockSwitches(true);
            note(status, '', 'Saving settings before test...');
            try {
                await exclusive(async () => {
                    const before = stored;
                    const trial = {...stored, ...values};
                    const result = await post(trial);
                    if (!result.ok) {
                        note(status, 'error', failure(result.data, 'Save failed. Fix settings and retry.'));
                        return;
                    }
                    note(status, '', 'Sending test message...');
                    const test = await send('/api/notifications/test', {provider});
                    if (!test.ok) {
                        await post(before);
                        note(status, 'error', failure(test.data, 'Failed to send test message'), test.data.values);
                        return;
                    }
                    stored = trial;
                    show(provider);
                    note(status, 'success', test.data.message);
                    refreshPageStatus();
                });
            } catch (error) {
                note(status, 'error', error.message);
            } finally {
                button.disabled = false;
                lockSwitches(false);
            }
        });
        $('clear-' + provider).addEventListener('click', async event => {
            const keyboard = Groups.byKeyboard(event);
            // only this channel's fields: channels set up since must survive the undo
            const mine = Object.keys(fields[provider]);
            const removed = await exclusive(async () => {
                const gone = Object.fromEntries(mine.map(name => [name, stored[name] || '']));
                const cleared = {...stored, ...Object.fromEntries(mine.map(name => [name, '']))};
                const {ok, data} = await post(cleared);
                if (!ok) {
                    note(status, 'error', failure(data, 'Failed to save notification settings'));
                    return null;
                }
                stored = cleared;
                return gone;
            });
            if (!removed) return;
            fill(provider, stored);
            show(provider);
            note(status, '', '');
            refreshPageStatus();
            Groups.toast('{name} removed', {name: names[provider]}, () => exclusive(async () => {
                const restored = {...stored, ...removed};
                const back = await post(restored);
                if (!back.ok) {
                    note(status, 'error', failure(back.data, 'Failed to save notification settings'));
                    return {error: failure(back.data, uiText('Failed to save notification settings'))};
                }
                stored = restored;
                fill(provider, removed);
                show(provider);
                refreshPageStatus();
            }), {focus: keyboard, returnFocus: $('channel-' + provider)});
        });
    }
}

async function saveDownloader(button, payload, status) {
    const done = busyButton(button, 'Saving...');
    try {
        const {ok, data} = await send('/api/downloader/settings', payload);
        if (!ok) {
            note(status, 'error', failure(data, 'Could not save'));
            return;
        }
        location.reload();
    } catch {
        note(status, 'error', 'Quasarr did not answer');
    } finally {
        done();
    }
}

// --- start ----------------------------------------------------------------------------------
function onClick(id, handler) {
    const element = $(id);
    if (element) element.addEventListener('click', handler);
}
onClick('select-jdownloader', () =>
    saveDownloader($('select-jdownloader'), {backend: 'jdownloader'}, 'jd-status'));
for (const backend of ['haul', 'pyload']) {
    const form = $(`${backend}-form`);
    form?.addEventListener('submit', event => {
        event.preventDefault();
        const button = event.submitter || $(`save-${backend}`) || $(`select-${backend}`);
        if (form.querySelector('button:disabled')) return;
        saveDownloader(button, {
            backend,
            activate: button.dataset.activate === 'true',
            url: $(`${backend}-url`).value,
            token: $(`${backend}-token`).value,
        }, `${backend}-status`);
    });
}
onClick('confirmRegenerateApiKey', () => confirmRegenerateApiKey());
onClick('verifyJDCredentials', () => verifyJDCredentials());
onClick('jdClearBtn', disconnectJD);
if (jdUser) {
    jdUser.addEventListener('input', resetVerification);
    jdPass.addEventListener('input', resetVerification);
    if (settingsConfig.jd_connected && jdUser.value) listJDDevices();
}
// Enter in a field of a credential group does what its Connect or Test row does.
for (const form of document.querySelectorAll('form')) form.addEventListener('submit', event => event.preventDefault());
switch (settingsPage.dataset.slug) {
    case 'radarr': setupArr('Radarr'); break;
    case 'sonarr': setupArr('Sonarr'); break;
    case 'crypters': setupCrypters(); break;
    case 'timeouts': setupTimeouts(); break;
    case 'notifications': setupNotifications(); break;
}

// A link to one field (a missing service, an old bookmark) lands on that field.
function revealSetting() {
    const target = $(decodeURIComponent(location.hash.slice(1)));
    if (!target) return;
    target.scrollIntoView({block: 'center'});
    if (target.matches('input, select, button')) target.focus({preventScroll: true});
}
window.addEventListener('hashchange', revealSetting);
revealSetting();
