(function() {
  'use strict';
  var config = JSON.parse(document.getElementById('sites-config').textContent);
  var state = {sites: [], catalog: []};
  var windows = /Windows/.test(navigator.userAgent);


  function $(id) { return document.getElementById(id); }
  function el(tag, props, children) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function(key) {
      var value = props[key];
      if (key === 'text') node.textContent = value;
      else if (key === 'className') node.className = value;
      else if (key.slice(0, 2) === 'on') node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value);
    });
    (children || []).forEach(function(child) {
      if (child) node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
    });
    return node;
  }
  function note(target, kind, parts) {
    var box = el('div', {className: 'note ' + kind, role: kind === 'error' ? 'alert' : 'status'},
      Array.isArray(parts) ? parts : [parts]);
    target.appendChild(box);
    return box;
  }
  function api(path, body, method) {
    return quasarrApiFetch(path, {
      method: method || (body === undefined ? 'GET' : 'POST'),
      headers: {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function(response) {
      return response.json().catch(function() { return {success: false, error: 'Quasarr answered with HTTP ' + response.status}; });
    }).catch(function() { return {success: false, error: 'Quasarr did not answer'}; });
  }
  function chips(about, extra, configured) {
    var list = el('div', {className: 'chips'});
    if (about.language) {
      var language = el('span', {className: 'chip'});
      // Windows draws no flag emoji; the SVGs are Quasarr's own constants
      var flag = windows && document.getElementById('flag-' + about.lang);
      if (flag) flag = flag.content.firstElementChild.cloneNode(true);
      language.appendChild(flag || document.createTextNode(about.flag ? about.flag + ' ' : ''));
      language.appendChild(document.createTextNode((flag ? ' ' : '') + about.language));
      list.appendChild(language);
    }
    (about.kinds || []).forEach(function(kind) { list.appendChild(el('span', {className: 'chip', text: kind})); });
    if (!configured && about.invite_only) list.appendChild(el('span', {className: 'chip warn', text: 'Invite only'}));
    if (!configured && about.needs_login) list.appendChild(el('span', {className: 'chip warn', text: 'Needs your login'}));
    else if (!configured && about.needs_account) list.appendChild(el('span', {className: 'chip warn', text: 'Needs an account'}));
    if (!configured && about.needs_flaresolverr) list.appendChild(el('span', {className: 'chip warn', text: 'Needs FlareSolverr'}));
    (extra || []).forEach(function(text) { list.appendChild(el('span', {className: 'chip', text: text})); });
    return list;
  }
  function setupLink(hostname) {
    return '/sources/custom?hostname=' + encodeURIComponent(hostname);
  }

  // --- your sites ----------------------------------------------------------
  let loadRevision = 0;
  async function load() {
    const revision = ++loadRevision;
    const data = await api('/api/sites');
    if (revision !== loadRevision) return false;
    const feedback = $('site-feedback');
    feedback.replaceChildren();
    if (!data.success) {
      note(feedback, 'error', [uiMessage('Could not load sites.'), ' ',
        el('button', {className: 'link-button', type: 'button', text: 'Try Again', onclick: load})]);
      return false;
    }
    showSiteIssues(data.issue_count);
    state.sites = data.sites;
    state.catalog = data.catalog;
    renderSites();
    renderCatalog();
    return true;
  }
  function filterSites() {
    const query = $('site-filter').value.trim().toLowerCase();
    let found = 0;
    state.sites.forEach((site, i) => {
      const row = $('site-list').children[i];
      row.hidden = ![site.name, site.key, site.hostname].join(' ').toLowerCase().includes(query);
      if (!row.hidden) found++;
    });
    $('no-sites-found').hidden = !query || found > 0;
    $('site-count').textContent = query ? found + ' / ' + state.sites.length : String(found);
  }
  $('site-filter').oninput = filterSites;

  function showAddPanel(open) {
    $('add-toggle').setAttribute('aria-expanded', String(open));
    $('add-panel').hidden = !open;
    setMessage($('add-toggle').querySelector('span'), open ? 'Close' : 'Add sites');
  }
  $('add-toggle').onclick = () => {
    showAddPanel($('add-panel').hidden);
    if (!$('add-panel').hidden) $('add-input').focus();
  };
  function renderSites() {
    const hasSites = state.sites.length > 0;
    const first = $('add-toggle').hidden;
    $('configured-sites').hidden = !hasSites;
    $('add-toggle').hidden = !hasSites;
    if (first || !hasSites) showAddPanel(!hasSites || !!$('check-results').childElementCount);
    if (!hasSites) $('site-filter').value = '';
    // Keep sites needing attention above healthy sites, preserving order within each group.
    state.sites.sort((a, b) => Number(a.state === 'ok') - Number(b.state === 'ok'));
    renderSiteRequirements(document.getElementById('site-requirements'), state.sites, config.onboarding);
    $('site-list').replaceChildren(...state.sites.map(siteRow));
    filterSites();
    if (config.onboarding) {
      $('finish').hidden = false;
      $('finish').disabled = !hasSites;
    }
  }

  function siteRow(site) {
    const row = el('li', {className: 'site', id: 'site-' + site.key});
    const builtin = site.kind === 'builtin';
    const title = el('div', {className: 'site-identity'}, [
      el('strong', {className: 'site-title', text: builtin ? site.hostname : site.name, translate: 'no'}),
      el('span', {className: 'site-host', text: builtin ? site.key : site.hostname, translate: 'no'})
    ]);
    const main = el('div', {className: 'site-main'}, [title, chips(site, builtin ? [] : ['Set up by you'], true)]);
    const status = el('div', {className: 'site-status ' + site.state}, [
      el('span', {className: 'dot ' + site.state, 'aria-hidden': 'true'}),
      site.state === 'error' ? el('span', {translate: 'no', text: site.status}) : uiMessage(site.status)
    ]);
    const actions = el('div', {className: 'site-actions'});
    const summary = el('summary', {}, [uiMessage('Manage'), el('span', {className: 'sr-only', translate: 'no', text: site.hostname})]);
    const manage = el('details', {className: 'site-options'}, [summary, actions]);
    row.append(main, status, manage);
    if (site.modified) {
      main.querySelector('.chips').append(uiMessage('Changed by you'));
      manage.append(el('p', {className: 'hint', text: 'Issues about a changed site are not supported. Reset it before you report a problem.'}));
    }
    function action(text, handler, className = 'btn-secondary') {
      actions.append(el('button', {type: 'button', className, text, onclick: event => handler(event.currentTarget)}));
    }
    if (builtin) {
      if (site.needs_login) {
        action(site.login_user ? 'Login' : 'Log in', () => loginForm(row, site));
        if (site.missing.includes('Login')) {
          status.append(el('button', {type: 'button', className: 'link-button', text: 'Log in', onclick: () => loginForm(row, site)}));
        }
      }
      action('Address', () => addressForm(row, site));
    } else {
      action('Share', button => share(site, button));
    }
    const edit = (builtin ? '/sites/edit/' : '/sources/custom/') + encodeURIComponent(site.key.toLowerCase());
    actions.append(el('a', {className: 'edit-template', href: edit, text: 'Edit template'}));
    if (site.modified) action('Reset', button => resetTemplate(site, button));
    if (!site.modified) action('Remove', () => remove(site), 'remove-site');
    return row;
  }

  function revealLogin() {
    const index = state.sites.findIndex(site => site.needs_login && '#login-' + encodeURIComponent(site.key) === location.hash);
    if (index < 0) return;
    $('site-filter').value = '';
    filterSites();
    const row = $('site-list').children[index];
    loginForm(row, state.sites[index]);
  }
  // On mobile the keyboard can shrink the visible area after focus has moved.
  function revealField() {
    const field = document.activeElement;
    if (!field?.matches('.sites input:not([type=checkbox]), .sites textarea')) return;
    const viewport = window.visualViewport;
    const top = viewport?.offsetTop || 0;
    const height = viewport?.height || window.innerHeight;
    const rect = field.getBoundingClientRect();
    if (rect.top < top + 12 || rect.bottom > top + height - 12) {
      window.scrollBy(0, rect.top - top - Math.max(12, (height - rect.height) / 2));
    }
  }
  document.addEventListener('focusin', () => requestAnimationFrame(revealField));
  window.visualViewport?.addEventListener('resize', revealField);
  window.addEventListener('hashchange', revealLogin);
  $('site-requirements').addEventListener('click', event => {
    const link = event.target.closest('a');
    if (link?.hash === location.hash && location.hash.startsWith('#login-')) revealLogin();
  });
  function resetTemplate(site, button) {
    if (!confirm(uiText('Reset {name} to the shipped version? Your changes to its template are deleted.', {name: site.name}))) return;
    var done = busyButton(button, 'Resetting…');
    api('/api/sites/' + encodeURIComponent(site.key.toLowerCase()) + '/template', undefined, 'DELETE').then(function(data) {
      done();
      if (data.success) load(); else showModal('Error', data.error);
    });
  }
  function closeForms(row) { row.querySelectorAll('.inline-form').forEach(function(form) { form.remove(); }); }
  function loginForm(row, site) {
    closeForms(row);
    var user = el('input', {type: 'text', autocomplete: 'username', placeholder: 'Username', 'aria-label': site.name + ' username'});
    user.value = site.login_user || '';
    var password = el('input', {type: 'password', autocomplete: 'current-password', placeholder: 'Password', 'aria-label': site.name + ' password'});
    var save = el('button', {type: 'submit', className: 'btn-primary', text: 'Save login'});
    var message = el('div', {className: 'form-note', 'aria-live': 'polite'});
    const cancel = el('button', {type: 'button', className: 'btn-secondary', text: 'Cancel', onclick: () => form.remove()});
    var form = el('form', {className: 'inline-form'}, [user, password, save, cancel, message]);
    form.onsubmit = function(event) {
      event.preventDefault();
      message.textContent = '';
      var done = busyButton(save, 'Checking…');
      api('/api/hostnames/check-credentials/' + encodeURIComponent(site.key.toLowerCase()),
        {user: user.value.trim(), password: password.value}).then(function(data) {
        done();
        if (data.success) { load(); }
        else { message.textContent = data.message || data.error || 'The login did not work.'; }
      });
    };
    row.appendChild(form);
    (user.value ? password : user).focus();
  }
  function addressForm(row, site) {
    closeForms(row);
    var input = el('input', {type: 'text', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', 'aria-label': site.name + ' address'});
    input.value = site.hostname;
    var save = el('button', {type: 'submit', className: 'btn-primary', text: 'Save'});
    var cancel = el('button', {type: 'button', className: 'btn-secondary', text: 'Cancel', onclick: function() { form.remove(); }});
    var message = el('div', {className: 'form-note', 'aria-live': 'polite'});
    var form = el('form', {className: 'inline-form'}, [input, save, cancel, message]);
    form.onsubmit = function(event) {
      event.preventDefault();
      var done = busyButton(save, 'Saving…');
      api('/api/sites/' + encodeURIComponent(site.key.toLowerCase()), {hostname: input.value}, 'PUT').then(function(data) {
        done();
        if (data.success) load(); else message.textContent = data.error;
      });
    };
    row.appendChild(form);
    input.focus();
    input.select();
  }
  function remove(site) {
    var question = site.kind === 'custom'
      ? uiText('Remove {name}? Its setup is deleted. Releases already sent to your apps still download.', {name: site.name})
      : uiText('Remove {name}? Releases already sent to your apps still download.', {name: site.name + ' (' + site.hostname + ')'});
    if (!confirm(question)) return;
    api('/api/sites/' + encodeURIComponent(site.key.toLowerCase()), undefined, 'DELETE').then(function(data) {
      if (data.success) load(); else showModal('Error', data.error);
    });
  }
  function share(site, button) {
    var done = busyButton(button, 'Checking…');
    api('/api/custom-sources/' + encodeURIComponent(site.key.toLowerCase()) + '/export').then(function(data) {
      done();
      showModal('Share as a template', '').classList.add('share-modal');
      var content = document.getElementById('global-modal-content');
      content.textContent = '';
      if (data.success) {
        content.append(uiMessage('This template leaves out your site address. To use it elsewhere, open the editor, choose “Import a template someone shared” and paste the text below.'));
        const source = el('pre', {text: data.module, tabIndex: 0});
        const feedback = el('p', {role: 'status'});
        content.append(source, feedback);
        const copy = el('button', {type: 'button', className: 'btn-primary', text: navigator.clipboard ? 'Copy' : 'Select template'});
        copy.onclick = async function() {
          if (!navigator.clipboard) {
            source.focus();
            window.getSelection().selectAllChildren(source);
            setMessage(feedback, 'Template selected. Use your browser’s Copy command.');
            return;
          }
          try {
            await navigator.clipboard.writeText(data.module);
            setMessage(feedback, 'Copied');
          } catch {
            setMessage(feedback, 'Copy failed. Please copy manually.');
          }
        };
        var buttons = document.getElementById('global-modal-buttons');
        buttons.insertBefore(copy, buttons.firstChild);
      } else {
        content.appendChild(el('p', {text: 'Sharing needs a working feed and search. Quasarr found:'}));
        content.appendChild(el('ul', {}, (data.problems || [data.error || 'The check failed.']).map(function(problem) {
          return el('li', {}, [uiMessage(problem)]);
        })));
      }
    });
  }

  // --- checking pasted hostnames --------------------------------------------
  function check(text) {
    var results = $('check-results');
    results.textContent = '';
    if (!text.trim()) { note(results, 'error', 'Paste at least one hostname.'); $('add-input').focus(); return; }
    var done = busyButton($('add-check'), 'Checking…');
    var waiting = note(results, 'busy', 'Quasarr opens each site and tries the built-in sites whose name fits it. This takes a few seconds, up to a minute for slow sites.');
    api('/api/sites/check', {hostnames: text}).then(function(data) {
      done();
      waiting.remove();
      if (!data.success) { note(results, 'error', data.error); return; }
      renderResults(data.results);
    });
  }
  function choiceFor(result) {
    if (result.named) return {key: result.named, sure: true};
    if (result.verified.length) return {key: result.verified[0].key, sure: true};
    // a template that fits the name but cannot read the page is no match
    return null;
  }
  function renderResults(results) {
    var target = $('check-results');
    var addable = [];
    var counts = {match: 0, unsure: 0, setup: 0, skipped: 0};
    var list = el('ul', {className: 'check-list'});
    results.forEach(function(result) {
      var item = el('li', {className: 'check-item'});
      var main = el('div', {className: 'site-main'}, [el('code', {className: 'site-title', text: result.hostname})]);
      var actions = el('div', {className: 'check-actions'});
      var dot = 'dot';
      var text = [];
      if (result.blocked) {
        dot += ' error'; text.push(result.blocked.charAt(0).toUpperCase() + result.blocked.slice(1) + '.'); counts.skipped++;
      } else if (result.added_as) {
        dot += ' ok'; text.push(uiMessage('Already added as {id}.', {id: result.added_as})); counts.skipped++;
      } else {
        var options = result.verified.concat(result.possible);
        var choice = choiceFor(result);
        if (result.named_error) text.push(result.named_error + '. ');
        if (choice) {
          var picked = options.filter(function(option) { return option.key === choice.key; })[0] || {key: choice.key};
          dot += choice.sure ? ' ok' : ' warn';
          counts[choice.sure ? 'match' : 'unsure']++;
          text.push(picked.rows
            ? uiMessage('Template {id} matched. Releases found: {count}.', {id: picked.key, count: picked.rows})
            : result.named ? uiMessage('Your list names it {id}.', {id: result.named})
            : uiMessage('The {id} template fits its name, but Quasarr could not confirm it from the page.', {id: picked.key}));
          var select = el('select', {'aria-label': 'Built-in site for ' + result.hostname});
          options.forEach(function(option) { select.appendChild(el('option', {value: option.key, text: option.key})); });
          if (!options.length) select.appendChild(el('option', {value: picked.key, text: picked.key}));
          select.value = picked.key;
          var include = el('input', {type: 'checkbox', 'aria-label': 'Add ' + result.hostname});
          // a fit by name alone is weak evidence, so only a confirmed match starts selected
          include.checked = choice.sure;
          actions.appendChild(el('label', {className: 'check'}, [include, ' Add as ']));
          actions.appendChild(select);
          actions.appendChild(el('button', {type: 'button', className: 'link-button', text: 'or set it up yourself',
            onclick: function() { window.location.href = setupLink(result.hostname); }}));
          addable.push({hostname: result.hostname, select: select, include: include, item: item});
          main.appendChild(chips(picked));
        } else {
          dot += ' warn'; counts.setup++;
          var fits = result.possible.map(function(option) { return option.key; });
          text.push(result.unreachable
            ? 'Quasarr could not open it (' + result.unreachable + ').'
            : 'No built-in site reads this page' + (fits.length
              ? ': its name fits ' + fits.join(' or ') + ', but ' +
                (fits.length === 1 ? 'that template found no releases on it.' : 'none of them found releases on it.')
              : '.'));
          // a site Quasarr cannot open cannot be set up either; its address needs checking first
          actions.appendChild(el('button', {type: 'button', className: result.unreachable ? 'btn-secondary' : 'btn-primary',
            text: 'Set it up yourself',
            onclick: function() { window.location.href = setupLink(result.hostname); }}));
          if (result.possible.length) {
            // the name rule alone is weak evidence, so nothing is preselected
            var chooser = el('select', {'aria-label': 'Built-in site for ' + result.hostname});
            chooser.appendChild(el('option', {value: '', text: 'Add as a built-in site anyway…'}));
            result.possible.forEach(function(option) { chooser.appendChild(el('option', {value: option.key, text: option.key})); });
            var box = el('input', {type: 'checkbox', hidden: 'hidden'});
            chooser.onchange = function() { box.checked = !!chooser.value; };
            actions.appendChild(chooser);
            addable.push({hostname: result.hostname, select: chooser, include: box, item: item});
          }
        }
      }
      main.appendChild(el('div', {className: 'site-status'}, text));
      item.appendChild(el('span', {className: dot, 'aria-hidden': 'true'}));
      item.appendChild(main);
      item.appendChild(actions);
      list.appendChild(item);
    });
    var parts = [];
    function addCount(key, count) {
      if (!count) return;
      if (parts.length) parts.push(' · ');
      parts.push(uiMessage(key, {count: count}));
    }
    addCount('Matched: {count}', counts.match);
    addCount('Confirm: {count}', counts.unsure);
    addCount('Manual setup: {count}', counts.setup);
    addCount('Skipped: {count}', counts.skipped);
    target.appendChild(el('p', {className: 'summary-line'}, parts.length ? parts : ['Nothing to add']));
    target.appendChild(list);
    if (addable.length) {
      var addAll = el('button', {type: 'button', className: 'btn-primary', text: 'Add selected sites'});
      addAll.onclick = function() { addSelected(addable, addAll); };
      // shown only once something is chosen, so it never competes with setting a site up
      var refresh = function() {
        addAll.hidden = !addable.some(function(entry) { return entry.include.checked && entry.select.value; });
      };
      addable.forEach(function(entry) {
        entry.select.addEventListener('change', refresh);
        entry.include.addEventListener('change', refresh);
      });
      refresh();
      target.appendChild(el('div', {className: 'sites-row'}, [addAll]));
    }
    if (counts.setup) {
      note(target, 'warn', [
        el('strong', {text: 'Set it up yourself: '}),
        'Check the releases, search results and download links before saving. Custom sites must work without signing in.'
      ]);
    }
  }
  function addSelected(addable, button) {
    var chosen = addable.filter(function(entry) { return entry.include.checked && entry.select.value; });
    if (!chosen.length) return;
    var done = busyButton(button, 'Adding…');
    Promise.all(chosen.map(function(entry) {
      return api('/api/sites/' + encodeURIComponent(entry.select.value.toLowerCase()), {hostname: entry.hostname}, 'PUT')
        .then(function(data) { return {entry: entry, data: data}; });
    })).then(function(outcomes) {
      done();
      var failed = outcomes.filter(function(outcome) { return !outcome.data.success; });
      outcomes.forEach(function(outcome) {
        var status = outcome.entry.item.querySelector('.site-status');
        if (outcome.data.success) {
          outcome.entry.item.querySelector('.check-actions').textContent = '';
          outcome.entry.item.querySelector('.check-actions').hidden = true;
          status.replaceChildren(uiMessage('Added as {id}.', {id: outcome.entry.select.value}));
        } else {
          status.textContent = 'Not added: ' + outcome.data.error + '.';
        }
      });
      if (failed.length) {
        for (const outcome of outcomes) {
          if (outcome.data.success) outcome.entry.include.checked = false;
        }
        load();
        return;
      }
      button.remove();
      $('add-input').value = '';
      load().then(loaded => {
        if (!loaded) return;
        $('site-filter').value = '';
        filterSites();
        showAddPanel(false);
        $('check-results').replaceChildren();
        const feedback = $('site-feedback');
        note(feedback, 'ok', [uiMessage('Sites added: {count}', {count: outcomes.length})]);
        const target = $('site-requirements').hidden ? feedback : $('site-requirements');
        target.tabIndex = -1;
        target.focus();
        target.scrollIntoView({block: 'nearest'});
      });
    });
  }

  $('add-check').onclick = function() { check($('add-input').value); };
  $('add-input').addEventListener('keydown', function(event) {
    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); check($('add-input').value); }
  });
  $('import-toggle').onclick = function() {
    var box = $('import-box');
    box.hidden = !box.hidden;
    $('import-toggle').setAttribute('aria-expanded', String(!box.hidden));
    if (!box.hidden) $('import-url').focus();
  };
  $('import-url').value = config.import_url;
  $('import-load').onclick = function() {
    var results = $('check-results');
    results.textContent = '';
    var done = busyButton($('import-load'), 'Loading…');
    api('/api/hostnames/import-url', {url: $('import-url').value.trim()}).then(function(data) {
      done();
      if (!data.success) { note(results, 'error', data.error); return; }
      var lines = Object.keys(data.hostnames).map(function(key) { return key + ' = ' + data.hostnames[key]; });
      $('add-input').value = lines.join('\n');
      check($('add-input').value);
    });
  };

  // --- catalog --------------------------------------------------------------
  function renderCatalog() {
    var grid = $('catalog');
    grid.textContent = '';
    state.catalog.forEach(function(entry) {
      grid.appendChild(el('div', {className: 'catalog-item' + (entry.added ? ' added' : '')}, [
        el('div', {className: 'site-title'}, [entry.key, entry.added ? uiMessage('Added') : null]),
        chips(entry)
      ]));
    });
  }

  // --- onboarding ------------------------------------------------------------
  $('finish').onclick = function() {
    var button = $('finish');
    var done = busyButton(button, 'Starting…');
    api('/api/sites/finish-setup', {}).then(function(data) {
      if (!data.success) { done(); showModal('Error', data.error); return; }
      button.textContent = 'Quasarr is starting…';
      (function wait(attempt) {
        setTimeout(function() {
          fetch('/', {method: 'HEAD', cache: 'no-store'}).then(function(response) {
            if (response.ok) window.location.href = '/'; else wait(attempt + 1);
          }).catch(function() { wait(attempt + 1); });
        }, attempt ? 1000 : 2500);
      })(0);
    });
  };

  load().then(revealLogin);
})();
