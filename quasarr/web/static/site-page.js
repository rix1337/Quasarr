(function() {
  'use strict';
  const U = window.SitesUI;
  const el = U.el;
  const config = JSON.parse(document.getElementById('sites-config').textContent);
  const key = config.key;
  // a custom badge never reads as a built-in key
  U.setBuiltinKeys(config.builtin_keys || []);
  const path = '/api/sites/' + encodeURIComponent(key.toLowerCase());
  const home = config.onboarding ? '/' : '/sites';
  const host = document.getElementById('detail');
  // back to the board with the filters the user left
  const back = document.querySelector('.crumb-up');
  try { if (back && !config.onboarding) back.href = home + (sessionStorage.getItem('sites-hash') || ''); } catch {}
  let revision = 0;
  // what this page's own reader test found, until something else changes the site
  let verify = null;
  // the opened tab and parts, kept while the page is drawn again
  const ui = {};
  // #login focuses once, on arrival; later reloads leave the cursor alone
  let refocusRemove = U.takeRefocus();
  let wantsLogin = location.hash === '#login';
  function focusLogin() {
    wantsLogin = false;
    U.focusPart(host, 'login', ui);
    history.replaceState(null, '', location.pathname + location.search);
  }

  async function load() {
    const current = ++revision;
    const feedback = document.getElementById('site-feedback');
    const [detail, board] = await Promise.all([U.api(path + '/detail'), U.api('/api/sites?view=list')]);
    if (current !== revision) return;
    feedback.replaceChildren();
    if (!detail.success) {
      feedback.append(el('div', {className: 'note error', role: 'alert'}, [uiMessage('Could not load this site.'), ' ',
        el('button', {className: 'link-button', type: 'button', text: 'Try Again', onclick: load})]));
      return;
    }
    if (board.success) showSiteIssues(board.issue_count);
    U.keepFocus(function() { U.keepInputs(function() {
      U.renderSiteDetail(host, detail, {
        onboarding: config.onboarding,
        ui: ui,
        home: home,
        verify: verify,
        reload: function() { verify = null; load(); },
        // a test that found releases settled the recorded failure: show the new state
        verified: function(_key, data) {
          verify = data.ok ? {state: 'ok', rows: data.rows} : {state: 'failed', error: data.error, error_args: data.error_args};
          load();
        },
      });
    }); });
    if (board.success) showPicker(board.sites);
    if (wantsLogin) focusLogin();
    // an Undo by keyboard lands back on the Remove row it came from
    if (refocusRemove) { refocusRemove = false; const row = host.querySelector('.remove-site'); if (row) row.focus(); }
  }

  // Every site in the order of the overview: Needs you, Working, Switched off; by key within each.
  function showPicker(sites) {
    const verdicts = new Map(sites.map(site => [site, U.assess(site, site.key === key ? verify : undefined)]));
    const rank = site => verdicts.get(site).off ? 2 : verdicts.get(site).needs ? 0 : 1;
    const order = sites.slice().sort((a, b) => rank(a) - rank(b) || a.key.localeCompare(b.key));
    const box = document.getElementById('site-picker');
    // nothing to switch to
    const alone = !order.some(site => site.key !== key);
    box.hidden = alone;
    document.querySelector('.picker-jump').hidden = alone;
    document.getElementById('site-count').textContent = order.length;
    const list = box.querySelector('ol');
    const drawn = list.childElementCount > 0;
    list.replaceChildren(...order.map(function(site) {
      const note = ['Needs you', null, 'Switched off'][rank(site)];
      const name = el('span', {className: 'picker-name'}, [
        el('span', {className: 'picker-site'}, [U.keyBadge(site), site.kind === 'custom'
          ? el('span', {className: 'addr', translate: 'no', text: site.name}) : U.addressNode(site.hostname, 28)]),
        note && el('small', {text: note})]);
      return el('li', {}, [site.key === key ? el('span', {'aria-current': 'true'}, [name])
        : el('a', {href: U.keyUrl(site)}, [name, document.getElementById('picker-next').content.firstElementChild.cloneNode(true)])]);
    }));
    // a long list opens at the current site
    const current = list.querySelector('[aria-current]');
    if (current && !drawn) list.scrollTop = current.offsetTop - list.offsetTop - list.clientHeight / 2;
  }

  window.addEventListener('hashchange', function() {
    if (location.hash === '#login') focusLogin();
  });
  load();
})();
