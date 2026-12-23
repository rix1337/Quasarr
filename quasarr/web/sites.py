"""Sites overview and the page of one site."""

from quasarr.providers.html_images import FLAG_SVGS
from quasarr.providers.html_templates import render_centered_html
from quasarr.search.sources.templates import get_template_keys
from quasarr.web import icon
from quasarr.web.layout import json_for_script
from quasarr.web.picker import picker


def _flags():
    return "".join(
        f'<template id="flag-{code}"><span class="flag">{svg}</span></template>'
        for code, svg in FLAG_SVGS.items()
    )


def render_sites(config):
    onboarding = config["onboarding"]
    title = "Add your sites" if onboarding else "Sites"
    footer = (
        '<div class="sites-footer" id="sites-footer"><button type="button" class="btn-primary" id="finish" disabled>Continue</button>'
        '<span class="muted" id="finish-why" data-ui>Add at least one site</span></div>'
        if onboarding
        else ""
    )
    return render_centered_html(f"""
<link rel="stylesheet" href="/static/sites.css">
<script type="application/json" id="sites-config">{json_for_script(config)}</script>
{_flags()}
<div class="sites groups" id="sites">
    <div class="list-pane" id="list-pane">
      <div class="sites-heading">
        <h2 id="page-title" data-title="{title}">{title}</h2>
        <button type="button" class="btn-primary add-button" id="add-button" hidden aria-haspopup="dialog" aria-expanded="false" aria-controls="add-sheet">{icon("plus")}<span data-ui>Add sites</span></button>
      </div>
      <p class="hero-text" id="hero" hidden data-ui>Quasarr searches the sites you add. Add an address, paste a list, or pick from the supported sites.</p>
      <div id="site-feedback" role="status"></div>
<div id="sites-live" class="sr-only" role="status" aria-live="polite"></div>

      <div class="searchbar" id="searchbar" hidden>
        <input type="search" id="search" class="search-field" placeholder="Search sites" aria-label="Search sites" autocomplete="off" autocapitalize="off" spellcheck="false">
        <div class="filter-wrap" id="filter-wrap" hidden>
          <button type="button" class="btn-secondary filter-button" id="filter-button" aria-haspopup="true" aria-expanded="false" aria-controls="facets"><span data-ui>Filter</span><span class="filter-count" id="filter-count"></span></button>
          <div class="facets" id="facets" role="group" aria-label="Filter sites" hidden></div>
        </div>
      </div>

      <div class="sheet-backdrop" id="sheet-backdrop" data-never-inert hidden></div>
      <section class="add-sheet" id="add-sheet" aria-labelledby="add-title" hidden>
        <div class="sheet-handle" aria-hidden="true"></div>
        <div class="sheet-head"><strong id="add-title" data-ui>Add sites</strong><button type="button" class="link-button" id="add-close" data-ui>Close</button></div>
        <div id="add-main">
          <div class="segments" id="segments" role="tablist" aria-label="How to add sites">
            <button type="button" role="tab" id="tab-address" data-segment="address" aria-controls="seg-address" data-ui>Address</button>
            <button type="button" role="tab" id="tab-list" data-segment="list" aria-controls="seg-list" data-ui>List</button>
          </div>
          <form class="segment" id="seg-address" role="tabpanel" aria-labelledby="tab-address" data-segment="address">
            <div class="key-pick" id="key-pick" hidden><span class="key" id="key-pick-badge" translate="no"></span><button type="button" class="link-button" id="key-pick-clear" data-ui>Change</button></div>
            <label for="add-address" id="add-address-label" data-ui>Address of the site</label>
            <input type="text" id="add-address" class="add-field" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off">
            <p class="example" data-ui>Example: ab.invalid</p>
            <button type="submit" class="btn-primary" id="add-address-go" disabled data-ui>Check address</button>
          </form>
          <form class="segment" id="seg-list" role="tabpanel" aria-labelledby="tab-list" data-segment="list" hidden>
            <label for="add-list" data-ui>One site per line, or a link to a list</label>
            <textarea id="add-list" class="add-field" rows="5" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off" data-ph="AB = ab.invalid"></textarea>
            <p class="example" data-ui>Example: AB = ab.invalid</p>
            <button type="submit" class="btn-primary" id="add-list-go" disabled data-ui>Check list</button>
            <button type="button" class="list-chip" id="list-chip" hidden></button>
          </form>
        </div>
        <div id="add-catalog" hidden>
          <button type="button" class="link-button" id="catalog-back"><span aria-hidden="true">‹</span> <span data-ui>Add sites</span></button>
          <input type="search" id="catalog-search" class="add-field" placeholder="Search supported sites" aria-label="Search supported sites" autocomplete="off" autocapitalize="off" spellcheck="false">
          <div class="group-list" id="catalog-list"></div>
          <p class="example" id="catalog-none" hidden data-ui>No matching sites</p>
        </div>
      </section>

      <button type="button" class="plan-strip" id="plan-strip" hidden></button>
      <section class="plan" id="plan" role="dialog" aria-modal="false" aria-labelledby="plan-title" hidden>
        <div class="plan-handle" aria-hidden="true"></div>
        <header class="plan-head">
          <strong id="plan-title"></strong>
          <button type="button" class="link-button" id="plan-close">Close</button>
        </header>
        <div class="plan-bar" id="plan-bar" aria-hidden="true"></div>
        <div class="plan-legend" id="plan-counts"></div>
        <div class="plan-rows" id="plan-rows"></div>
        <footer class="plan-foot">
          <button type="button" class="btn-primary" id="apply" disabled></button>
          <span class="muted" id="plan-progress-text" aria-live="polite"></span>
        </footer>
      </section>
      <div class="scrim" id="scrim" hidden></div>

      <div class="skeleton" id="skeleton" aria-hidden="true"><span class="skel"></span><span class="skel"></span><span class="skel"></span></div>

      <section class="lane group needs" id="needs" aria-labelledby="needs-title" hidden>
        <h3 class="group-title" id="needs-title"><span data-ui>Needs you</span><span class="count" id="needs-count"></span></h3>
        <div class="needs-grid" id="needs-list"></div>
      </section>
      <section class="lane group working" id="working" aria-labelledby="working-title" hidden>
        <h3 class="group-title" id="working-title"><span data-ui>Working</span><span class="count" id="working-count"></span></h3>
        <div class="group-list" id="working-list"></div>
      </section>
      <section class="lane group off" id="off-group" aria-labelledby="off-title" hidden>
        <h3 class="group-title" id="off-title"><span data-ui>Switched off</span><span class="count" id="off-count"></span></h3>
        <div class="group-list" id="off-list"></div>
      </section>
      <p id="no-sites-found" hidden data-ui>No matching sites</p>
      <section class="group" id="catalog-group" hidden>
        <div class="group-list"><button type="button" class="row" id="catalog-row"><span class="row-label" id="catalog-title"></span><span class="row-go" aria-hidden="true">›</span></button></div>
      </section>
      <section class="group" id="links-group">
        <div class="group-list">
          <a class="row" href="/sources/custom"><span class="row-label"><span data-ui>Site not supported?</span> <span data-ui>Teach Quasarr to read it</span></span><span class="row-go" aria-hidden="true">›</span></a>
          <a class="row" href="/help#adding-sites"><span class="row-label" data-ui>How adding sites works</span><span class="row-go" aria-hidden="true">›</span></a>
        </div>
      </section>
      {footer}
    </div>
</div>
<script src="/static/site-requirements.js"></script>
<script src="/static/sites-common.js"></script>
<script src="/static/sites.js"></script>
""")


def render_site_page(config):
    onboarding = config["onboarding"]
    config = {**config, "builtin_keys": [key.upper() for key in get_template_keys()]}
    home = "/" if onboarding else "/sites"
    return render_centered_html(f"""
<link rel="stylesheet" href="/static/sites.css">
<script type="application/json" id="sites-config">{json_for_script(config)}</script>
{_flags()}
<div class="sites site-page" id="site-page">
  <nav class="crumbs" aria-label="Sites">
    <a href="{home}" class="crumb-up"><span aria-hidden="true">‹</span> <span data-ui>Sites</span></a>
    <a href="#site-picker" class="picker-jump" data-ui>Switch site</a>
  </nav>
  <div id="site-feedback" role="status"></div>
<div id="sites-live" class="sr-only" role="status" aria-live="polite"></div>
  <div class="picker-layout">
    <div id="detail" class="detail-host picker-main"><div class="skeleton" aria-hidden="true"><span class="skel tall"></span><span class="skel"></span><span class="skel"></span></div></div>
    {picker("site-picker", "Sites", [], '<span id="site-count"></span>')}
  </div>
  <template id="picker-next">{icon("next")}</template>
</div>
<script src="/static/site-requirements.js"></script>
<script src="/static/sites-common.js"></script>
<script src="/static/site-page.js"></script>
""")
