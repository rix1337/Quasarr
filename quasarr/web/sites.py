from quasarr.providers.html_images import FLAG_SVGS
from quasarr.providers.html_templates import render_form
from quasarr.web.layout import json_for_script


def render_sites(config):
    onboarding = config["onboarding"]
    title = "Add your sites" if onboarding else "Sites"
    body = (
        '<script type="application/json" id="sites-config">'
        + json_for_script(config)
        + "</script>"
        + "".join(
            f'<template id="flag-{code}"><span class="flag">{svg}</span></template>'
            for code, svg in FLAG_SVGS.items()
        )
        + _PAGE_HTML.format(back="" if onboarding else _BACK_BUTTON)
    )
    return render_form(
        title,
        body,
        '<link rel="stylesheet" href="/static/sites.css"><script src="/static/sites.js"></script>',
    )


_BACK_BUTTON = '<a href="/">Back</a>'

_PAGE_HTML = """
<div class="sites" id="sites">
  <section class="sites-card" aria-labelledby="add-title">
    <div class="section-tools"><h3 id="add-title">Add sites</h3>
      <a href="/sources/custom">Create or import a template</a>
    </div>
    <p class="sites-lead">Paste the addresses of the sites you use, one per line. Quasarr checks which of them it
      already knows. Lines such as <code>xy = example.org</code> from community lists work too.</p>
    <label for="add-input" class="visually-hidden">Hostnames</label>
    <textarea id="add-input" rows="3" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off"
      placeholder="example.org"></textarea>
    <div class="sites-row">
      <button type="button" class="btn-primary" id="add-check">Check</button>
      <button type="button" class="link-button" id="import-toggle" aria-expanded="false">or load a list from a URL</button>
    </div>
    <div id="import-box" hidden>
      <label for="import-url">Address of a hostname list</label>
      <div class="sites-row">
        <input id="import-url" type="url" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://…">
        <button type="button" class="btn-secondary" id="import-load">Load</button>
      </div>
    </div>
    <div id="check-results" aria-live="polite"></div>
  </section>

  <section class="sites-card" aria-labelledby="mine-title">
    <div class="section-tools"><h3 id="mine-title">Your sites</h3>
      <input type="search" id="site-filter" aria-label="Filter sites" placeholder="Filter sites" hidden>
    </div>
    <p id="no-sites-found" hidden>No matching sites</p>
    <div id="attention" aria-live="polite"></div>
    <ul class="site-list" id="site-list"></ul>
    <p class="sites-empty" id="sites-empty" hidden>No sites yet. Add one above.</p>
  </section>

  <details class="sites-card" id="catalog-box">
    <summary>All built-in sites</summary>
    <p class="hint">Quasarr ships support for these sites. Each needs its address, which Quasarr does not provide.</p>
    <div class="catalog" id="catalog"></div>
  </details>



  <div class="sites-footer">
    {back}
    <button type="button" class="btn-primary" id="finish" hidden disabled>Continue</button>
  </div>
</div>
"""
