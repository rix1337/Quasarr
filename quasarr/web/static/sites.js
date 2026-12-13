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
  function busy(button, text) {
    var original = button.textContent;
    button.disabled = true;
    button.textContent = text;
    return function() { button.disabled = false; button.textContent = original; };
  }
  function chips(about, extra, configured) {
    var list = el('div', {className: 'chips'});
    if (about.language) {
      var language = el('span', {className: 'chip'});
      // Windows draws no flag emoji; the SVGs are Quasarr's own constants
      var flag = windows && config.flags[about.lang] ? el('span', {className: 'flag'}) : null;
      if (flag) flag.innerHTML = config.flags[about.lang];
      language.appendChild(flag || document.createTextNode(about.flag ? about.flag + ' ' : ''));
      language.appendChild(document.createTextNode((flag ? ' ' : '') + about.language));
      list.appendChild(language);
    }
    (about.kinds || []).forEach(function(kind) { list.appendChild(el('span', {className: 'chip', text: kind})); });
    if (!configured && about.invite_only) list.appendChild(el('span', {className: 'chip warn', text: 'Invite only'}));
    if (configured) { /* the status line says what is missing */ }
    else if (about.needs_login) list.appendChild(el('span', {className: 'chip warn', text: 'Needs your login'}));
    else if (about.needs_account) list.appendChild(el('span', {className: 'chip warn', text: 'Needs an account'}));
    if (!configured && about.needs_flaresolverr) list.appendChild(el('span', {className: 'chip warn', text: 'Needs FlareSolverr'}));
    (extra || []).forEach(function(text) { list.appendChild(el('span', {className: 'chip', text: text})); });
    return list;
  }
  function setupLink(hostname) {
    return '/sources/custom?hostname=' + encodeURIComponent(hostname);
  }

  // --- your sites ----------------------------------------------------------
  function load() {
    return api('/api/sites').then(function(data) {
      if (!data.success) return;
      state.sites = data.sites;
      state.catalog = data.catalog;
      renderSites();
      renderCatalog();
    });
  }
  function filterSites() {
    var query = $('site-filter').value.trim().toLowerCase();
    var found = 0;
    state.sites.forEach(function(site, i) {
      var matches = [site.name, site.key, site.hostname].join(' ').toLowerCase().includes(query);
      $('site-list').children[i].hidden = !matches;
      if (matches) found++;
    });
    $('no-sites-found').hidden = !query || found > 0;
  }
  $('site-filter').oninput = filterSites;
  function renderSites() {
    var list = $('site-list');
    list.textContent = '';
    $('sites-empty').hidden = state.sites.length > 0;
    var attention = state.sites.filter(function(site) { return site.state !== 'ok'; });
    $('attention').textContent = '';
    if (attention.length) {
      note($('attention'), 'warn', [uiMessage('Sites needing attention: {count}', {count: attention.length})]);
    }
    state.sites.forEach(function(site) { list.appendChild(siteRow(site)); });
    $('site-filter').hidden = !state.sites.length;
    if (!state.sites.length) $('site-filter').value = '';
    filterSites();
    var finish = $('finish');
    if (config.onboarding) {
      finish.hidden = false;
      finish.disabled = !state.sites.length;
    }
  }
  function siteRow(site) {
    var row = el('li', {className: 'site'});
    var actions = el('div', {className: 'site-actions'});
    var title = el('div', {}, [
      el('span', {className: 'site-title', text: site.name}),
      el('code', {className: 'site-host', text: site.hostname})
    ]);
    var main = el('div', {className: 'site-main'}, [
      title,
      el('div', {className: 'site-status ' + site.state, text: site.status}),
      chips(site, site.kind === 'custom' ? ['Set up by you'] : [], true)
    ]);
    if (site.modified) {
      var changed = el('span', {className: 'chip warn', text: 'Changed by you',
        title: 'Issues about a changed site are not supported. Reset it before you report a problem.'});
      main.querySelector('.chips').appendChild(changed);
      main.querySelector('.site-status').textContent = site.status + '. Changed by you: issues about it are not supported.';
    }
    row.appendChild(el('span', {className: 'dot ' + site.state, 'aria-hidden': 'true'}));
    row.appendChild(main);
    row.appendChild(actions);
    if (site.kind === 'builtin') {
      if (site.needs_login) {
        actions.appendChild(el('button', {type: 'button', className: site.login_user ? 'btn-secondary' : 'btn-primary',
          text: site.login_user ? 'Login' : 'Log in', onclick: function() { loginForm(row, site); }}));
      }
      actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', text: 'Address',
        onclick: function() { addressForm(row, site); }}));
      actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', text: 'Edit',
        title: 'Change its template, for when the site changed and an update is not out yet. ' +
          'Issues about a changed site are not supported.',
        onclick: function() { window.location.href = '/sites/edit/' + encodeURIComponent(site.key.toLowerCase()); }}));
      if (site.modified) {
        actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', text: 'Reset',
          onclick: function(event) { resetTemplate(site, event.currentTarget); }}));
      }
    } else {
      actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', text: 'Edit',
        onclick: function() { window.location.href = '/sources/custom/' + encodeURIComponent(site.key.toLowerCase()); }}));
      actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', text: 'Share',
        onclick: function(event) { share(site, event.currentTarget); }}));
    }
    // a changed built-in site is reset to the shipped version, not removed
    if (!site.modified) {
      actions.appendChild(el('button', {type: 'button', className: 'btn-secondary', text: 'Remove',
        onclick: function() { remove(site); }}));
    }
    if (site.needs_login && !site.login_user && site.kind === 'builtin') loginForm(row, site);
    return row;
  }
  function resetTemplate(site, button) {
    if (!confirm(uiText('Reset {name} to the shipped version? Your changes to its template are deleted.', {name: site.name}))) return;
    var done = busy(button, 'Resetting…');
    api('/api/sites/' + encodeURIComponent(site.key.toLowerCase()) + '/template', undefined, 'DELETE').then(function(data) {
      done();
      if (data.success) load(); else alert(data.error);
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
    var form = el('form', {className: 'inline-form'}, [user, password, save, message]);
    form.onsubmit = function(event) {
      event.preventDefault();
      message.textContent = '';
      var done = busy(save, 'Checking…');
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
      var done = busy(save, 'Saving…');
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
      if (data.success) load(); else alert(data.error);
    });
  }
  function share(site, button) {
    var done = busy(button, 'Checking…');
    api('/api/custom-sources/' + encodeURIComponent(site.key.toLowerCase()) + '/export').then(function(data) {
      done();
      showModal('Share as a template', '', null);
      document.querySelector('#global-modal-overlay .status-modal').classList.add('share-modal');
      var content = document.getElementById('global-modal-content');
      content.textContent = '';
      if (data.success) {
        content.appendChild(el('p', {text: 'Your site as a template, without its hostname. Others can import it in their own setup under Set it up yourself.'}));
        content.appendChild(el('p', {text: 'If it runs stable for you, please share it with the community: save it as a new file in quasarr/search/sources/templates/, named after a free two-letter key such as xy.py, and open a pull request. Then everyone gets the site built in.'}));
        content.appendChild(el('pre', {text: data.module}));
        var copy = el('button', {type: 'button', className: 'btn-primary', text: 'Copy'});
        copy.onclick = function() { navigator.clipboard.writeText(data.module).then(function() { copy.textContent = 'Copied'; }); };
        var buttons = document.getElementById('global-modal-buttons');
        buttons.insertBefore(copy, buttons.firstChild);
      } else {
        content.appendChild(el('p', {text: 'Sharing needs a working feed and search. Quasarr found:'}));
        content.appendChild(el('ul', {}, (data.problems || [data.error || 'The check failed.']).map(function(problem) {
          return el('li', {text: problem});
        })));
      }
    });
  }

  // --- checking pasted hostnames --------------------------------------------
  function check(text) {
    var results = $('check-results');
    results.textContent = '';
    if (!text.trim()) { note(results, 'error', 'Paste at least one hostname.'); $('add-input').focus(); return; }
    var done = busy($('add-check'), 'Checking…');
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
        'the guided setup opens the site with you, you click where its releases, search and download links are, and ' +
        'every step is tested before you save. A site you set up is yours to maintain. Sites that need a login need ' +
        'Python code instead, contributed as a pull request.'
      ]);
    }
  }
  function addSelected(addable, button) {
    var chosen = addable.filter(function(entry) { return entry.include.checked && entry.select.value; });
    if (!chosen.length) return;
    var done = busy(button, 'Adding…');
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
          status.replaceChildren(uiMessage('Added as {id}.', {id: outcome.entry.select.value}));
        } else {
          status.textContent = 'Not added: ' + outcome.data.error + '.';
        }
      });
      button.remove();
      if (!failed.length) $('add-input').value = '';
      load();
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
    var done = busy($('import-load'), 'Loading…');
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
        el('div', {className: 'site-title', text: entry.key + (entry.added ? ' · added' : '')}),
        chips(entry)
      ]));
    });
  }

  // --- onboarding ------------------------------------------------------------
  $('finish').onclick = function() {
    var button = $('finish');
    var done = busy(button, 'Starting…');
    api('/api/sites/finish-setup', {}).then(function(data) {
      if (!data.success) { done(); alert(data.error); return; }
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

  load();
  $('add-input').focus();
})();
