from html import escape

from quasarr.providers.html_templates import render_centered_html
from quasarr.web.layout import json_for_script


def render_editor(title, config):
    body = (
        '<script type="application/json" id="wizard-config">'
        + json_for_script(config)
        + "</script>"
        + _WIZARD_HTML
    )
    back = escape(str(config.get("sites_url") or "/sites"), quote=True)
    return render_centered_html(f"""
    <nav class="crumbs" aria-label="Sites"><a href="{back}" class="crumb-up"><span aria-hidden="true">‹</span> <span data-ui>Sites</span></a></nav>
    <h2>{escape(title)}</h2>
    {body}
    <link rel="stylesheet" href="/static/editor.css"><script src="/static/site-requirements.js"></script><script src="/static/search-guide.js"></script><script src="/static/editor.js"></script>
    """)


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
    <p class="hint">Paste the listing address or enter the site's address. Leave out private links and sign-in details.</p>
    <details id="site-options"><summary>Name and release language</summary>
    <label for="w-name">Name</label>
    <input id="w-name" maxlength="60" autocomplete="off" placeholder="My site">
    <p class="hint">Only shown inside Quasarr. Filled in from the address until you change it.</p>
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
      <p class="hint">The pages and API addresses this site requests. {host} stands for its address;
        other words in braces are filled in when Quasarr requests them.</p>
      <div id="w-urls"></div>
    </div>
    <!-- set when the site shows a browser check, never by hand -->
    <input type="checkbox" id="w-flaresolverr" hidden>
    <div class="button-row left">
      <button type="button" class="btn-secondary" id="import-open">Import a reader someone shared</button>
    </div>
    <div id="import-box" hidden>
      <p class="hint">Paste the reader as JSON or the reader file a share produced. You test every step before you save.</p>
      <textarea id="w-import" rows="10" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off" aria-label="Reader"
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
    <fieldset class="feed-kinds">
      <legend>Which categories do you want?</legend>
      <div id="feed-categories" class="category-grid"></div>
      <p class="hint" id="feed-choice" hidden>Select a category, then test the feed to see a few releases.</p>
    </fieldset>
    <div id="feed-samples" aria-live="polite"></div>
    <div class="wizard-notes" id="feed-notes" aria-live="polite"></div>
    <details id="feed-options" open><summary>Edit release pages and fields</summary>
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
    <p class="wizard-lead" id="search-lead">Does the search find the right releases?</p>
    <div class="wizard-notes" id="search-notes" aria-live="polite"></div>
    <div id="search-guide">
      <p class="hint" id="search-help">Choose a title you recognize or enter one you found on this site. Quasarr looks up IMDb IDs for you.</p>
      <div id="search-queries"></div>
      <div class="button-row left">
        <button type="button" class="btn-secondary" id="search-test">Test search</button>
        <button type="button" class="btn-secondary" id="feed-only">Use new releases only</button>
      </div>
    </div>
    <details id="search-options"><summary>Search settings and page preview</summary>
    <div class="button-row left">
      <button type="button" class="btn-primary" id="search-discover">Set up search</button>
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
    <p class="hint" id="search-mode-hint">Movies and shows can use a title or an IMDb ID. Music and books use a name.</p>
    <label for="w-search-language">Titles in</label>
    <select id="w-search-language"></select>
    <p class="hint">Choose the language the site uses for movie and show titles.</p>
    <div id="search-results-setup">
      <div class="feed-row inline">
        <label for="search-page">Results in the preview</label>
        <select id="search-page"></select>
        <button type="button" class="btn-secondary" id="search-preview">Show results page</button>
      </div>
      <div class="wizard-notes" id="search-layout" aria-live="polite"></div>
      <div class="radio-row" id="search-layouts" hidden>
        <label class="check"><input type="radio" name="w-layout" value="same" checked> Results look like the feed</label>
        <label class="check"><input type="radio" name="w-layout" value="own"> Results use their own layout</label>
      </div>
      <div id="search-picker"></div>
    </div>
    </details>
    <details id="search-report"><summary>All results and warnings</summary>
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
      <input type="checkbox" id="w-redirects" hidden>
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
      <p><strong>This needs your own JavaScript.</strong> The reader connects the page to Quasarr. You write the code that finds the links. The script never updates itself.</p>
      <ol>
        <li><a href="https://www.tampermonkey.net/" target="_blank" rel="noopener noreferrer">Install Tampermonkey</a></li>
        <li><a href="/captcha/custom.user.js" target="_blank" rel="noopener noreferrer">Install the userscript template</a></li>
      </ol>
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
    <details class="wizard-more"><summary>Advanced reader and export</summary>
    <dl class="summary" id="technical-summary"></dl>
    <p class="hint" id="template-hint">The exported reader leaves out your site address. Apply any edits before saving.</p>
    <textarea id="w-template" rows="14" spellcheck="false" aria-label="Reader"></textarea>
    <div class="wizard-notes" id="template-notes" aria-live="polite"></div>
    <div class="button-row left">
      <button type="button" class="btn-secondary" id="template-apply">Apply to the steps</button>
      <button type="button" class="btn-secondary" id="template-export">Export reader</button>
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
