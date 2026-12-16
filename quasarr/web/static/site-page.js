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
    if (board.success) pager(board.sites);
    if (wantsLogin) focusLogin();
    // an Undo by keyboard lands back on the Remove row it came from
    if (refocusRemove) { refocusRemove = false; const row = host.querySelector('.remove-site'); if (row) row.focus(); }
  }

  // Previous and next site in the order of the overview: Needs you, Working, Switched off; by key within each.
  function pager(sites) {
    const rank = site => {
      const verdict = U.assess(site, site.key === key ? verify : undefined);
      return verdict.off ? 2 : verdict.needs ? 0 : 1;
    };
    const order = sites.slice().sort((a, b) => rank(a) - rank(b) || a.key.localeCompare(b.key));
    const index = order.findIndex(site => site.key === key);
    const box = document.getElementById('pager-host');
    box.replaceChildren();
    if (index < 0) return;
    const link = (site, before) => {
      const arrow = el('span', {'aria-hidden': 'true', text: before ? '‹' : '›'});
      const name = el('span', {translate: 'no', text: site.kind === 'custom' ? site.name : site.key});
      return el('a', {className: before ? 'pager-prev' : 'pager-next', rel: before ? 'prev' : 'next', href: U.keyUrl(site),
        title: site.name}, before ? [arrow, ' ', name] : [name, ' ', arrow]);
    };
    const position = uiMessage('{position} of {total}', {position: index + 1, total: order.length});
    position.className = 'pager-pos';
    box.appendChild(el('nav', {className: 'pager', 'aria-label': 'Previous and next site'}, [
      index > 0 ? link(order[index - 1], true) : el('span'),
      position,
      index < order.length - 1 ? link(order[index + 1], false) : el('span')]));
  }

  window.addEventListener('hashchange', function() {
    if (location.hash === '#login') focusLogin();
  });
  load();
})();
