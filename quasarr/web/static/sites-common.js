// Shared by the Sites overview and the site page: DOM helpers, the three parts of a
// site (Address, Login, Reader), their forms and the site detail view.
window.SitesUI = (function() {
  'use strict';
  const windows = /Windows/.test(navigator.userAgent);

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.keys(props || {}).forEach(function(key) {
      const value = props[key];
      if (value === false || value === null || value === undefined) return;
      if (key === 'text') node.textContent = value;
      else if (key === 'className') node.className = value;
      else if (key.slice(0, 2) === 'on') node.addEventListener(key.slice(2), value);
      else if (typeof value === 'object') {
        // a {key, values} message: translated now and again on each language change
        node.setAttribute('data-tr-' + key, JSON.stringify(value));
        node.setAttribute(key, uiText(value.key, value.values));
      }
      else node.setAttribute(key, value === true ? '' : value);
    });
    (children || []).forEach(function(child) {
      if (child) node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
    });
    return node;
  }
  function t(key, values) { return uiMessage(key, values); }
  // a form note stays bound to its message, so it follows a language change
  function showNote(node, note) { setMessage(node, note ? note.key || '' : '', note ? note.values : undefined); }
  // one count noun: a separate singular catalog entry keeps every language right
  function plural(count, one, many) { return count === 1 ? one : many; }
  function api(path, body, method) {
    return quasarrApiFetch(path, {
      method: method || (body === undefined ? 'GET' : 'POST'),
      headers: {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function(response) {
      return response.json().catch(function() { return {success: false, error: uiText('Quasarr answered with HTTP {status}', {status: response.status})}; });
    }).catch(function() { return {success: false, error: 'Quasarr did not answer'}; });
  }
  function keyUrl(site) { return '/sites/' + encodeURIComponent(site.key.toLowerCase()); }
  function apiKey(site) { return encodeURIComponent(site.key.toLowerCase()); }

  // Long addresses lose their middle so that the end stays readable.
  function middle(text, max) {
    if (text.length <= max) return text;
    const tail = Math.ceil((max - 1) / 2.4);
    return text.slice(0, max - 1 - tail) + '…' + text.slice(text.length - tail);
  }
  function addressNode(host, max) {
    const short = middle(String(host || ''), max || 30);
    return el('span', {className: 'addr', translate: 'no', title: short === host ? false : host, text: short});
  }
  // A custom site has no two-letter key. Its badge is the initials of its words (never a space),
  // and never a built-in key: when it would be one, a dot follows the first letter instead.
  let builtinKeys = new Set();
  function setBuiltinKeys(keys) { builtinKeys = new Set(keys.map(function(key) { return String(key).toUpperCase(); })); }
  function shortName(site) {
    const words = String(site.name || site.key).split(/\s+/).filter(Boolean).map(function(word) { return Array.from(word); });
    const letters = words.length > 1 ? [words[0][0], words[1][0]] : (words[0] || []).slice(0, 2);
    const short = letters.join('').toUpperCase() || '•';
    return builtinKeys.has(short) ? letters[0].toUpperCase() + '•' : short;
  }
  function keyBadge(site) {
    return el('span', {className: 'key' + (site.kind === 'custom' ? ' custom' : ''), translate: 'no',
      title: site.kind === 'custom' ? site.name : false, text: site.kind === 'custom' ? shortName(site) : site.key});
  }
  function light(state, label) {
    return el('span', {className: 'status-light ' + state, 'aria-hidden': 'true', title: label ? {key: label} : false});
  }

  // --- the three parts of a site ------------------------------------------------
  function assess(site, verify) {
    const off = site.kind === 'custom' && site.enabled === false;
    const reasons = [];
    if (!off) {
      if ((site.missing || []).includes('Login')) reasons.push('login');
      if ((site.missing || []).some(function(name) { return name !== 'Login'; })) reasons.push('service');
      // a reader that just found releases settles an old recorded failure
      if (site.state === 'error' && !(verify && verify.state === 'ok')) reasons.push('error');
      if (verify && verify.state === 'failed') reasons.push('verify');
    }
    return {off: off, reasons: reasons, needs: reasons.length > 0};
  }
  // Defaults stay silent: a login that is not needed and a shipped reader print nothing.
  function partsOf(site, verify) {
    const builtin = site.kind === 'builtin';
    const address = {state: site.state === 'error' ? 'error' : 'ok', text: site.hostname, label: 'Address'};
    let login = {state: 'none', text: '', label: 'Account login'};
    if (builtin && site.needs_login) {
      login = (site.missing || []).includes('Login')
        ? {state: 'warn', text: 'login missing', label: 'Account login'}
        : {state: 'ok', text: site.login_user || 'signed in', label: 'Account login', literal: !!site.login_user};
    }
    let reader = {state: 'quiet', text: 'built-in', label: 'Reader'};
    if (!builtin) reader = {state: 'ok', text: 'yours', label: 'Reader'};
    else if (site.modified) reader = {state: 'warn', text: 'changed by you', label: 'Reader'};
    if (verify && verify.state === 'running') reader = {state: 'busy', text: 'verifying…', label: 'Reader'};
    else if (verify && verify.state === 'failed') reader = {state: 'error', text: 'found nothing', label: 'Reader'};
    else if (verify && verify.state === 'ok' && verify.rows) {
      reader = {state: 'ok', text: plural(verify.rows, '{count} release', '{count} releases'), values: {count: verify.rows}, label: 'Reader'};
    }
    return {address: address, login: login, reader: reader};
  }
  function partText(part) {
    if (!part.text) return document.createTextNode('');
    if (part.literal) return el('span', {translate: 'no', text: part.text});
    return t(part.text, part.values);
  }
  function countDays(days) {
    const counts = {fine: 0, slow: 0, failed: 0};
    (days || []).forEach(function(day) {
      if (day.state === 'ok') counts.fine++;
      else if (day.state === 'timeout') counts.slow++;
      else if (day.state === 'error') counts.failed++;
    });
    return counts;
  }
  function chips(about, extra, configured) {
    const list = el('div', {className: 'chips'});
    if (about.language) {
      const language = el('span', {className: 'chip'});
      // Windows draws no flag emoji; the SVGs are Quasarr's own constants
      let flag = windows && document.getElementById('flag-' + about.lang);
      if (flag) flag = flag.content.firstElementChild.cloneNode(true);
      language.appendChild(flag || document.createTextNode(about.flag ? about.flag + ' ' : ''));
      if (flag) language.appendChild(document.createTextNode(' '));
      language.appendChild(t(about.language));
      list.appendChild(language);
    }
    (about.kinds || []).forEach(function(kind) { list.appendChild(el('span', {className: 'chip', text: kind})); });
    if (!configured && about.invite_only) list.appendChild(el('span', {className: 'chip warn', text: 'Invite only'}));
    if (!configured && about.needs_login) list.appendChild(el('span', {className: 'chip warn', text: 'Needs your login'}));
    else if (!configured && about.needs_account) list.appendChild(el('span', {className: 'chip warn', text: 'Needs an account'}));
    if (!configured && about.needs_flaresolverr) list.appendChild(el('span', {className: 'chip warn', text: 'Needs the embedded browser'}));
    (extra || []).forEach(function(text) { list.appendChild(el('span', {className: 'chip', text: text})); });
    return list;
  }
  function offers(site) {
    const box = el('span', {className: 'offers'});
    const flag = windows && document.getElementById('flag-' + site.lang);
    if (flag) box.appendChild(flag.content.firstElementChild.cloneNode(true));
    else if (site.flag) box.appendChild(document.createTextNode(site.flag + ' '));
    (site.kinds || []).forEach(function(kind, index) {
      if (index) box.appendChild(document.createTextNode(' · '));
      box.appendChild(t(kind));
    });
    return box;
  }

  // --- forms ----------------------------------------------------------------
  // options.ui outlives the form: a board refresh rebuilds the form from it, so a pending
  // check keeps its busy button and its answer lands on the form that is on screen now.
  function loginForm(site, options) {
    const ui = options.ui || {};
    const user = el('input', {type: 'text', autocomplete: 'off', 'data-al': '{name} username', 'data-name': site.name,
      'aria-label': {key: '{name} username', values: {name: site.name}}, 'data-keep': (options.scope || 'page') + ':' + site.key + ':user'});
    user.value = user.defaultValue = site.login_user || '';
    const password = el('input', {type: 'password', autocomplete: 'new-password', 'data-al': '{name} password', 'data-name': site.name,
      'aria-label': {key: '{name} password', values: {name: site.name}}, 'data-keep': (options.scope || 'page') + ':' + site.key + ':password'});
    const save = el('button', {type: 'submit', className: (options.quiet ? 'btn-secondary' : 'btn-primary') + ' submit', text: options.label || 'Sign in',
      'data-focus-id': (options.scope || 'page') + ':login:' + site.key});
    const message = el('div', {className: 'form-note', 'aria-live': 'polite'});
    const field = (label, input) => el('label', {className: 'field'}, [el('span', {className: 'field-label'}, [t(label)]), input]);
    const form = el('form', {className: 'inline-form login-form', autocomplete: 'off', id: options.id || false}, [field('Username', user), field('Password', password), save, message]);
    ui.live = {message: message};
    showNote(message, ui.note);
    if (ui.busy) ui.stop = busyButton(save, 'Checking…');
    form.onsubmit = function(event) {
      event.preventDefault();
      if (ui.busy) return;
      ui.busy = true;
      ui.note = '';
      showNote(message, '');
      ui.stop = busyButton(save, 'Checking…');
      api('/api/hostnames/check-credentials/' + apiKey(site), {user: user.value.trim(), password: password.value}).then(function(data) {
        ui.busy = false;
        if (ui.stop) ui.stop();
        if (data.success) { ui.note = ''; form.reset(); options.onDone(); return; }
        ui.note = {key: data.message || data.error || 'The login did not work.', values: data.error_args};
        if (ui.live) showNote(ui.live.message, ui.note);
      });
    };
    return form;
  }
  // The input appears only when a user chooses to change the address.
  function addressForm(site, options) {
    const ui = options.ui || {};
    const input = el('input', {type: 'text', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false',
      'aria-label': {key: '{name} address', values: {name: site.name}}, 'data-keep': (options.scope || 'page') + ':' + site.key + ':address'});
    input.value = input.defaultValue = site.hostname;
    const save = el('button', {type: 'submit', className: 'btn-primary submit', text: options.label || 'Save'});
    const message = el('div', {className: 'form-note', 'aria-live': 'polite'});
    const buttons = [input, save];
    if (options.onCancel) buttons.push(el('button', {type: 'button', className: 'link-button', text: 'Cancel', onclick: options.onCancel}));
    buttons.push(message);
    const form = el('form', {className: 'inline-form address-form', id: options.id || false}, buttons);
    ui.live = {message: message};
    showNote(message, ui.note);
    if (ui.busy) ui.stop = busyButton(save, 'Saving…');
    form.onsubmit = function(event) {
      event.preventDefault();
      if (ui.busy) return;
      ui.busy = true;
      ui.note = '';
      ui.stop = busyButton(save, 'Saving…');
      api('/api/sites/' + apiKey(site), {hostname: input.value}, 'PUT').then(function(data) {
        ui.busy = false;
        if (ui.stop) ui.stop();
        if (data.success) { ui.note = ''; const saved = input.value; form.reset(); options.onDone(saved); return; }
        ui.note = {key: data.error, values: data.error_args};
        if (ui.live) showNote(ui.live.message, ui.note);
      });
    };
    // Enter commits; so does leaving the field with a changed value. An address that does not fit
    // stays in the field with its error, and the row stays open.
    // A redraw of the page removes the field and gives a new one the focus: that is no leaving.
    // Safari does not focus a button that is pressed, so relatedTarget is empty then: a press on
    // any button of the form (Cancel, Save) is a control, not a way out, and the button decides.
    let pressing = false;
    const release = function() { setTimeout(function() { pressing = false; }, 300); };
    form.addEventListener('pointerdown', function(event) { pressing = Boolean(event.target.closest('button')); if (pressing) setTimeout(release, 1500); });
    ['pointerup', 'pointercancel', 'click'].forEach(function(name) { form.addEventListener(name, release); });
    input.addEventListener('blur', function(event) {
      if (pressing || (event.relatedTarget && form.contains(event.relatedTarget))) return;
      setTimeout(function() {
        if (pressing || ui.busy || !input.isConnected || document.activeElement === input) return;
        if (input.value.trim() === input.defaultValue || !input.value.trim()) return;
        form.requestSubmit();
      });
    });
    form.focusField = function() { input.focus(); input.select(); };
    form.discard = function() { input.value = input.defaultValue; ui.note = ''; showNote(message, ''); };
    return form;
  }
  // placeholders and labels of built fields follow a language change
  new MutationObserver(function() {
    document.querySelectorAll('[data-ph]').forEach(function(node) { node.placeholder = uiText(node.getAttribute('data-ph')); });
    document.querySelectorAll('[data-al]').forEach(function(node) {
      node.setAttribute('aria-label', uiText(node.getAttribute('data-al'), {name: node.getAttribute('data-name')}));
    });
    ['title', 'aria-label'].forEach(function(attr) {
      document.querySelectorAll('[data-tr-' + attr + ']').forEach(function(node) {
        const message = JSON.parse(node.getAttribute('data-tr-' + attr));
        node.setAttribute(attr, uiText(message.key, message.values));
      });
    });
  }).observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
  // Keep the focused control across a rebuild of its region, found again by data-focus-id.
  function keepFocus(render) {
    const active = document.activeElement;
    const id = active && active.getAttribute && active.getAttribute('data-focus-id');
    render();
    if (!id) return;
    // a region that did not touch the focused control leaves focus alone
    if (active.isConnected) return;
    const next = document.querySelector('[data-focus-id="' + id.replace(/["\\]/g, '\\$&') + '"]');
    if (next && next !== document.activeElement) next.focus({preventScroll: true});
  }
  // Keep what a user typed while a board refresh rebuilds the forms.
  function keepInputs(render) {
    const kept = {};
    // only what was typed: an untouched field takes the new value of its site
    document.querySelectorAll('[data-keep]').forEach(function(input) {
      if (input.value !== input.defaultValue) kept[input.getAttribute('data-keep')] = input.value;
    });
    const focused = document.activeElement;
    const active = focused && focused.getAttribute && focused.getAttribute('data-keep');
    const caret = active && typeof focused.selectionStart === 'number' ? [focused.selectionStart, focused.selectionEnd, focused.selectionDirection] : null;
    render();
    document.querySelectorAll('[data-keep]').forEach(function(input) {
      const name = input.getAttribute('data-keep');
      if (Object.hasOwn(kept, name)) input.value = kept[name];
      if (name === active) {
        input.focus({preventScroll: true});
        if (caret) { try { input.setSelectionRange(caret[0], caret[1], caret[2]); } catch {} }
      }
    });
  }

  // --- reader actions -------------------------------------------------------
  function shareReader(site, button) {
    const done = busyButton(button, 'Checking…');
    api('/api/custom-sources/' + apiKey(site) + '/export').then(function(data) {
      done();
      showModal('Share as a reader', '').classList.add('share-modal');
      const content = document.getElementById('global-modal-content');
      content.textContent = '';
      if (data.success) {
        content.append(uiMessage('This reader leaves out your site address. To use it elsewhere, open the editor, choose “Import a reader someone shared” and paste the text below.'));
        const source = el('pre', {text: data.module, tabIndex: 0});
        const feedback = el('p', {role: 'status'});
        content.append(source, feedback);
        const copy = el('button', {type: 'button', className: 'btn-primary', text: navigator.clipboard ? 'Copy' : 'Select reader'});
        copy.onclick = async function() {
          if (!navigator.clipboard) {
            source.focus();
            window.getSelection().selectAllChildren(source);
            setMessage(feedback, 'Reader selected. Use your browser’s Copy command.');
            return;
          }
          try {
            await navigator.clipboard.writeText(data.module);
            setMessage(feedback, 'Copied');
          } catch {
            setMessage(feedback, 'Copy failed. Please copy manually.');
          }
        };
        const buttons = document.getElementById('global-modal-buttons');
        buttons.insertBefore(copy, buttons.firstChild);
      } else {
        content.appendChild(el('p', {text: 'Sharing needs a working feed and search. Quasarr found:'}));
        content.appendChild(el('ul', {}, (data.problems || [data.error || 'The check failed.']).map(function(problem) {
          return el('li', {}, [uiMessage(problem)]);
        })));
      }
    });
  }
  // asks in an app dialog, not the browser's confirm()
  function resetReader(site, button, onDone) {
    const dialog = showModal('Use the built-in reader?', uiText('Reset {name} to the shipped version? Your changes to its reader are deleted.', {name: site.name}), [
      modalButton('Cancel'),
      modalButton('Use built-in reader', function() {
        closeModal();
        const done = busyButton(button, 'Resetting…');
        api('/api/sites/' + apiKey(site) + '/template', undefined, 'DELETE').then(function(data) {
          done();
          if (data.success) onDone(); else showModal('Error', uiText(data.error, data.error_args));
        });
      }, 'primary')]);
    return dialog;
  }
  // Remove acts at once. The site page then goes to the overview, where the toast offers Undo
  // (a built-in site loses its address, login and reader changes stay; a custom site is saved
  // first so that Undo can bring it back). Undo returns to the site page.
  const REMOVED = 'sites-removed', REFOCUS = 'sites-refocus-remove';
  async function removeSite(site, hooks, event) {
    const custom = site.kind === 'custom';
    let saved = null;
    if (custom) {
      const all = await api('/api/custom-sources');
      saved = ((all && all.sources) || []).find(function(entry) { return String(entry.key).toLowerCase() === site.key.toLowerCase(); });
    }
    const data = await api('/api/sites/' + apiKey(site), undefined, 'DELETE');
    if (!data.success) { showModal('Error', uiText(data.error, data.error_args)); return; }
    const pending = {key: site.key, kind: site.kind, name: custom ? site.name : site.key, hostname: site.hostname, saved: saved, keyboard: window.Groups.byKeyboard(event)};
    try { sessionStorage.setItem(REMOVED, JSON.stringify(pending)); } catch {}
    location.assign(hooks.home || '/sites');
  }
  // The overview shows the toast of a removal that the site page just made.
  function resumeRemoval() {
    let pending = null;
    try { pending = JSON.parse(sessionStorage.getItem(REMOVED) || 'null'); sessionStorage.removeItem(REMOVED); } catch {}
    if (!pending) return;
    const custom = pending.kind === 'custom';
    window.Groups.toast(custom ? 'Removed {name}' : 'Removed {name} · login and reader kept', {name: pending.name}, async function() {
      // the exact address goes back as it was; the recorded problem was kept by the removal
      const back = custom
        ? await api('/api/custom-sources', Object.assign({}, pending.saved, {restore: true}))
        : await api('/api/sites/apply', {sites: [{key: pending.key, hostname: pending.hostname, restore: true}]});
      const failure = custom ? (back.success ? null : back) : (back.success ? null : (back.failed || [])[0] || back);
      if (failure) return {error: uiText(failure.error || 'unknown error', failure.error_args)};
      try { if (pending.keyboard) sessionStorage.setItem(REFOCUS, '1'); } catch {}
      location.assign(keyUrl(pending));
    }, {focus: pending.keyboard});
  }
  // The site page puts the focus back on its Remove row after an Undo made by keyboard.
  function takeRefocus() {
    try { const value = sessionStorage.getItem(REFOCUS); sessionStorage.removeItem(REFOCUS); return Boolean(value); } catch { return false; }
  }
  // Switch a custom site off or back on; switching off is undone from the toast.
  function switchSite(site, enabled, onDone) {
    return setEnabled(site, enabled).then(function(failure) {
      if (!failure) onDone(); else showModal('Error', failure.error);
    });
  }
  // resolves null, or {error} in words, so that a toast can report a failed Undo itself
  function setEnabled(site, enabled) {
    return api('/api/sites/' + apiKey(site) + '/enabled', {enabled: enabled}).then(function(data) {
      return data.success ? null : {error: uiText(data.error || 'unknown error', data.error_args)};
    });
  }
  // one polite region outside every redrawn container. Cleared first, so an answer that
  // repeats is read out again; plain text, so a language switch does not read it anew.
  let announceTimer = 0;
  function announce(key, values) {
    let live = document.getElementById('sites-live');
    if (!live) {
      live = el('div', {id: 'sites-live', className: 'sr-only', role: 'status', 'aria-live': 'polite'});
      document.body.appendChild(live);
    }
    clearTimeout(announceTimer);
    live.textContent = '';
    announceTimer = setTimeout(function() { live.textContent = uiText(key, values); }, 60);
  }
  function verifySite(site) { return api('/api/sites/' + apiKey(site) + '/verify', {}); }

  // --- modal dialogs: one focus trap and one inert background for every sheet ----------
  function focusable(container) {
    return [...container.querySelectorAll('button:not(:disabled), a[href], input:not(:disabled), textarea:not(:disabled), select:not(:disabled)')]
      .filter(function(node) { return node.tabIndex >= 0 && node.getClientRects().length > 0 && !node.closest('[hidden]'); });
  }
  // Tab and Shift+Tab stay inside the dialog; returns true when the key was handled. Every step
  // is made here: Safari does not tab to every control, so its own order cannot be left to it.
  function trapTab(event, dialog) {
    if (event.key !== 'Tab') return false;
    const items = focusable(dialog);
    if (!items.length) return false;
    event.preventDefault();
    const at = items.indexOf(document.activeElement);
    const next = at < 0 ? (event.shiftKey ? items.length - 1 : 0) : (at + (event.shiftKey ? items.length - 1 : 1)) % items.length;
    items[next].focus();
    return true;
  }
  // Everything outside the dialog becomes inert while it is open.
  function setBackgroundInert(dialog, on) {
    for (let node = dialog; node && node.parentElement; node = node.parentElement) {
      [...node.parentElement.children].forEach(function(sibling) {
        if (sibling === node || sibling.hasAttribute('data-never-inert')) return;
        if (on) { if (!sibling.hasAttribute('data-was-inert') && sibling.inert) sibling.setAttribute('data-was-inert', ''); sibling.inert = true; }
        else if (!sibling.hasAttribute('data-was-inert')) sibling.inert = false;
      });
    }
  }

  // --- site detail ----------------------------------------------------------
  const DAY_LABELS = {ok: 'Fine', timeout: 'Slow', error: 'Failed'};
  const SERVICES = {'FlareSolverr': ['Run the Quasarr Docker image to use the embedded browser', '/help#browser-checks'], 'Radarr': ['Set up Radarr for movies', '/settings/radarr#radarrUrl'],
    'Sonarr': ['Set up Sonarr for TV shows', '/settings/sonarr#sonarrUrl'], 'Radarr or Sonarr': ['Set up either Radarr or Sonarr', '/settings/radarr#radarrUrl']};
  // Primary action for a missing service; during onboarding it follows in the next step.
  function serviceFix(name, onboarding, primary) {
    const entry = SERVICES[name];
    if (!entry) return null;
    if (onboarding) return el('p', {className: 'fix-text muted'}, [t('You’ll set this up in the next step')]);
    if (primary) return el('a', {className: 'btn-primary', href: entry[1], text: entry[0]});
    return el('p', {className: 'fix-text'}, [el('a', {href: entry[1], text: entry[0]})]);
  }
  function ago(iso) {
    const when = Date.parse(iso);
    if (!when) return '';
    const seconds = (when - Date.now()) / 1000;
    const format = new Intl.RelativeTimeFormat(document.documentElement.lang || undefined, {numeric: 'auto'});
    const size = Math.abs(seconds);
    if (size < 3600) return format.format(Math.round(seconds / 60), 'minute');
    if (size < 86400) return format.format(Math.round(seconds / 3600), 'hour');
    return format.format(Math.round(seconds / 86400), 'day');
  }
  // the sentence is built here from the structured fields, so that it follows the language
  function failureText(source) {
    return t('Last {operation} failed: {error}', {operation: source.operation || 'use', error: {key: source.error || 'unknown error', values: source.error_args}});
  }
  function activitySummary(days) {
    const counts = countDays(days);
    if (!counts.fine && !counts.slow && !counts.failed) return t('No activity recorded yet');
    let streak = 0;
    for (let i = days.length - 1; i >= 0 && days[i].state === 'error'; i--) streak++;
    if (streak === 1) return t('Failed today');
    if (streak > 1) return t('Failed the last {count} days', {count: streak});
    if (!counts.slow && !counts.failed) return t('No problems recorded this week');
    return t('Some problems this week: {failed} failed, {slow} slow', counts);
  }

  // --- the site page: a header with one status line, then Setup, Activity and About groups ------
  function group(title, rows, foot, css) {
    return el('section', {className: 'group' + (css ? ' ' + css : '')}, [
      title ? el('h3', {className: 'group-title', text: title}) : null,
      el('div', {className: 'group-list'}, rows),
      foot ? el('p', {className: 'group-foot'}, [foot]) : null]);
  }
  function rowLink(label, href, light, extra) {
    return el('a', Object.assign({className: 'row', href: href}, extra || {}), [light ? lightNode(light) : null,
      el('span', {className: 'row-label'}, [t(label)]), el('span', {className: 'row-go', 'aria-hidden': 'true', text: '›'})]);
  }
  const lightNode = state => light(state);
  function infoRow(label, value) {
    return el('div', {className: 'row'}, [el('span', {className: 'row-label'}, [t(label)]), el('span', {className: 'row-value'}, [value])]);
  }
  function dayHistory(days) {
    const box = el('div', {className: 'days', role: 'img', 'aria-label': days.length ? {key: 'Last 7 days: {fine} fine, {slow} slow, {failed} failed', values: countDays(days)} : {key: 'No activity recorded yet'}});
    days.forEach(function(day, index) {
      const name = new Date(day.day + 'T12:00:00').toLocaleDateString(document.documentElement.lang || undefined, {weekday: 'narrow'});
      const label = {key: day.state ? DAY_LABELS[day.state] : 'No data'};
      box.appendChild(el('span', {className: 'day-col' + (index === days.length - 1 ? ' today' : ''), title: {key: '{label}: {text}', values: {label: day.day, text: label}}}, [
        el('span', {className: 'day ' + (day.state || 'none')}), el('span', {className: 'day-name', translate: 'no', text: name})]));
    });
    return box;
  }

  // hooks: {onboarding, reload(), verified(), scope, ui, verify}
  function renderSiteDetail(container, detail, hooks) {
    container.replaceChildren();
    const key = detail.key;
    const reload = hooks.reload;
    // what the user opened survives a redraw: the open rows, the forms, a focus to return
    const ui = hooks.ui || {};
    ui.changing = ui.changing || {};
    ui.forms = ui.forms || {};
    const scope = hooks.scope || 'page';
    const formUi = name => ui.forms[name] || (ui.forms[name] = {});
    const builtin = detail.kind === 'builtin';
    const title = builtin ? key : detail.name;
    const article = el('article', {className: 'detail groups'});
    container.appendChild(article);

    if (detail.configured === false) {
      const form = el('form', {className: 'inline-form address-form'});
      const input = el('input', {type: 'text', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false',
        placeholder: uiText('Address'), 'data-ph': 'Address', 'data-al': '{name} address', 'data-name': key,
        'aria-label': {key: '{name} address', values: {name: key}}});
      const message = el('div', {className: 'form-note', 'aria-live': 'polite'});
      const add = el('button', {type: 'submit', className: 'btn-primary submit', text: 'Add its address'});
      form.append(input, add, message);
      form.onsubmit = function(event) {
        event.preventDefault();
        const done = busyButton(add, 'Saving…');
        api('/api/sites/' + encodeURIComponent(key.toLowerCase()), {hostname: input.value}, 'PUT').then(function(data) {
          done();
          if (data.success) reload(); else setMessage(message, data.error, data.error_args);
        });
      };
      article.append(
        el('header', {className: 'detail-top'}, [el('span', {className: 'key big', translate: 'no', text: key}),
          el('h1', {className: 'addr-title muted'}, [t('Not added yet')])]),
        chips(detail, [], false),
        group('', [el('div', {className: 'row row-panel-form'}, [form])]));
      return;
    }

    const state = assess(detail, hooks.verify);
    const parts = partsOf(detail, hooks.verify);
    const first = state.reasons[0];

    // header: who it is, and one status line with the action that belongs to it
    let headline = 'Working';
    let headlineValues;
    let lightState = 'ok';
    const counted = countDays(detail.days || []);
    const noData = !counted.fine && !counted.slow && !counted.failed;
    if (state.off) { headline = 'Switched off'; lightState = 'none'; }
    else if (first === 'login') { headline = 'Login missing · searches skip {key}'; headlineValues = {key: key}; lightState = 'warn'; }
    else if (first === 'service') {
      // the same words as the board: what is missing, and what it costs
      const missing = (detail.missing || []).filter(name => name !== 'Login');
      const names = missing.length === 1 ? {key: missing[0]} : missing.map(name => uiText(name)).join(' + ');
      headline = '{names} needed · searches skip {key}'; headlineValues = {names: names, key: key}; lightState = 'warn';
    }
    else if (first === 'verify') { headline = 'Reader found nothing'; lightState = 'error'; }
    else if (first === 'error') { headline = 'Not working'; lightState = 'error'; }
    // nothing has run yet: not green until something did
    else if (noData && !(hooks.verify && hooks.verify.state === 'ok')) { headline = 'Not tested yet'; lightState = 'none'; }
    const result = el('p', {className: 'form-note result'});
    const status = el('div', {className: 'site-status hero ' + (state.off ? 'off' : lightState), role: 'status'}, [
      el('span', {className: 'status-light big ' + lightState, 'aria-hidden': 'true'}),
      el('div', {className: 'hero-text'}, [el('strong', {}, [t(headline, headlineValues)]),
        first === 'error' ? el('span', {className: 'status-detail'}, [failureText(detail)]) : null])]);
    let test = null;
    {
      // the answer of a test stays after the page is drawn again
      const seen = hooks.verify;
      if (seen && seen.state === 'ok' && seen.rows) setMessage(result, plural(seen.rows, 'Found {count} release', 'Found {count} releases'), {count: seen.rows});
      else if (seen && seen.state === 'failed') setMessage(result, 'Found nothing: {reason}', {reason: {key: seen.error || 'the check failed', values: seen.error_args}});
      test = el('button', {type: 'button', className: 'btn-secondary', text: 'Test now', 'data-focus-id': scope + ':test:' + key,
        onclick: function(event) {
          const button = event.currentTarget;
          const done = busyButton(button, 'Testing…');
          verifySite(detail).then(function(data) {
            // focus the user moved elsewhere while the test ran stays there
            const lost = !document.activeElement || document.activeElement === document.body || document.activeElement === button;
            done();
            const answer = data.ok
              ? {key: plural(data.rows, 'Found {count} release', 'Found {count} releases'), values: {count: data.rows}}
              : {key: 'Found nothing: {reason}', values: {reason: {key: data.error || 'the check failed', values: data.error_args}}};
            setMessage(result, answer.key, answer.values);
            // the page may be drawn again: the answer is read out by a region that stays
            announce('{name}: {result}', {name: key, result: answer});
            if (lost) button.focus();
            if (hooks.verified) {
              ui.refocusTest = lost;
              hooks.verified(detail.key, data);
            }
          });
        }});
      if (ui.refocusTest) {
        ui.refocusTest = false;
        // only when the redraw dropped the focus: a field the user is in keeps it
        setTimeout(function() { if (test.isConnected && !test.disabled && (!document.activeElement || document.activeElement === document.body)) test.focus(); });
      }
      // a site that cannot search yet has nothing to test: the status line says why
      if (!(state.reasons.includes('login') || state.reasons.includes('service') || state.off)) status.appendChild(test);
    }
    article.append(
      el('header', {className: 'detail-top'}, builtin
        ? [el('span', {className: 'key big', translate: 'no', text: title}), el('h1', {className: 'addr-title'}, [addressNode(detail.hostname, 44)])]
        // an own site is known by its name; the same short badge as on the board, the address beneath
        : [el('span', {className: 'key big', translate: 'no', title: detail.name, text: shortName(detail)}),
          el('div', {className: 'detail-name'}, [el('h1', {className: 'addr-title', translate: 'no', text: detail.name}), addressNode(detail.hostname, 44)])]),
      status, result);

    // setup: the rows that can be changed, each opens in place
    function editRow(name, label, value, form, open, lightState) {
      open = open || !!ui.changing[name];
      const panel = el('div', {className: 'row-panel', id: 'panel-' + name}, [form]);
      panel.hidden = !open;
      let row;
      // Escape closes the open row without saving what was typed and goes back to its button
      panel.addEventListener('keydown', function(event) {
        if (event.key !== 'Escape' || panel.hidden) return;
        event.preventDefault();
        event.stopPropagation();
        const form = panel.querySelector('form');
        if (form && form.discard) form.discard();
        panel.hidden = true;
        ui.changing[name] = false;
        row.setAttribute('aria-expanded', 'false');
        row.focus();
      });
      row = el('button', {type: 'button', className: 'row', 'data-row': name, 'aria-expanded': String(open), 'aria-controls': 'panel-' + name,
        'data-focus-id': scope + ':row:' + name,
        onclick: function() {
          const opening = panel.hidden;
          panel.hidden = !opening;
          ui.changing[name] = opening;
          row.setAttribute('aria-expanded', String(opening));
          if (opening) { const field = panel.querySelector('input'); if (field) { field.focus(); field.select(); } }
        }}, [lightState ? light(lightState) : null, el('span', {className: 'row-label'}, [t(label)]), el('span', {className: 'row-value'}, [value]),
        el('span', {className: 'row-go', 'aria-hidden': 'true', text: '›'})]);
      return [row, panel];
    }
    const setupRows = [];
    // a missing service comes first: it is what stops the site
    (detail.missing || []).filter(function(name) { return name !== 'Login'; }).forEach(function(name) {
      const entry = SERVICES[name];
      if (!entry) return;
      if (hooks.onboarding) setupRows.push(el('div', {className: 'row'}, [light('warn'), el('span', {className: 'row-label muted'}, [t('You’ll set this up in the next step')])]));
      else setupRows.push(rowLink(entry[0], entry[1], 'warn'));
    });
    const addressBroken = state.reasons.includes('error');
    if (builtin) {
      const form = addressForm(detail, {id: 'address-form', label: 'Save', scope: hooks.scope, ui: formUi('address'),
        onDone: function() { ui.changing.address = false; reload(); }});
      setupRows.push(...editRow('address', 'Address', addressNode(detail.hostname, 40), form, addressBroken, addressBroken ? 'error' : ''));
    } else {
      setupRows.push(el('a', {className: 'row', href: detail.edit_url, 'data-row': 'address'}, [el('span', {className: 'row-label'}, [t('Address')]),
        el('span', {className: 'row-value'}, [addressNode(detail.hostname, 40)]), el('span', {className: 'row-go', 'aria-hidden': 'true', text: '›'})]));
    }
    if (builtin) {
      const missing = state.reasons.includes('login');
      if (detail.needs_login) {
        const form = loginForm(detail, {id: 'login-form', label: 'Sign in', scope: hooks.scope, ui: formUi('login'),
          onDone: function() { ui.changing.login = false; reload(); }});
        const value = missing ? t('Missing') : detail.login_user ? el('span', {translate: 'no', text: detail.login_user}) : t('Signed in');
        setupRows.push(...editRow('login', 'Account login', value, form, missing, missing ? 'warn' : ''));
      } else {
        setupRows.push(infoRow('Account login', t('Not needed')));
      }
    }
    const readerValue = builtin ? (detail.modified ? 'Changed by you' : 'Built-in') : 'Yours';
    setupRows.push(el('a', {className: 'row', href: detail.edit_url, 'data-row': 'reader'}, [
      state.reasons.includes('verify') ? light('error') : null,
      el('span', {className: 'row-label'}, [t('Reader')]), el('span', {className: 'row-value'}, [t(readerValue)]),
      el('span', {className: 'row-go', 'aria-hidden': 'true', text: '›'})]));
    if (builtin && detail.modified) {
      setupRows.push(el('button', {type: 'button', className: 'row', 'data-focus-id': scope + ':reset', onclick: function(event) { resetReader(detail, event.currentTarget, reload); }},
        [el('span', {className: 'row-label'}, [t('Use the built-in reader…')])]));
    }
    if (!builtin) {
      setupRows.push(el('button', {type: 'button', className: 'row', 'data-focus-id': scope + ':share', onclick: function(event) { shareReader(detail, event.currentTarget); }},
        [el('span', {className: 'row-label'}, [t('Share')])]));
    }
    article.appendChild(group('Setup', setupRows, builtin && detail.modified ? t('Bug reports need the shipped reader.') : null));

    // activity: seven equal squares and one sentence
    const days = detail.days || [];
    const activityRows = [el('div', {className: 'row row-stack'}, [
      !noData ? dayHistory(days) : null, el('p', {className: 'summary-sentence'}, [activitySummary(days)])])];
    if (detail.issue) {
      const issue = detail.issue;
      const when = issue.timestamp ? ago(issue.timestamp) : '';
      activityRows.push(el('div', {className: 'row row-stack'}, [el('p', {className: 'problem-text'}, [failureText(issue), when ? ' · ' + when : ''])]));
      if (!hooks.onboarding) activityRows.push(rowLink('Report', '/statistics'));
    }
    article.appendChild(group('Activity · last 7 days', activityRows, (counts => counts.fine + counts.slow + counts.failed)(countDays(days)) ? t('Green is fine, amber slow, red failed, hollow no data. Today is outlined.') : null, 'activity'));

    // about: what the site offers
    const aboutRows = [];
    if (detail.language) {
      const value = el('span', {});
      let flag = windows && document.getElementById('flag-' + detail.lang);
      if (flag) flag = flag.content.firstElementChild.cloneNode(true);
      value.appendChild(flag || document.createTextNode(detail.flag ? detail.flag + ' ' : ''));
      if (flag) value.appendChild(document.createTextNode(' '));
      value.appendChild(t(detail.language));
      aboutRows.push(infoRow('Language', value));
    }
    if ((detail.kinds || []).length) aboutRows.push(infoRow('Offers', el('span', {}, detail.kinds.flatMap(function(kind, index) { return [index ? ' · ' : '', t(kind)]; }))));
    if (aboutRows.length) article.appendChild(group('About', aboutRows));

    // switch off (custom sites) and remove sit at the bottom; both are undone from the toast
    const bottom = [];
    if (!builtin) {
      const enabled = detail.enabled !== false;
      bottom.push(el('button', {type: 'button', className: 'row switch-site', 'data-focus-id': scope + ':switch', text: enabled ? 'Switch off' : 'Switch on',
        onclick: function(event) {
          const keyboard = window.Groups.byKeyboard(event);
          switchSite(detail, !enabled, function() {
            if (enabled) {
              window.Groups.toast('Switched off {name}', {name: detail.name}, async function() {
                const failure = await setEnabled(detail, true);
                if (failure) return failure;
                reload();
              }, {focus: keyboard, onHide: function() {
                // the toast leaves with the focus: back to the row that made it
                const row = document.querySelector('[data-focus-id="' + scope + ':switch"]');
                if (row) row.focus({preventScroll: true});
              }});
            }
            reload();
          });
        }}));
    }
    bottom.push(el('button', {type: 'button', className: 'row row-danger remove-site', 'data-focus-id': scope + ':remove',
      onclick: function(event) {
        const button = event.currentTarget;
        if (button.disabled) return;
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        removeSite(detail, hooks, event).finally(function() { button.disabled = false; button.removeAttribute('aria-busy'); });
      }}, [el('span', {className: 'row-label'}, [t('Remove {name}', {name: title})])]));
    article.appendChild(group('', bottom, null, 'bottom'));
  }

  // Open the row of a part (login or address) and put the cursor in its field.
  function focusPart(container, name, ui) {
    const row = container.querySelector('[data-row="' + name + '"]');
    const panel = row && row.nextElementSibling;
    if (!panel || !panel.classList.contains('row-panel')) return;
    if (panel.hidden) { panel.hidden = false; row.setAttribute('aria-expanded', 'true'); }
    if (ui) { ui.changing = ui.changing || {}; ui.changing[name] = true; }
    row.scrollIntoView({block: 'nearest'});
    const field = panel.querySelector('input');
    if (field) field.focus();
  }

  // On mobile the keyboard can shrink the visible area after focus has moved.
  function revealField() {
    const field = document.activeElement;
    if (!field || !field.matches || !field.matches('.sites input:not([type=checkbox]), .sites textarea')) return;
    const viewport = window.visualViewport;
    const top = (viewport && viewport.offsetTop) || 0;
    const height = (viewport && viewport.height) || window.innerHeight;
    const rect = field.getBoundingClientRect();
    if (rect.top < top + 12 || rect.bottom > top + height - 12) {
      window.scrollBy(0, rect.top - top - Math.max(12, (height - rect.height) / 2));
    }
  }
  document.addEventListener('focusin', function() { requestAnimationFrame(revealField); });
  if (window.visualViewport) window.visualViewport.addEventListener('resize', revealField);

  return {el: el, t: t, api: api, keyUrl: keyUrl, apiKey: apiKey, middle: middle, addressNode: addressNode,
    keyBadge: keyBadge, setBuiltinKeys: setBuiltinKeys, resumeRemoval: resumeRemoval, takeRefocus: takeRefocus, light: light, assess: assess, partsOf: partsOf, partText: partText,
    chips: chips, offers: offers, loginForm: loginForm, addressForm: addressForm, keepInputs: keepInputs,
    shareReader: shareReader, resetReader: resetReader, removeSite: removeSite, switchSite: switchSite, trapTab: trapTab, setBackgroundInert: setBackgroundInert, verifySite: verifySite,
    serviceFix: serviceFix, failureText: failureText, plural: plural, keepFocus: keepFocus, countDays: countDays, renderSiteDetail: renderSiteDetail, focusPart: focusPart};
})();
