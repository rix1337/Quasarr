(function() {
  'use strict';
  const U = window.SitesUI;
  const el = U.el;
  const t = U.t;
  const plural = U.plural;
  // per-site form state that outlives a card rebuild
  const uiOf = name => state.ui[name] || (state.ui[name] = {});
  const config = JSON.parse(document.getElementById('sites-config').textContent);
  const $ = id => document.getElementById(id);
  const state = {sites: [], catalog: [], verify: {}, filter: '', loaded: false, plan: null,
    editing: {}, ui: {}, runs: {}, lang: new Set(), kind: new Set()};
  // search and the filter menu appear with a long list
  const SEARCH_FROM = 8;
  let runCounter = 0;
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  let loadRevision = 0;
  const narrow = () => $('sites').clientWidth < 600;
  // #lang=de,en&kind=Movies: the language and offer filters
  location.hash.replace('#', '').split('&').forEach(function(part) {
    const pair = part.split('=');
    if (pair[0] === 'lang' || pair[0] === 'kind') {
      pair[1].split(',').filter(Boolean).forEach(function(value) {
        try { state[pair[0]].add(decodeURIComponent(value)); } catch {}
      });
    }
  });
  function syncHash() {
    const parts = [];
    ['lang', 'kind'].forEach(function(name) {
      if (state[name].size) parts.push(name + '=' + [...state[name]].sort().map(encodeURIComponent).join(','));
    });
    const hash = parts.length ? '#' + parts.join('&') : '';
    history.replaceState(null, '', location.pathname + location.search + hash);
    // the site page's back link returns to the same filters
    try { sessionStorage.setItem('sites-hash', hash); } catch {}
  }

  // --- the board ------------------------------------------------------------
  async function load() {
    const revision = ++loadRevision;
    const data = await U.api('/api/sites');
    if (revision !== loadRevision) return false;
    const feedback = $('site-feedback');
    feedback.replaceChildren();
    if (!data.success) {
      // not loaded is not empty: no first-run welcome, just the way to try again
      $('skeleton').hidden = true;
      feedback.append(el('div', {className: 'note error', role: 'alert'}, [uiMessage('Could not load sites.'), ' ',
        el('button', {className: 'link-button', type: 'button', text: 'Try Again', onclick: load})]));
      return false;
    }
    showSiteIssues(data.issue_count);
    state.sites = data.sites;
    state.catalog = data.catalog;
    U.setBuiltinKeys(data.catalog.map(entry => entry.key).concat(data.sites.filter(site => site.kind === 'builtin').map(site => site.key)));
    const first = !state.loaded;
    state.loaded = true;
    // text typed while the board was loading filters it as soon as it arrives
    if ($('search').value) onSearch(); else render();
    // a toast that has the focus (an Undo made by keyboard) keeps it
    const toastBox = document.getElementById('undo-toast');
    if (first && !data.sites.length && !narrow() && !(toastBox && toastBox.contains(document.activeElement))) $('add-address').focus();
    return true;
  }
  function matches(entry) {
    const query = state.filter;
    if (state.lang.size && !state.lang.has(entry.lang)) return false;
    if (state.kind.size && !(entry.kinds || []).some(kind => state.kind.has(kind))) return false;
    return !query || [entry.name, entry.key, entry.hostname].join(' ').toLowerCase().includes(query);
  }
  function byKey(a, b) { return a.key.localeCompare(b.key); }
  function verdict(site) { return U.assess(site, state.verify[site.key]); }
  // languages and offers that occur among your sites and the supported sites
  function facetOptions() {
    const options = {lang: new Map(), kind: new Map()};
    state.sites.concat(state.catalog).forEach(function(entry) {
      if (entry.lang) options.lang.set(entry.lang, entry.language || entry.lang);
      (entry.kinds || []).forEach(kind => options.kind.set(kind, kind));
    });
    return options;
  }
  function renderFacets(options) {
    const box = $('facets');
    const groups = [['lang', 'Filter by language'], ['kind', 'Filter by offers']].filter(group => options[group[0]].size > 1);
    $('filter-wrap').hidden = !groups.length || $('searchbar').hidden;
    if ($('filter-wrap').hidden) closeFilter();
    const active = state.lang.size + state.kind.size;
    $('filter-count').textContent = active ? String(active) : '';
    box.replaceChildren(...groups.map(function(group) {
      const name = group[0];
      // in the order of the names as shown, in the page language
      const lang = document.documentElement.lang || undefined;
      const values = [...options[name].entries()].sort((a, b) => uiText(a[1]).localeCompare(uiText(b[1]), lang));
      return el('div', {className: 'facet-group', role: 'group', 'aria-label': {key: group[1]}}, values.map(function(entry) {
        return el('button', {type: 'button', className: 'facet-button', 'data-facet': name, 'data-value': entry[0],
          'aria-pressed': String(state[name].has(entry[0])), text: entry[1], 'data-focus-id': 'facet:' + name + ':' + entry[0],
          onclick: function() {
            if (state[name].has(entry[0])) state[name].delete(entry[0]); else state[name].add(entry[0]);
            syncHash();
            render();
          }});
      }));
    }));
  }
  function closeFilter() {
    $('facets').hidden = true;
    $('filter-button').setAttribute('aria-expanded', 'false');
  }
  $('filter-button').onclick = function() {
    const open = $('facets').hidden;
    $('facets').hidden = !open;
    $('filter-button').setAttribute('aria-expanded', String(open));
  };
  document.addEventListener('click', function(event) {
    // a facet button is replaced by its own redraw, so a detached target is still inside the menu
    if (!$('facets').hidden && event.target.isConnected && !$('filter-wrap').contains(event.target)) closeFilter();
  });
  document.addEventListener('keydown', function(event) {
    if (event.key === 'Escape' && !$('facets').hidden) { closeFilter(); $('filter-button').focus(); }
  });
  function onSearch() {
    state.filter = $('search').value.trim().toLowerCase();
    render();
  }
  $('search').addEventListener('input', onSearch);
  $('search').addEventListener('keydown', function(event) {
    if (event.key === 'Escape' && $('search').value) { event.preventDefault(); $('search').value = ''; onSearch(); }
  });

  function render() {
    U.keepFocus(function() { U.keepInputs(renderBoard); });
  }
  function renderBoard() {
    const firstRun = state.loaded && !state.sites.length;
    $('sites').classList.toggle('first-run', firstRun);
    $('skeleton').hidden = state.loaded;
    $('hero').hidden = !firstRun;
    // decided once the sites are known, so an empty first run never flashes the button
    $('add-button').hidden = !state.loaded || firstRun;
    setTitle(firstRun);
    const many = state.sites.length >= SEARCH_FROM;
    if (state.loaded && !many && (state.filter || state.lang.size || state.kind.size)) {
      state.filter = '';
      state.lang.clear();
      state.kind.clear();
      $('search').value = '';
      syncHash();
    }
    $('searchbar').hidden = !many;
    const options = facetOptions();
    if (state.loaded) {
      // a filter whose value is gone, or whose group is hidden, cannot hold
      let pruned = false;
      ['lang', 'kind'].forEach(function(name) {
        [...state[name]].forEach(function(value) {
          if (options[name].size < 2 || !options[name].has(value)) { state[name].delete(value); pruned = true; }
        });
      });
      if (pruned) syncHash();
    }
    renderFacets(options);
    const sites = state.sites.filter(matches).sort(byKey);
    const needs = [];
    const working = [];
    const off = [];
    sites.forEach(function(site) {
      const verdictOf = verdict(site);
      if (verdictOf.off) off.push(site);
      else if (verdictOf.needs) needs.push(site);
      else working.push(site);
    });
    $('needs').hidden = !state.loaded || !needs.length;
    $('needs-count').textContent = needs.length ? String(needs.length) : '';
    // sites that miss the same service share one card; a login is each site's own
    const cards = [];
    const shared = new Map();
    needs.forEach(function(site) {
      if (verdict(site).reasons[0] !== 'service') { cards.push(needCard(site)); return; }
      const cause = serviceNames(site).slice().sort().join('|');
      if (!shared.has(cause)) { const group = []; shared.set(cause, group); cards.push(group); }
      shared.get(cause).push(site);
    });
    $('needs-list').replaceChildren(...cards.map(card => Array.isArray(card) ? serviceCard(card) : card));
    $('working').hidden = !working.length;
    $('working-count').textContent = working.length ? String(working.length) : '';
    $('working-list').replaceChildren(...working.map(boardRow));
    $('off-group').hidden = !off.length;
    $('off-count').textContent = off.length ? String(off.length) : '';
    $('off-list').replaceChildren(...off.map(offRow));

    renderCatalogRow();
    const filtering = !!(state.filter || state.lang.size || state.kind.size);
    $('no-sites-found').hidden = !filtering || sites.length > 0;
    syncSheet();

    if (config.onboarding) {
      const button = $('finish');
      // a switched-off site cannot carry the setup: only the others count
      const live = state.sites.filter(site => !verdict(site).off).length;
      button.disabled = !live || button.hasAttribute('aria-busy');
      if (!button.hasAttribute('aria-busy')) {
        if (live) setMessage(button, plural(live, 'Continue with {count} site', 'Continue with {count} sites'), {count: live});
        else setMessage(button, 'Continue');
      }
      $('finish-why').hidden = !!live;
    }
    renderPlanStrip();
  }
  function setTitle(firstRun) {
    const title = $('page-title');
    const text = firstRun ? 'Add your sites' : title.getAttribute('data-title');
    if (title.getAttribute('data-shown') !== text) {
      title.setAttribute('data-shown', text);
      setMessage(title, text);
    }
  }

  function siteLink(site, className, children) {
    return el('a', {className: className, href: U.keyUrl(site), 'data-key': site.key, 'data-focus-id': 'site:' + className + ':' + site.key}, children);
  }
  // one sentence for the state of a site, the same wording on the board and the site page
  function siteStatus(site) {
    const verdictOf = verdict(site);
    const run = state.verify[site.key];
    if (verdictOf.off) return {state: 'none', text: 'Switched off'};
    if (run && run.state === 'running') return {state: 'busy', text: 'Checking…'};
    const first = verdictOf.reasons[0];
    if (!first) return {state: 'ok', text: 'Working'};
    if (first === 'login') return {state: 'warn', text: 'Login missing'};
    if (first === 'verify') return {state: 'error', text: 'Reader found nothing'};
    if (first === 'error') return {state: 'error', text: 'Not working'};
    return {state: 'warn', text: 'Setup needed'};
  }
  function boardRow(site) {
    const status = siteStatus(site);
    // a working site needs no word: the lane says it. The others say what is wrong.
    const quiet = status.state === 'ok';
    const sub = el('span', {className: 'row-sub'}, quiet ? [] : [U.light(status.state), t(status.text)]);
    if ((site.kinds || []).length || site.flag) { if (!quiet) sub.appendChild(document.createTextNode(' · ')); sub.appendChild(U.offers(site)); }
    const row = siteLink(site, 'row site-row', [
      el('span', {className: 'c-site'}, [U.keyBadge(site)]),
      el('span', {className: 'row-main'}, [el('span', {className: 'c-addr'}, [site.kind === 'custom' ? el('span', {className: 'site-name', translate: 'no', text: site.name}) : U.addressNode(site.hostname, 40)]), sub]),
      el('span', {className: 'row-go', 'aria-hidden': 'true', text: '›'})
    ]);
    row.id = 'site-' + site.key;
    return row;
  }

  // a switched-off row keeps its link and gains a button beside it
  function offRow(site) {
    const row = boardRow(site);
    const button = el('button', {type: 'button', className: 'link-button row-action', text: 'Switch on',
      'aria-label': {key: 'Switch on {name}', values: {name: site.name}},
      onclick: function() { U.switchSite(site, true, function() { delete state.verify[site.key]; load(); }); }});
    return el('div', {className: 'row-wrap'}, [row, button]);
  }

  // --- supported sites: one row that opens the catalog in the Add sheet ------------------
  function renderCatalogRow() {
    const left = state.catalog.filter(entry => !entry.added).length;
    const filtering = !!(state.filter || state.lang.size || state.kind.size);
    $('catalog-group').hidden = !left || filtering;
    if (state.sites.length) setMessage($('catalog-title'), plural(left, '{count} more supported site', '{count} more supported sites'), {count: left});
    else setMessage($('catalog-title'), plural(left, 'Or pick from {count} supported site', 'Or pick from {count} supported sites'), {count: left});
  }
  $('catalog-row').onclick = function() { openSheet('catalog'); };

  // --- Needs you: one card, one primary action ----------------------------------------
  const serviceNames = site => (site.missing || []).filter(name => name !== 'Login');
  // one cause, one card: "Radarr or Sonarr needed · AL AT BY", one button
  function serviceCard(group) {
    const missing = serviceNames(group[0]);
    // one name stays a message, so it follows a language change
    const names = missing.length === 1 ? {key: missing[0]} : missing.map(name => uiText(name)).join(' + ');
    const card = el('article', {className: 'need-card', id: 'need-' + group[0].key});
    const keys = group.map(site => site.key).join(', ');
    card.appendChild(el('div', {className: 'need-head'}, [el('strong', {}, [t('{names} needed', {names: names})]),
      el('span', {className: 'need-keys'}, group.map(site => siteLink(site, 'key-link', [U.keyBadge(site)])))]));
    card.appendChild(el('p', {className: 'consequence'}, [group.length > 1 ? t('Searches skip {keys} until their setup is finished.', {keys: keys})
      : t('Searches skip {key} until its setup is finished.', {key: keys})]));
    const fixes = el('div', {className: 'need-fixes'});
    const fix = U.serviceFix(missing[0], config.onboarding, true);
    if (fix) fixes.appendChild(fix);
    missing.slice(1).forEach(function(name) {
      const link = U.serviceFix(name, config.onboarding, false);
      if (link) fixes.appendChild(link);
    });
    card.appendChild(fixes);
    return card;
  }
  function needCard(site) {
    const verdictOf = verdict(site);
    const reasons = verdictOf.reasons;
    const first = reasons[0];
    const broken = first === 'error' || first === 'verify';
    const title = first === 'login' ? 'Login missing' : first === 'verify' ? 'Reader found nothing'
      : first === 'error' ? 'Not working' : 'Setup needed';
    const card = el('article', {className: 'need-card' + (broken ? ' error' : ''), id: 'need-' + site.key});
    card.appendChild(siteLink(site, 'need-head', [U.keyBadge(site), el('strong', {text: title}),
      el('span', {className: 'need-addr'}, [U.addressNode(site.hostname, 28)]), el('span', {className: 'c-go', 'aria-hidden': 'true', text: '›'})]));
    // row 2: the consequence in one sentence
    if (first === 'login') card.appendChild(el('p', {className: 'consequence'}, [t('Searches skip {key} until you sign in.', {key: site.key})]));
    else if (first === 'verify') card.appendChild(el('p', {className: 'consequence'}, [t('Reader found nothing at {address}', {address: site.hostname})]));
    else card.appendChild(el('p', {className: 'consequence'}, [U.failureText(site)]));
    // row 3: exactly one primary action
    const fixes = el('div', {className: 'need-fixes'});
    const result = el('p', {className: 'form-note result', 'aria-live': 'polite'});
    if (first === 'login') {
      fixes.appendChild(U.loginForm(site, {label: 'Sign in', scope: 'board', ui: uiOf('login:' + site.key), onDone: function() { signedIn(site); }}));
    } else if (site.kind === 'builtin') {
      const again = el('button', {type: 'button', className: 'btn-primary', text: 'Test again', 'data-focus-id': 'again:' + site.key,
        onclick: function(event) { testAgain(site, card, event.currentTarget, result); }});
      const form = U.addressForm(site, {label: 'Save', scope: 'board', ui: uiOf('address:' + site.key), onDone: function() {
        delete state.editing[site.key];
        delete state.verify[site.key];
        load().then(function() { verifyKeys([site.key]); });
      }, onCancel: function() { delete state.editing[site.key]; form.hidden = true; actions.hidden = false; }});
      // an open form survives the board's refreshes, with what was typed
      const editing = state.editing[site.key];
      form.hidden = !editing;
      const field = form.querySelector('input');
      if (editing) field.value = editing.value;
      field.addEventListener('input', function() { state.editing[site.key] = {value: field.value}; });
      const change = el('button', {type: 'button', className: 'link-button', text: 'Change address',
        onclick: function() { state.editing[site.key] = {value: field.value}; form.hidden = false; actions.hidden = true; form.focusField(); }});
      const actions = el('div', {className: 'actions'}, [again, change]);
      actions.hidden = !!editing;
      fixes.append(actions, form);
    } else {
      fixes.appendChild(el('a', {className: 'btn-primary', href: '/sources/custom/' + U.apiKey(site), text: 'Open editor'}));
    }
    // further problems stay quiet text links
    serviceNames(site).forEach(function(name) {
      const link = U.serviceFix(name, config.onboarding, false);
      if (link) fixes.appendChild(link);
    });
    // a test that is running or has answered shows on the rebuilt card too
    const test = uiOf('test:' + site.key);
    test.result = result;
    if (test.message) setMessage(result, test.message, test.values);
    if (test.busy) test.stop = busyButton(fixes.querySelector('.btn-primary'), 'Testing…');
    fixes.appendChild(result);
    card.appendChild(fixes);
    return card;
  }
  async function testAgain(site, card, button, result) {
    const test = uiOf('test:' + site.key);
    if (test.busy) return;
    test.busy = true;
    test.message = '';
    test.stop = busyButton(button, 'Testing…');
    const data = await U.verifySite(site);
    test.busy = false;
    if (test.stop) test.stop();
    const live = test.result || result;
    if (data.success && data.ok) {
      state.verify[site.key] = {state: 'ok', rows: data.rows};
      test.message = 'Works again';
      test.values = undefined;
      setMessage(live, test.message);
      const current = document.getElementById('need-' + site.key) || card;
      current.classList.add('fixed');
      leave(current, function() { delete state.ui['test:' + site.key]; render(); toast('{key} works now', {key: site.key}); }, 2000);
    } else {
      state.verify[site.key] = {state: 'failed', error: data.error};
      test.message = 'Still failing: {reason}';
      test.values = {reason: {key: data.error || 'the check failed', values: data.error_args}};
      setMessage(live, test.message, test.values);
    }
  }
  // the card fades out (no motion when reduced) before the board moves on
  function leave(card, after, wait) {
    setTimeout(function() {
      card.classList.add('leaving');
      setTimeout(after, reduced.matches ? 0 : 200);
    }, wait || 0);
  }
  function signedIn(site) {
    delete state.verify[site.key];
    load().then(function() { verifyKeys([site.key], true); });
  }

  // --- verifying readers -----------------------------------------------------
  let refreshTimer = 0;
  function softRender() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(render, 150);
  }
  async function runPool(items, limit, worker) {
    let index = 0;
    const runners = Array.from({length: Math.min(limit, items.length)}, async function() {
      while (index < items.length) {
        const item = items[index++];
        await worker(item);
      }
    });
    await Promise.all(runners);
  }
  function verifyKeys(keys, announce) {
    const sites = keys.map(key => state.sites.find(site => site.key === key))
      .filter(site => site && site.kind === 'builtin' && !(site.missing || []).length);
    // a newer run, or an undo, outdates the answer of an older one
    const token = ++runCounter;
    sites.forEach(site => { state.verify[site.key] = {state: 'running'}; state.runs[site.key] = token; });
    softRender();
    return runPool(sites, 4, async function(site) {
      const data = await U.verifySite(site);
      if (state.runs[site.key] !== token) return;
      const ok = data.success && data.ok;
      state.verify[site.key] = ok ? {state: 'ok', rows: data.rows} : {state: 'failed', error: data.error};
      if (ok && announce) toast('{key} works now', {key: site.key});
      softRender();
    });
  }

  // --- the Add sheet: four ways to add sites, one field each ------------------------------
  const SEGMENTS = ['address', 'list'];
  const FIELDS = {address: 'add-address', list: 'add-list'};
  const GO = {address: 'add-address-go', list: 'add-list-go'};
  const sheetOpen = () => $('sites').classList.contains('sheet-open');
  // the first-run page shows the sheet as part of the page
  const inline = () => $('sites').classList.contains('first-run');
  let segment = 'address';
  function showSegment(name) {
    const catalog = name === 'catalog';
    $('add-main').hidden = catalog;
    $('add-catalog').hidden = !catalog;
    if (catalog) { segment = 'catalog'; renderCatalogList(); return; }
    segment = name;
    SEGMENTS.forEach(function(entry) {
      const on = entry === name;
      const tab = $('tab-' + entry);
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1;
      $('seg-' + entry).hidden = !on;
    });
  }
  function focusSegment() {
    const field = segment === 'catalog' ? $('catalog-search') : $(FIELDS[segment]);
    field.focus({preventScroll: false});
  }
  SEGMENTS.forEach(function(name, index) {
    const tab = $('tab-' + name);
    tab.onclick = function() { showSegment(name); };
    tab.onkeydown = function(event) {
      const to = {ArrowRight: (index + 1) % 2, ArrowLeft: (index + 1) % 2, Home: 0, End: 1}[event.key];
      if (to === undefined) return;
      event.preventDefault();
      showSegment(SEGMENTS[to]);
      $('tab-' + SEGMENTS[to]).focus();
    };
    const field = $(FIELDS[name]);
    const action = $(GO[name]);
    field.addEventListener('input', function() { action.disabled = !field.value.trim(); });
  });
  function syncSheet() {
    const sheet = $('add-sheet');
    if (inline()) $('sites').classList.remove('sheet-open');
    sheet.hidden = !(inline() || sheetOpen());
    $('add-close').hidden = inline();
    $('add-button').setAttribute('aria-expanded', String(sheetOpen()));
    sheet.classList.toggle('inline', inline());
    syncBackdrop();
  }
  // a phone's bottom sheet dims the page; a tap on the dimmed page closes it
  function syncBackdrop() { $('sheet-backdrop').hidden = !(sheetOpen() && !inline() && narrow()); }
  $('sheet-backdrop').onclick = function() { closeSheet(); };
  function openSheet(name) {
    $('sites').classList.add('sheet-open');
    showSegment(name || (segment === 'catalog' ? 'address' : segment));
    syncSheet();
    applySheetMode();
    focusSegment();
  }
  // a phone gets a modal bottom sheet; a wide page a popover under the button
  // setBackgroundInert is not idempotent: a second "on" would remember the first as the page's own
  let sheetInert = false;
  function applySheetMode() {
    if (!sheetOpen()) return;
    const sheet = $('add-sheet');
    const modal = !inline() && narrow();
    if (modal) {
      sheet.setAttribute('role', 'dialog');
      sheet.setAttribute('aria-modal', 'true');
    } else {
      sheet.removeAttribute('aria-modal');
      if (!inline()) sheet.setAttribute('role', 'dialog');
    }
    if (modal !== sheetInert) { sheetInert = modal; U.setBackgroundInert(sheet, modal); }
    syncBackdrop();
  }
  function closeSheet() {
    if (!sheetOpen()) return;
    $('sites').classList.remove('sheet-open');
    if (sheetInert) { sheetInert = false; U.setBackgroundInert($('add-sheet'), false); }
    syncSheet();
    if (!$('add-button').hidden && !(state.plan && state.plan.open)) $('add-button').focus();
  }
  // Swipe down on the grabber or the title bar to dismiss a phone sheet. The sheet follows the
  // finger; on release it closes when it is dragged past 40% of its height or flicked down faster
  // than 0.5 px/ms, and springs back otherwise. With reduced motion it does not move, it only closes.
  function swipeToClose(sheet, zones, close, active) {
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let drag = null;
    function start(event) {
      if (!active() || event.button > 0 || event.target.closest('button, a, input')) return;
      drag = {id: event.pointerId, y: event.clientY, samples: [{t: event.timeStamp, y: event.clientY}], offset: 0};
      event.currentTarget.setPointerCapture(event.pointerId);
      sheet.style.transition = 'none';
    }
    function move(event) {
      if (!drag || event.pointerId !== drag.id) return;
      drag.samples.push({t: event.timeStamp, y: event.clientY});
      drag.offset = Math.max(0, event.clientY - drag.y);
      if (!reduced.matches) sheet.style.transform = 'translateY(' + drag.offset + 'px)';
    }
    function end(event) {
      if (!drag || event.pointerId !== drag.id) return;
      const done = drag;
      drag = null;
      const far = done.offset > 0.4 * sheet.getBoundingClientRect().height;
      // the speed of the last 100 ms before release: a finger that rested has none
      const recent = done.samples.filter(sample => sample.t > event.timeStamp - 100);
      const speed = recent.length > 1 ? (recent[recent.length - 1].y - recent[0].y) / Math.max(1, recent[recent.length - 1].t - recent[0].t) : 0;
      const fast = event.type === 'pointerup' && speed > 0.5 && done.offset > 8;
      sheet.style.transition = '';
      if (event.type === 'pointerup' && (far || fast)) {
        sheet.style.transform = '';
        close();
      } else if (reduced.matches) {
        sheet.style.transform = '';
      } else {
        // spring back
        sheet.style.transition = 'transform .2s cubic-bezier(.2,.9,.3,1)';
        sheet.style.transform = '';
        setTimeout(function() { sheet.style.transition = ''; }, 220);
      }
    }
    zones.forEach(function(zone) {
      zone.addEventListener('pointerdown', start);
      zone.addEventListener('pointermove', move);
      zone.addEventListener('pointerup', end);
      zone.addEventListener('pointercancel', end);
    });
  }
  swipeToClose($('add-sheet'), [$('add-sheet').querySelector('.sheet-handle'), $('add-sheet').querySelector('.sheet-head')],
    closeSheet, function() { return narrow() && !inline(); });
  $('add-button').onclick = function() { if (sheetOpen()) closeSheet(); else openSheet(); };
  $('add-close').onclick = closeSheet;
  document.addEventListener('keydown', function(event) {
    if (!sheetOpen() || inline()) return;
    if (event.key === 'Escape') { event.preventDefault(); closeSheet(); }
    else if (narrow()) U.trapTab(event, $('add-sheet'));
  });
  document.addEventListener('mousedown', function(event) {
    if (!sheetOpen() || inline() || narrow()) return;
    if (!$('add-sheet').contains(event.target) && !$('add-button').contains(event.target) && !(document.getElementById('undo-toast') && document.getElementById('undo-toast').contains(event.target))) closeSheet();
  });
  // the catalog view: supported sites you have not added; a tap starts the Address segment
  function renderCatalogList() {
    const query = $('catalog-search').value.trim().toLowerCase();
    const entries = state.catalog.filter(entry => !entry.added)
      .filter(entry => !query || [entry.key, entry.language || '', (entry.kinds || []).join(' ')].join(' ').toLowerCase().includes(query))
      .sort(byKey);
    $('catalog-none').hidden = entries.length > 0;
    $('catalog-list').replaceChildren(...entries.map(function(entry) {
      const name = entry.key.toUpperCase();
      const site = {key: name, name: name, kind: 'builtin', hostname: ''};
      return el('button', {type: 'button', className: 'row catalog-entry', 'data-key': name, 'data-focus-id': 'cat:' + name,
        onclick: function() { chooseKey(name); }}, [U.keyBadge(site), el('span', {className: 'row-main'}, [U.chips(entry, [], false)]),
        el('span', {className: 'row-go', 'aria-hidden': 'true', text: '›'})]);
    }));
  }
  $('catalog-search').addEventListener('input', renderCatalogList);
  $('catalog-back').onclick = function() { showSegment('address'); focusSegment(); };
  // A supported site picked from the catalog: its key stays beside the field, which takes the address only.
  let chosenKey = null;
  function setKey(key) {
    chosenKey = key;
    $('key-pick').hidden = !key;
    $('key-pick-badge').textContent = key || '';
    setMessage($('add-address-label'), key ? 'Address of {key}' : 'Address of the site', {key: key});
    setMessage($('add-address-go'), key ? 'Add {key}' : 'Check address', {key: key});
  }
  $('key-pick-clear').onclick = function() {
    showSegment('address');
    setKey(null);
    $('add-address-go').disabled = !$('add-address').value.trim();
    $('add-sheet').scrollTop = 0;
    $('add-address').focus({preventScroll: true});
  };
  function chooseKey(key) {
    showSegment('address');
    const field = $('add-address');
    field.value = '';
    setKey(key);
    $('add-address-go').disabled = true;
    field.focus();
  }
  // each action keeps its own field: Enter in a one-line field, Ctrl or Cmd+Enter in a list
  $('seg-address').onsubmit = function(event) {
    event.preventDefault();
    const value = $('add-address').value.trim();
    // a key picked from the catalog goes with the address; a typed "KEY = address" stands on its own
    planText(chosenKey && !value.includes('=') ? chosenKey + ' = ' + value : value, false, undefined, $('add-address-go'));
  };
  // the List takes lines, one link to a list, or the text of a shared reader (which the editor imports)
  const isLink = text => /^https?:\/\/\S+$/i.test(text.trim());
  const isReader = text => text.trim().startsWith('{') || text.includes('TEMPLATE');
  $('seg-list').onsubmit = function(event) {
    event.preventDefault();
    const text = $('add-list').value;
    if (isLink(text)) { loadList(text.trim(), $('add-list-go')); return; }
    if (isReader(text)) {
      // the editor's import dialog opens with the pasted text
      try { sessionStorage.setItem('quasarr-import-text', text); } catch {}
      location.href = '/sources/custom';
      return;
    }
    planText(text, false, undefined, $('add-list-go'));
  };
  $('add-list').addEventListener('input', function() {
    const text = $('add-list').value;
    setMessage($('add-list-go'), isLink(text) ? 'Load list' : isReader(text) ? 'Open in editor' : 'Check list');
  });
  ['add-list'].forEach(function(id) {
    $(id).addEventListener('keydown', function(event) {
      if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); $(id).form.requestSubmit(); }
    });
  });
  document.addEventListener('keydown', function(event) {
    if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    if (target.matches && target.matches('input, textarea, select, [contenteditable]')) return;
    if (narrow() || $('searchbar').hidden) return;
    event.preventDefault();
    $('search').focus();
  });
  if (config.import_url) {
    let host = '';
    try { host = new URL(config.import_url).host; } catch {}
    // the list link carries a token, so only its host is ever shown
    const chip = $('list-chip');
    chip.hidden = false;
    setMessage(chip, '↻ Update from your list ({host})', {host: host});
    chip.onclick = function() { loadList(config.import_url, chip); };
  }
  showSegment('address');
  function clearFields() {
    Object.values(FIELDS).forEach(function(id) { $(id).value = ''; $(id).dispatchEvent(new Event('input')); });
    setKey(null);
  }

  // --- the plan --------------------------------------------------------------
  const KINDS = ['new', 'moved', 'unchanged', 'need', 'invalid', 'failed'];
  const KIND_LABELS = {new: 'new', moved: 'moved', unchanged: 'unchanged', need: 'need you', invalid: 'invalid', failed: 'not added'};

  async function loadList(url, button) {
    const done = busyButton(button || $('list-chip'), 'Loading…');
    const data = await U.api('/api/hostnames/import-url', {url: url});
    done();
    // a list whose every address is refused still shows each one with its reason
    const refused = data.errors && Object.keys(data.errors).length;
    if (!data.success && !refused) { showNote('error', data.error, data.error_args); return; }
    const text = Object.keys(data.hostnames || {}).map(key => key + ' = ' + data.hostnames[key]).join('\n');
    planText(text, true, data.errors);
  }
  function showNote(kind, message, values) {
    closeSheet();
    $('site-feedback').replaceChildren(el('div', {className: 'note ' + kind, role: kind === 'error' ? 'alert' : 'status'}, [uiMessage(message, values)]));
  }
  async function planText(text, fromLink, listErrors, button, closed) {
    if (!text.trim() && !Object.keys(listErrors || {}).length) { showNote('error', 'Paste at least one hostname.'); return; }
    const done = button && !fromLink ? busyButton(button, 'Checking…') : () => {};
    const data = text.trim() ? await U.api('/api/sites/plan', {text: text}) : {success: true, lines: []};
    done();
    if (!data.success) { showNote('error', data.error, data.error_args); return; }
    $('site-feedback').replaceChildren();
    closeSheet();
    const plan = {
      fromLink: !!fromLink,
      lines: data.lines.map(line => ({...line, pending: line.kind === 'check', done: false, discarded: false, result: null})),
      open: !closed, shown: null, checked: 0
    };
    // addresses a list link gave that are not valid are lines too, with their reason
    Object.keys(listErrors || {}).forEach(function(key) {
      const entry = listErrors[key] || {};
      plan.lines.push({hostname: entry.hostname || '', key: key.toUpperCase(), kind: 'invalid', previous: '', error: entry.error || 'Not a valid address',
        error_args: entry.error_args || {}, pending: false, done: false, discarded: false, result: null});
    });
    plan.total = plan.lines.filter(line => line.pending).length;
    state.plan = plan;
    renderPlan();
    runChecks(plan);
  }
  function previousFor(key) {
    const site = state.sites.find(entry => entry.kind === 'builtin' && entry.key === key);
    return site ? site.hostname : '';
  }
  function resolveLine(line, key) {
    const taken = state.plan && state.plan.lines.find(other => other !== line && !other.discarded && other.key
      && other.key.toLowerCase() === key.toLowerCase() && ['new', 'moved', 'unchanged'].includes(other.kind));
    if (taken) {
      line.key = null;
      line.kind = 'check';
      line.pending = false;
      line.result = {verified: [], possible: [], duplicate: key};
      return;
    }
    line.key = key;
    line.previous = previousFor(key);
    line.kind = !line.previous ? 'new' : line.previous.toLowerCase() === line.hostname.toLowerCase() ? 'unchanged' : 'moved';
    line.result = null;
    line.pending = false;
  }
  function statusOf(line) {
    if (line.done || line.discarded) return 'done';
    if (line.pending) return 'pending';
    if (line.kind === 'check') return 'need';
    return line.kind;
  }
  async function runChecks(plan) {
    const lines = plan.lines.filter(line => line.pending);
    await runPool(lines, 6, async function(line) {
      if (state.plan !== plan) return;
      const data = await U.api('/api/sites/check', {hostnames: line.hostname});
      plan.checked++;
      if (state.plan !== plan) return;
      line.pending = false;
      const result = data.success && data.results && data.results[0];
      if (!result) {
        line.result = {unreachable: data.error || 'the check failed', verified: [], possible: []};
      } else if (result.blocked) {
        line.kind = 'invalid';
        line.error = result.blocked;
      } else if (result.added_as) {
        line.kind = 'unchanged';
        line.key = result.added_as;
      } else if (!result.unreachable && result.named) {
        resolveLine(line, result.named);
      } else if (!result.unreachable && result.verified.length) {
        resolveLine(line, result.verified[0].key);
      } else {
        line.result = result;
      }
      if (plan.open && !plan.shown && statusOf(line) === 'need') plan.shown = 'need';
      renderPlan();
    });
  }
  function tally(plan) {
    const counts = {new: 0, moved: 0, unchanged: 0, need: 0, invalid: 0, failed: 0, pending: 0};
    plan.lines.forEach(function(line) {
      const status = statusOf(line);
      if (status !== 'done') counts[status]++;
    });
    return counts;
  }
  function planRemaining(plan) {
    const counts = tally(plan);
    return counts.new + counts.moved + counts.need + counts.pending;
  }

  let modalPlan = false;
  function renderPlan() { U.keepFocus(renderPlanNow); }
  function renderPlanNow() {
    const plan = state.plan;
    const panel = $('plan');
    renderPlanStrip();
    if (!plan || !plan.open) {
      panel.hidden = true;
      $('scrim').hidden = true;
      if (modalPlan) { modalPlan = false; U.setBackgroundInert(panel, false); }
      return;
    }
    const counts = tally(plan);
    // one address is a sentence and one button, not a bar and a legend
    const single = plan.lines.length === 1 && !plan.fromLink;
    panel.classList.toggle('single', single);
    // one address always shows what it is now, also after a candidate was picked
    if (single && !counts.pending) plan.shown = statusOf(plan.lines[0]);
    const wasHidden = panel.hidden;
    panel.hidden = false;
    $('scrim').hidden = false;
    if (narrow() && !modalPlan) {
      modalPlan = true;
      U.setBackgroundInert(panel, true);
      $('scrim').inert = false;
    }
    setMessage($('plan-title'), plan.fromLink ? plural(plan.lines.length, 'List link · {count} line', 'List link · {count} lines')
      : plan.lines.length > 1 ? 'List · {count} lines' : 'One address', {count: plan.lines.length});
    // one proportional bar, coloured by kind; the legend below opens each group
    const bar = $('plan-bar');
    bar.replaceChildren(...KINDS.concat('pending').filter(kind => counts[kind]).map(function(kind) {
      const segment = el('span', {className: 'seg ' + kind});
      segment.style.flexGrow = String(counts[kind]);
      return segment;
    }));
    const legend = $('plan-counts');
    $('plan-bar').hidden = single;
    legend.hidden = single;
    legend.replaceChildren(...KINDS.filter(kind => counts[kind] || kind === plan.shown).map(function(kind) {
      return el('button', {type: 'button', className: 'legend-button ' + kind, 'data-focus-id': 'legend:' + kind, 'aria-expanded': String(plan.shown === kind),
        onclick: function() { plan.shown = plan.shown === kind ? null : kind; renderPlan(); }},
        [el('span', {className: 'swatch ' + kind, 'aria-hidden': 'true'}), el('b', {text: String(counts[kind])}), el('span', {}, [t(KIND_LABELS[kind])])]);
    }));
    const rows = $('plan-rows');
    rows.replaceChildren();
    if (plan.shown) {
      const lines = plan.lines.filter(line => statusOf(line) === plan.shown);
      lines.slice(0, 100).forEach(line => rows.appendChild(planRow(line, plan.shown, single)));
      if (lines.length > 100) rows.appendChild(el('p', {className: 'muted'}, [t('… and {count} more', {count: lines.length - 100})]));
    } else if (!single) {
      rows.appendChild(el('p', {className: 'muted'}, [t('Tap a number to see the sites')]));
    }
    const apply = $('apply');
    apply.disabled = !(counts.new + counts.moved);
    // one address that is not recognised has nothing to add: its own card holds every way on
    apply.hidden = single && apply.disabled && !counts.pending;
    if (!apply.hasAttribute('aria-busy')) {
      const only = single && plan.lines[0].key ? plan.lines[0].key : '';
      if (only && counts.new) setMessage(apply, 'Add {key}', {key: only});
      else if (only && counts.moved) setMessage(apply, 'Update {key}', {key: only});
      else if (counts.new && counts.moved) setMessage(apply, 'Add {added} · update {updated}', {added: counts.new, updated: counts.moved});
      else if (counts.moved) setMessage(apply, 'Update {count}', {count: counts.moved});
      else setMessage(apply, 'Add {count}', {count: counts.new});
    }
    const note = $('plan-progress-text');
    if (counts.pending) setMessage(note, 'Identifying {count}…', {count: counts.pending});
    else if (!counts.new && !counts.moved) setMessage(note, single ? '' : 'Nothing to add or update yet');
    else setMessage(note, '');
    // nothing to add and nothing to say: no empty footer under the card
    panel.querySelector('.plan-foot').hidden = apply.hidden && !note.textContent.trim();
    // a disabled Apply cannot take focus; the way out of the sheet can
    if (wasHidden) (apply.disabled ? $('plan-close') : apply).focus({preventScroll: true});
  }
  // "at.invalid is AT" with what the site offers beneath
  function singleRow(line) {
    const entry = state.catalog.find(item => item.key.toUpperCase() === String(line.key).toUpperCase());
    return el('div', {className: 'plan-single'}, [
      el('p', {className: 'plan-sentence'}, [line.previous && line.previous !== line.hostname
        ? t('Change {key} from {previous} to {host}', {key: line.key, previous: line.previous, host: line.hostname})
        : t('{host} is {key}', {host: line.hostname, key: line.key})]),
      entry ? U.chips(entry, [], true) : null]);
  }
  function planRow(line, kind, single) {
    if (single && line.key && ['new', 'moved', 'unchanged'].includes(kind)) return singleRow(line);
    const host = el('span', {className: 'plan-host'}, [U.addressNode(line.hostname, 34)]);
    if (kind === 'new') return el('div', {className: 'plan-row'}, [host, el('span', {className: 'key', translate: 'no', text: line.key})]);
    if (kind === 'moved') {
      return el('div', {className: 'plan-row'}, [el('span', {className: 'key', translate: 'no', text: line.key}),
        U.addressNode(line.previous, 26), el('span', {'aria-hidden': 'true', text: '→'}), host]);
    }
    if (kind === 'unchanged') return el('div', {className: 'plan-row'}, [host, line.key ? el('span', {className: 'key', translate: 'no', text: line.key}) : null]);
    if (kind === 'invalid' || kind === 'failed') return el('div', {className: 'plan-row'}, [host, el('span', {className: 'muted'}, [t(line.error, line.error_args)])]);
    return questionCard(line, single);
  }
  function questionCard(line, single) {
    const result = line.result || {verified: [], possible: []};
    const card = el('div', {className: 'question'}, [single && !result.duplicate && !result.unreachable ? null : U.addressNode(line.hostname, 34)]);
    const candidates = result.unreachable ? [] : result.verified.concat(result.possible);
    if (result.unreachable) {
      card.appendChild(el('p', {className: 'muted'}, [t('Quasarr could not open it ({reason}).', {reason: {key: result.unreachable, values: result.unreachable_args}})]));
    } else {
      card.appendChild(result.duplicate ? el('strong', {}, [t('Also matches {key}, already in this list', {key: result.duplicate})])
        : single ? el('strong', {}, [t('Quasarr doesn’t recognise {host}', {host: line.hostname})])
        : el('strong', {text: 'Which site is this?'}));
      if (result.named_error) card.appendChild(el('p', {className: 'muted'}, [t(result.named_error, result.named_error_args)]));
      if (single && candidates.length) {
        card.appendChild(el('p', {className: 'muted'}, [t('Is it {ids}?', {ids: candidates.map(c => c.key).join(' / ')})]));
      } else if (result.possible.length) {
        card.appendChild(el('p', {className: 'muted'}, [t('Its name fits {ids}. Neither reader found releases on the page.', {ids: result.possible.map(c => c.key).join(' / ')})]));
      }
    }
    const actions = el('div', {className: 'actions'});
    candidates.forEach(function(candidate) {
      // a site already added would get this address instead of its own: say so on the button
      const replaces = previousFor(candidate.key);
      actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', translate: 'no',
        text: replaces ? uiText('{key} · replaces {host}', {key: candidate.key, host: replaces}) : candidate.key,
        onclick: function() { resolveLine(line, candidate.key); renderPlan(); }}));
    });
    actions.appendChild(el('a', {className: 'btn-secondary', href: '/sources/custom?hostname=' + encodeURIComponent(line.hostname), text: 'Teach Quasarr to read it'}));
    actions.appendChild(el('button', {type: 'button', className: 'link-button', text: 'Discard',
      onclick: function() { line.discarded = true; renderPlan(); }}));
    card.appendChild(actions);
    return card;
  }
  // What is left of an import stays on the page as one row, and survives a reload.
  const PLAN_KEY = 'sites-import-left';
  function renderPlanStrip() {
    const strip = $('plan-strip');
    const plan = state.plan;
    const open = plan && plan.open;
    const left = plan ? planRemaining(plan) : 0;
    strip.hidden = !left || open;
    try {
      if (left) {
        sessionStorage.setItem(PLAN_KEY, JSON.stringify(plan.lines.filter(line => ['new', 'moved', 'check'].includes(line.kind) && !line.done && !line.discarded)
          .slice(0, 100).map(line => (line.key && line.kind !== 'check' ? line.key.toUpperCase() + ' = ' : '') + line.hostname)));
      } else if (plan) sessionStorage.removeItem(PLAN_KEY);
    } catch {}
    if (strip.hidden) return;
    const counts = tally(plan);
    const parts = [];
    if (counts.need) {
      const only = plan.lines.find(line => statusOf(line) === 'need');
      parts.push(counts.need === 1 && only ? t('{host} isn’t recognised yet', {host: only.hostname})
        : t(plural(counts.need, '{count} address isn’t recognised yet', '{count} addresses aren’t recognised yet'), {count: counts.need}));
    }
    if (counts.new + counts.moved) parts.push(t('{count} ready to add', {count: counts.new + counts.moved}));
    if (counts.pending) parts.push(t('{count} still being identified', {count: counts.pending}));
    const text = [];
    parts.forEach(function(part, index) { if (index) text.push(' · '); text.push(part); });
    text.push(' · ', t('Review'), el('span', {className: 'row-go', 'aria-hidden': 'true', text: ' ›'}));
    strip.replaceChildren(...text);
    strip.onclick = function() { plan.open = true; renderPlan(); };
  }
  // a reload brings back what was left, closed
  function restorePlan() {
    let lines = [];
    try { lines = JSON.parse(sessionStorage.getItem(PLAN_KEY) || '[]'); sessionStorage.removeItem(PLAN_KEY); } catch {}
    if (Array.isArray(lines) && lines.length) planText(lines.join('\n'), false, undefined, null, true);
  }
  function closePlan() {
    const plan = state.plan;
    // one typed address that was not added is let go, not kept as a leftover to review
    if (plan && plan.lines.length === 1 && !plan.fromLink && !['new', 'moved'].includes(statusOf(plan.lines[0])) ) plan.lines[0].discarded = true;
    if (plan) plan.open = false;
    renderPlan();
    (!$('add-button').hidden ? $('add-button') : $('add-address')).focus();
  }
  $('plan-close').onclick = closePlan;
  $('scrim').onclick = closePlan;
  swipeToClose($('plan'), [$('plan').querySelector('.plan-handle'), $('plan').querySelector('.plan-head')], closePlan, narrow);
  document.addEventListener('keydown', function(event) {
    const plan = state.plan;
    if (!plan || !plan.open) return;
    if (event.key === 'Escape') { closePlan(); return; }
    // on a phone the sheet holds focus until it closes
    if (narrow()) U.trapTab(event, $('plan'));
  });

  $('apply').onclick = async function() {
    const plan = state.plan;
    if (!plan) return;
    const lines = plan.lines.filter(line => ['new', 'moved'].includes(statusOf(line)));
    if (!lines.length) return;
    const done = busyButton($('apply'), 'Applying…');
    const data = await U.api('/api/sites/apply', {sites: lines.map(line => ({key: line.key, hostname: line.hostname}))});
    done();
    const applied = data.applied || [];
    const failed = data.failed || [];
    const find = entry => lines.find(item => item.key.toLowerCase() === entry.key.toLowerCase() && item.hostname === entry.hostname);
    applied.forEach(function(entry) {
      const line = find(entry);
      if (line) line.done = true;
    });
    failed.forEach(function(entry) {
      const line = find(entry);
      if (line) { line.kind = 'failed'; line.error = entry.error; line.error_args = entry.error_args; }
    });
    if (!applied.length && !failed.length) {
      showNote('error', data.error || 'Nothing was applied.', data.error_args);
      renderPlan();
      return;
    }
    const notAdded = failed.map(entry => entry.key).filter(Boolean).join(', ');
    if (failed.length) {
      // what was not added stays in the plan, with its reason; the box keeps its text
      plan.shown = 'failed';
      renderPlan();
    } else {
      plan.open = false;
      clearFields();
      renderPlan();
    }
    if (applied.length) {
      applied.forEach(entry => { delete state.verify[entry.key]; });
      await load();
      toast(plural(applied.length, 'Saved {count} site', 'Saved {count} sites'), {count: applied.length}, applied);
      verifyKeys(applied.filter(entry => entry.hostname).map(entry => entry.key));
    }
    // a board reload clears the notes, so this one is shown last
    if (failed.length) showNote('error', 'Not added: {keys}', {keys: notAdded});
  };

  // --- toast, with undo when something can be undone: the shared Groups toast ------------
  function toast(message, values, applied) {
    Groups.toast(message, values, applied ? async function() {
      applied.forEach(function(entry) { delete state.verify[entry.key]; delete state.runs[entry.key]; });
      // newest first, so a key listed twice ends at its original address
      const data = await U.api('/api/sites/apply', {sites: applied.slice().reverse().map(entry => (entry.previous ? {key: entry.key, hostname: entry.previous, restore: true} : {key: entry.key, hostname: ''}))});
      const failed = data.failed && data.failed.length ? data.failed : (data.success || data.applied ? [] : applied);
      await load();
      // an undone first import leaves the empty page: focus goes to its field
      if ($('add-button').hidden) $('add-address').focus();
      if (failed.length) showNote('error', 'Could not undo: {keys}', {keys: failed.map(entry => entry.key).filter(Boolean).join(', ') || applied.map(entry => entry.key).join(', ')});
    } : null, {focus: Boolean(applied), onHide: hideToastFocus});
  }
  // focus leaves with the toast: back to the add box, or the phone bar on a phone
  function hideToastFocus() {
    if (state.plan && state.plan.open) {
      // behind the open plan sheet the phone bar is inert: the plan is where focus belongs
      const control = $('plan').querySelector('button:not([disabled]), a[href], input:not([disabled])');
      if (control) { control.focus({preventScroll: true}); return; }
    }
    const target = !$('add-button').hidden ? $('add-button') : $('add-address');
    target.focus({preventScroll: true});
  }

  // the language layer skips textareas, so their examples are translated here, again on every language change
  function syncHints() { document.querySelectorAll('[data-ph]').forEach(node => { node.placeholder = uiText(node.getAttribute('data-ph')); }); }
  new MutationObserver(syncHints).observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
  syncHints();
  // the facets are sorted by their shown names, which change with the language
  new MutationObserver(function() { if (state.loaded) U.keepFocus(function() { renderFacets(facetOptions()); }); }).observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
  if (window.ResizeObserver) {
    new ResizeObserver(function() {
      applySheetMode();
      if (!narrow()) {
        // the phone sheets make the page inert; from 600px they are gone and the plan is a plain panel
        if (modalPlan) { modalPlan = false; U.setBackgroundInert($('plan'), false); }
      } else if (state.plan && state.plan.open && !modalPlan) renderPlan();
    }).observe($('sites'));
  }

  // --- login deep link ---------------------------------------------------------
  function revealLogin() {
    const match = location.hash.match(/^#login-(.+)$/);
    if (!match) return;
    const card = $('need-' + decodeURIComponent(match[1]).toUpperCase());
    const field = card && card.querySelector('input');
    if (!field) return;
    card.scrollIntoView({block: 'nearest'});
    field.focus();
  }
  window.addEventListener('hashchange', revealLogin);

  // --- /sites?add opens the Add sheet; ?add=text prefills it without sending it ----------
  function openAddFromUrl() {
    const params = new URLSearchParams(location.search);
    if (!params.has('add')) return;
    const text = params.get('add');
    params.delete('add');
    const query = params.toString();
    history.replaceState(history.state, '', location.pathname + (query ? '?' + query : '') + location.hash);
    // the text goes where it fits: a link, several lines or one address
    const name = isLink(text) || text.includes('\n') ? 'list' : 'address';
    if (inline()) { showSegment(name); focusSegment(); } else openSheet(name);
    if (text) { $(FIELDS[name]).value = text; $(FIELDS[name]).dispatchEvent(new Event('input')); }
  }

  // --- onboarding --------------------------------------------------------------
  if (config.onboarding) {
    $('finish').onclick = function() {
      const button = $('finish');
      const done = busyButton(button, 'Starting…');
      U.api('/api/sites/finish-setup', {}).then(function(data) {
        if (!data.success) { done(); showModal('Error', uiText(data.error, data.error_args)); return; }
        setMessage(button, 'Quasarr is starting…');
        (function wait(attempt) {
          setTimeout(function() {
            fetch('/', {method: 'HEAD', cache: 'no-store'}).then(function(response) {
              if (response.ok) window.location.href = '/'; else wait(attempt + 1);
            }).catch(function() { wait(attempt + 1); });
          }, attempt ? 1000 : 2500);
        })(0);
      });
    };
  }

  U.resumeRemoval();
  load().then(function(loaded) {
    if (!loaded) return;
    restorePlan();
    revealLogin();
    openAddFromUrl();
  });
})();
