# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""The site wizard: users add sites Quasarr does not ship a template for.

Everything a site returns is untrusted. The page shows it only through
``textContent`` and element properties. The site preview renders in a
sandboxed frame that runs only Quasarr's picker script and follows no links.
"""

import html
import re

from bottle import abort

from quasarr.providers.html_templates import json_for_script, render_form
from quasarr.search.sources.helpers.custom_source import known_definition
from quasarr.search.sources.helpers.custom_suggest import FIELD_COLORS
from quasarr.storage.custom_sources import load_definitions

_KEY_REGEX = re.compile(r"^[c-z][1-9]$")

# Quasarr categories a user site can serve, in the order the wizard shows them
WIZARD_CATEGORIES = [
    {"id": 2000, "name": "Movies"},
    {"id": 5000, "name": "TV shows"},
    {"id": 3000, "name": "Music"},
    {"id": 7000, "name": "Books"},
]


def custom_source_wizard_page(key=None, onboarding=False, builtin=None):
    """The site wizard: a new site, an own site, or a built-in one (``builtin`` key)."""
    definition = None
    builtin_state = None
    if builtin is not None:
        from quasarr.storage.setup.site_editor import builtin_definition, template_state

        definition = builtin_definition(builtin)
        state = template_state(builtin)
        builtin_state = {
            "key": state["key"],
            "modified": state["modified"],
            "code_steps": state["code_steps"],
            "parts": state["parts"],
            "shipped": state["shipped"],
        }
    elif key is not None:
        if not _KEY_REGEX.match(key):
            abort(404, "Unknown site")
        definition = load_definitions().get(key)
        if definition is None:
            abort(404, "Unknown site")
        # a site saved before keys were checked may hold some Quasarr does not read
        try:
            definition = known_definition(definition, keep=("key", "schema", "enabled"))
        except Exception:
            pass
    config = {
        "definition": definition,
        "builtin": builtin_state,
        "categories": WIZARD_CATEGORIES,
        "sites_url": "/" if onboarding else "/hostnames",
    }
    title = (
        f"Edit {html.escape(str(definition.get('name') or key or builtin))}"
        if definition
        else "Add a site"
    )
    body = (
        '<script type="application/json" id="wizard-config">'
        + json_for_script(config)
        + "</script>"
        + _WIZARD_HTML
    )
    return render_form(
        title,
        body,
        '<link rel="stylesheet" href="/static/editor.css"><script src="/static/editor.js"></script>'
        + _PART_STYLE,
    )


def setup_custom_source_pages(app, onboarding=False):
    """The wizard pages; onboarding returns to its own sites page."""

    @app.get("/sources/custom")
    def new_custom_source():
        return custom_source_wizard_page(onboarding=onboarding)

    @app.get("/sources/custom/<key>")
    def edit_custom_source(key):
        return custom_source_wizard_page(key, onboarding=onboarding)


_WIZARD_HTML = """
<div class="wizard" id="wizard">
  <ol class="wizard-steps" id="wizard-steps">
    <li data-step="site"><button type="button">Site</button></li>
    <li data-step="feed"><button type="button">Feed</button></li>
    <li data-step="search"><button type="button">Search</button></li>
    <li data-step="download"><button type="button">Downloads</button></li>
    <li data-step="save"><button type="button">Save</button></li>
  </ol>

  <section class="wizard-step" data-step="site">
    <p class="wizard-lead">Where do you browse new releases?</p>
    <div class="wizard-notes" id="builtin-notes"></div>
    <p class="hint" id="site-hint">You maintain custom sites. This editor supports pages that work without signing in.</p>
    <label for="w-hostname">Site address</label>
    <input id="w-hostname" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://example.invalid/movies">
    <p class="hint">Paste the listing address or enter the hostname. Leave out private links and sign-in details.</p>
    <details id="site-options"><summary>Name and release language</summary>
    <label for="w-name">Name</label>
    <input id="w-name" maxlength="60" autocomplete="off" placeholder="My site">
    <p class="hint">Only shown inside Quasarr. Filled in from the hostname until you change it.</p>
    <label for="w-language">Language of its releases</label>
    <select id="w-language">
      <option value="en">English</option>
      <option value="de">German</option>
      <option value="es">Spanish</option>
      <option value="fr">French</option>
      <option value="it">Italian</option>
      <option value="pt">Portuguese</option>
      <option value="nl">Dutch</option>
      <option value="pl">Polish</option>
      <option value="sv">Swedish</option>
      <option value="tr">Turkish</option>
      <option value="ru">Russian</option>
      <option value="ar">Arabic</option>
      <option value="hi">Hindi</option>
      <option value="zh">Chinese</option>
      <option value="ja">Japanese</option>
      <option value="ko">Korean</option>
    </select>
    </details>
    <div id="w-urls-box" hidden>
      <h4>Addresses</h4>
      <p class="hint">The pages and API addresses this site requests. {host} stands for its hostname;
        other words in braces are filled in when Quasarr requests them.</p>
      <div id="w-urls"></div>
    </div>
    <!-- set when the site shows a browser check, never by hand -->
    <input type="checkbox" id="w-flaresolverr" hidden style="display: none">
    <div class="button-row left">
      <button type="button" class="btn-secondary" id="import-open">Import a template someone shared</button>
    </div>
    <div id="import-box" hidden>
      <p class="hint">Paste the template as JSON or the template file a share produced. You test every step before you save.</p>
      <textarea id="w-import" rows="10" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off" aria-label="Template"
        placeholder="{&quot;name&quot;: …}"></textarea>
      <div class="wizard-notes" id="import-notes" aria-live="polite"></div>
    </div>
    <div class="wizard-notes" id="site-notes" aria-live="polite"></div>
    <div class="button-row">
      <button type="button" class="btn-primary" id="site-next">Find releases</button>
    </div>
  </section>

  <section class="wizard-step" data-step="feed" hidden>
    <p class="wizard-lead" id="feed-lead">Do these look like the right releases?</p>
    <div class="recovery" id="pasted-page" hidden>
      <label for="pasted-kind">What is listed on the page you pasted?</label>
      <code id="pasted-path"></code>
      <select id="pasted-kind"></select>
      <button type="button" class="btn-secondary" id="use-page">Check this page</button>
    </div>
    <div id="feed-samples" aria-live="polite"></div>
    <div class="wizard-notes" id="feed-notes" aria-live="polite"></div>
    <details id="feed-options" open><summary>Edit categories and release pages</summary>
    <div id="feed-categories" class="category-grid"></div>
    <div class="wizard-notes" id="feed-info" aria-live="polite"></div>
    <div id="feed-rows"></div>
    <div class="feed-row inline">
      <label for="feed-page">Page in the preview</label>
      <select id="feed-page"></select>
    </div>
    <details id="feed-fields" open><summary>Adjust what Quasarr reads</summary>
    <div id="feed-picker"></div></details></details>
    <details id="feed-report" open><summary>All results and warnings</summary>
    <div class="results" id="feed-results" aria-live="polite"></div></details>
    <div class="button-row">
      <button type="button" class="btn-secondary" data-back>Back</button>
      <button type="button" class="btn-secondary" id="feed-test">Test feed</button>
      <button type="button" class="btn-primary" id="feed-next" disabled title="Test the feed first">Continue</button>
    </div>
  </section>

  <section class="wizard-step" data-step="search" hidden>
    <p class="wizard-lead" id="search-lead">Can the site find a release by name or IMDb ID?</p>
    <div class="wizard-notes" id="search-notes" aria-live="polite"></div>
    <div id="search-samples" aria-live="polite"></div>
    <details id="search-options" open><summary>Edit search and test another example</summary>
    <div class="button-row left">
      <button type="button" class="btn-primary" id="search-discover">Find the search for me</button>
    </div>
    <details id="search-manual">
      <summary>Search settings</summary>
      <label for="w-method">Request</label>
      <select id="w-method"><option value="get">GET</option><option value="post">POST form</option></select>
      <label for="w-search-url">Search address</label>
      <input id="w-search-url" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="/?s={q}">
      <p class="hint">{q} is replaced by what Quasarr searches for.</p>
      <div id="w-body-wrap" hidden>
        <label for="w-search-body">Form fields</label>
        <input id="w-search-body" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="search={q}">
      </div>
    </details>
    <label>Search with</label>
    <div class="radio-row" id="search-modes">
      <label class="check"><input type="radio" name="w-mode" value="imdb" checked> IMDb ID</label>
      <label class="check"><input type="radio" name="w-mode" value="title"> Title</label>
      <label class="check"><input type="radio" name="w-mode" value="off"> No search</label>
    </div>
    <p class="hint" id="search-mode-hint">Quasarr chooses this on its own: IMDb ID when the feed shows IMDb IDs, otherwise the title
      of the movie or show in the language below. When the test finds nothing by IMDb ID, it switches to the title.
      Music and books are always searched by name.</p>
    <label for="w-search-language">Titles in</label>
    <select id="w-search-language"></select>
    <p class="hint">The language of the site's releases. Title searches use the movie or show title in it,
      as German sites list German titles. Titles in a script Quasarr cannot search, as Cyrillic or Chinese,
      fall back to the English title.</p>
    <div id="search-results-setup">
      <h4>Test the search</h4>
      <p class="hint">Search each kind for something the site lists; its newest release is filled in for you. Movies and
        shows take an IMDb ID: type a title and press Grab IMDb ID. Results are often laid out differently from the feed;
        the results page below shows how they are read.</p>
      <div id="search-queries"></div>
      <div class="button-row left">
        <button type="button" class="btn-secondary" id="search-test">Test search</button>
      </div>
      <div class="feed-row inline">
        <label for="search-page">Results in the preview</label>
        <select id="search-page"></select>
      </div>
      <div class="wizard-notes" id="search-layout" aria-live="polite"></div>
      <div class="radio-row" id="search-layouts" hidden>
        <label class="check"><input type="radio" name="w-layout" value="same" checked> Results look like the feed</label>
        <label class="check"><input type="radio" name="w-layout" value="own"> Results use their own layout</label>
      </div>
      <div id="search-picker"></div>
    </div>
    </details>
    <details id="search-report" open><summary>All results and warnings</summary>
    <div class="results" id="search-results" aria-live="polite"></div></details>
    <div class="button-row">
      <button type="button" class="btn-secondary" data-back>Back</button>
      <button type="button" class="btn-primary" id="search-next">Continue</button>
    </div>
  </section>

  <section class="wizard-step" data-step="download" hidden>
    <p class="wizard-lead">When your app grabs a release, Quasarr opens its page and collects the download links.</p>
    <div class="wizard-notes" id="download-notes" aria-live="polite"></div>
    <div id="download-setup">
      <label for="download-release">Release to check</label>
      <select id="download-release"></select>
      <details id="link-options" open><summary>Choose links on the release page</summary>
      <label for="download-choice">Download links</label>
      <div class="field-inputs">
        <select id="download-choice" class="suggest"><option value="own">Not chosen yet: click Pick</option></select>
        <button type="button" class="btn-secondary pick" id="download-pick">Pick</button>
      </div>
      <input type="hidden" id="w-download-selector">
      <div class="preview-wrap" id="download-preview" hidden>
        <div class="preview-bar" id="download-bar"><span>Preview of the release page. Blue frames are the download links.</span></div>
        <iframe sandbox="allow-scripts" referrerpolicy="no-referrer" title="Release page preview"></iframe>
      </div>
      <label for="w-mirror">Name each link after</label>
      <select id="w-mirror">
        <option value="text">its link text</option>
        <option value="href_host">the address it points to</option>
        <option value="hoster_name">the hoster named in its text</option>
      </select>
      <input type="checkbox" id="w-redirects" hidden style="display: none">
      <p class="hint" id="redirect-note" hidden>These links point to the site itself and redirect to the download. Quasarr follows them.</p>
      </details>
      <div class="button-row left">
        <button type="button" class="btn-secondary" id="download-test">Test links</button>
      </div>
      <div class="results" id="download-results" aria-live="polite"></div>
    </div>
    <details class="wizard-more" id="userscript-box" hidden>
      <summary>The links only appear in a browser, after a CAPTCHA or a click</summary>
      <p>Quasarr can hand each release page to a userscript you write. When your app grabs a release, the CAPTCHA page
        opens it in your browser, and your script sends the links back.</p>
      <p><strong>This needs your own JavaScript.</strong> Install <a href="https://www.tampermonkey.net/" target="_blank" rel="noopener noreferrer">Tampermonkey</a>
        first, then the <a href="/captcha/custom.user.js" target="_blank">userscript template</a>. The template does not work out of the box:
        it only connects the page to Quasarr, and you add the code that finds the links. It never updates itself, so your code stays.</p>
      <label class="check"><input type="checkbox" id="w-userscript"> OK, I set up my userscript for this site</label>
    </details>
    <div class="button-row">
      <button type="button" class="btn-secondary" data-back>Back</button>
      <button type="button" class="btn-primary" id="download-next">Continue</button>
    </div>
  </section>

  <section class="wizard-step" data-step="save" hidden>
    <p class="wizard-lead">Review your site before saving</p>
    <dl class="summary" id="summary"></dl>
    <div class="wizard-notes" id="save-notes" aria-live="polite"></div>
    <details class="wizard-more"><summary>Advanced template and export</summary>
    <p class="hint" id="template-hint">What Quasarr saves, without the hostname. Edit it and apply it to see it in the steps,
      export it to share it, or contribute it in a pull request.</p>
    <textarea id="w-template" rows="14" spellcheck="false" aria-label="Template"></textarea>
    <div class="wizard-notes" id="template-notes" aria-live="polite"></div>
    <div class="button-row left">
      <button type="button" class="btn-secondary" id="template-apply">Apply to the steps</button>
      <button type="button" class="btn-secondary" id="template-export">Export template</button>
    </div>
    </details>
    <div class="button-row">
      <button type="button" class="btn-secondary" data-back>Back</button>
      <button type="button" class="btn-secondary" id="reset" hidden>Reset to the shipped version</button>
      <button type="button" class="btn-primary" id="save">Save site</button>
    </div>
  </section>
</div>
"""

# the colors the preview marks each part with, also on its row and its result column
_PART_STYLE = (
    "<style>"
    + "".join(
        f'.field-row[data-field="{name}"]{{--part:{color}}}'
        f".col-{name}{{box-shadow:inset 0 -3px 0 {color}}}"
        f"td.col-{name}{{box-shadow:inset 3px 0 0 {color}40}}"
        for name, color in FIELD_COLORS.items()
    )
    + "</style>"
)
