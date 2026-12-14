"""Sites management and first-run site selection."""

from quasarr.providers.html_images import FLAG_SVGS
from quasarr.providers.html_templates import render_centered_html
from quasarr.web import icon
from quasarr.web.layout import json_for_script


def render_sites(config):
    onboarding = config["onboarding"]
    title = "Add your sites" if onboarding else "Sites"
    flags = "".join(
        f'<template id="flag-{code}"><span class="flag">{svg}</span></template>'
        for code, svg in FLAG_SVGS.items()
    )
    return render_centered_html(f"""
<link rel="stylesheet" href="/static/sites.css">
<script type="application/json" id="sites-config">{json_for_script(config)}</script>
{flags}
<div class="sites" id="sites">
  <div class="sites-heading">
    <h2>{title}</h2>
    <button type="button" class="btn-primary" id="add-toggle" aria-controls="add-panel" aria-expanded="false" hidden>
      {icon("plus")}<span data-ui>Add sites</span>
    </button>
  </div>
  <section class="setup-alert" id="site-requirements" aria-live="polite" hidden></section>
  <div id="site-feedback" role="status"></div>

  <section id="add-panel" aria-labelledby="add-title" hidden>
    <h3 id="add-title">Which sites do you use?</h3>
    <p class="sites-lead">Paste one address per line. Quasarr checks for a matching template before you add anything.</p>
    <label for="add-input" class="sr-only">Hostnames</label>
    <textarea id="add-input" rows="3" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off"
      placeholder="example.invalid"></textarea>
    <div class="sites-row">
      <button type="button" class="btn-primary" id="add-check">Check addresses</button>
      <button type="button" class="link-button" id="import-toggle" aria-controls="import-box" aria-expanded="false">Load a list from a URL</button>
    </div>
    <div id="import-box" hidden>
      <label for="import-url">Address of a hostname list</label>
      <div class="sites-row">
        <input id="import-url" type="url" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://…">
        <button type="button" class="btn-secondary" id="import-load">Load</button>
      </div>
    </div>
    <div id="check-results" aria-live="polite"></div>
    <p class="hint">You can also paste a list in this format <code>XY = example.invalid</code></p>
  </section>

  <section id="configured-sites" aria-labelledby="mine-title" hidden>
    <div class="section-tools">
      <h3 id="mine-title"><span data-ui>Your sites</span><span id="site-count" class="count"></span></h3>
      <input type="search" id="site-filter" aria-label="Filter sites" placeholder="Filter sites">
    </div>
    <p id="no-sites-found" hidden>No matching sites</p>
    <ul class="site-list" id="site-list"></ul>
  </section>
  <div class="sites-footer">
    <button type="button" class="btn-primary" id="finish" hidden disabled>Continue</button>
  </div>
  <section class="site-templates">
    <h3>Templates</h3>
    <a class="template-link" href="/sources/custom">{icon("plus")}<span data-ui>Create or import a template</span></a>
    <details id="catalog-box">
      <summary>All built-in sites</summary>
      <p class="hint">Quasarr ships support for these sites. Each needs its address, which Quasarr does not provide.</p>
      <div class="catalog" id="catalog"></div>
    </details>
    <a class="template-link" href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#adding-sites" rel="noopener noreferrer" target="_blank">
      {icon("external")}<span data-ui>How to add sites</span>
    </a>
  </section>
  {"" if onboarding else '<a href="/">Back</a>'}
</div>
<script src="/static/site-requirements.js"></script>
<script src="/static/sites.js"></script>
""")
