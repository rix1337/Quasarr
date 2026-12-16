# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
"""Built-in Getting-started guide, translated through the client catalogs."""

from quasarr.providers.html_templates import render_centered_html


def render_help():
    return render_centered_html("""
<link rel="stylesheet" href="/static/dashboard.css">
<style>
.help { line-height: 1.65; }
.help .page-title { margin: 0 0 1.2rem; }
.help h3 { margin: 2rem 0 .75rem; font-size: clamp(1.3rem, 2.6vw, 1.65rem); line-height: 1.2; letter-spacing: -.03em; font-weight: 720; }
.help h4 { margin: 1.5rem 0 .6rem; font-size: 1.12rem; letter-spacing: -.015em; font-weight: 680; }
.help p { margin: .65rem 0; max-width: 68ch; }
.help ol, .help ul { margin: .65rem 0; padding-inline-start: 1.4rem; max-width: 68ch; }
.help li { margin: .35rem 0; }
.help a { color: var(--link-color); }
.help code { background: var(--code-bg); padding: .12em .35em; border-radius: 5px; font-size: .9em; overflow-wrap: anywhere; }
.help pre { background: var(--code-bg); border: 1px solid var(--card-border); border-radius: 10px; padding: 14px 16px; overflow-x: auto; margin: .8rem 0; }
.help pre code { background: none; padding: 0; font-size: .86rem; white-space: pre; }
.help blockquote { margin: .85rem 0; padding: 10px 14px; border-inline-start: 3px solid var(--card-border); background: var(--card-bg); border-radius: 0 10px 10px 0; max-width: 68ch; }
.help blockquote > :first-child { margin-top: 0; }
.help blockquote > :last-child { margin-bottom: 0; }
.help details { border: 1px solid var(--card-border); border-radius: 10px; padding: 0 16px; margin: 1rem 0; background: var(--card-bg); max-width: 68ch; }
.help details > summary { cursor: pointer; padding: 12px 0; color: var(--link-color); font-weight: 620; }
.help details[open] > summary { border-bottom: 1px solid var(--card-border); margin-bottom: 12px; }
.help details > :last-child { margin-bottom: 16px; }
.help table { width: 100%; border-collapse: collapse; margin: .85rem 0; font-size: .94rem; }
.help th, .help td { text-align: left; vertical-align: top; padding: 9px 10px; border-bottom: 1px solid var(--card-border); }
.help th { font-weight: 660; }
</style>
<div class="dash help">
  <nav class="crumbs" aria-label="Help"><a href="/" class="crumb-up"><span aria-hidden="true">‹</span> <span data-ui>Overview</span></a></nav>
  <header class="page-head">
    <h2 class="page-title" data-ui>Getting started</h2>
  </header>

  <ol>
    <li data-ui><span data-ui>Set up and run</span> <a href="https://jdownloader.org/download/index" target="_blank" rel="noopener noreferrer" translate="no">JDownloader 2</a>.</li>
    <li data-ui><span data-ui>Run Quasarr, preferably with</span> <a href="#docker" translate="no">Docker</a>.</li>
    <li data-ui>Open the web UI and follow the setup: My JDownloader login, then at least one site.</li>
    <li data-ui><span data-ui>Add Quasarr to</span> <a href="#radarr--sonarr--lidarr" translate="no">Radarr, Sonarr and Lidarr</a>, <a href="#prowlarr" translate="no">Prowlarr</a> <span data-ui>or</span> <a href="#magazarr" translate="no">Magazarr</a>.</li>
    <li data-ui><span data-ui>Optional: set up</span> <a href="https://github.com/rix1337/flaresolverr-next" target="_blank" rel="noopener noreferrer" translate="no">flaresolverr-next</a> <span data-ui>for sites that show a browser check.</span></li>
  </ol>

  <blockquote>
    <p data-ui><strong data-ui>Finding your Quasarr URL and API key</strong></p>
    <p data-ui><span data-ui>Both are shown in the console output under</span> <strong data-ui>API Information</strong> <span data-ui>and in the web UI.</span></p>
  </blockquote>

  <blockquote>
    <p data-ui><strong data-ui>Authentication</strong> <span data-ui>is optional but strongly recommended.</span></p>
    <ul>
      <li data-ui>🔐 <span data-ui>Set</span> <code translate="no">USER</code> <span data-ui>and</span> <code translate="no">PASS</code> <span data-ui>to enable form-based login (30-day session).</span></li>
      <li data-ui>🔑 <span data-ui>Set</span> <code translate="no">AUTH=basic</code> <span data-ui>to use HTTP Basic Authentication instead.</span></li>
    </ul>
  </blockquote>

  <h3 id="sites" data-ui>Sites</h3>
  <p data-ui>Quasarr needs at least one site to start. It does not provide or endorse any sources.</p>

  <h4 id="adding-sites" data-ui>Adding sites</h4>
  <p data-ui><span data-ui>Paste the hostnames you use under</span> <strong data-ui>Sites</strong> <span data-ui>in the web UI, one per line, or load a list from a URL. Lines such as</span> <code translate="no">xy = example.org</code> <span data-ui>from community lists work too. Quasarr opens each site, tells you which built-in template matches it and adds them in one go. Sites that need your login ask for it right in the list.</span></p>
  <p data-ui>Community-maintained lists help you find hostnames:</p>
  <ul>
    <li data-ui>🔗 <a href="https://quasarr-hostnames.pages.dev" target="_blank" rel="noopener noreferrer" translate="no">https://quasarr-hostnames.pages.dev</a><span data-ui>: community guide for finding hostnames</span></li>
    <li data-ui>📋 <span data-ui>Community suggestions via</span> <a href="https://pastebin.com/search?q=hostnames+quasarr" target="_blank" rel="noopener noreferrer" data-ui>pastebin search</a> (<span data-ui>login required</span>).</li>
  </ul>

  <h4 data-ui>Sites without a matching template</h4>
  <p data-ui><span data-ui>When no built-in template matches a hostname, Quasarr says so and offers</span> <strong data-ui>Set it up yourself</strong><span data-ui>: a guided setup for experienced users that works on desktop and phones and needs no code.</span></p>
  <ol>
    <li data-ui><strong data-ui>Site:</strong> <span data-ui>hostname, a name and the language of its releases, read from the site. You can also import a template someone shared.</span></li>
    <li data-ui><strong data-ui>Feed:</strong> <span data-ui>Quasarr finds the page for each kind in the site menu, uses its RSS feed when the page offers one, picks the release block and the release name, link, size and date, and tests every page. A kind that reads nothing is left out. A preview shows what it read; pick a dropdown entry or click the page to change it.</span></li>
    <li data-ui><strong data-ui>Search:</strong> <span data-ui>Quasarr finds the site's search and tests it with each kind's newest release, by IMDb ID or, when the site cannot find IDs, by title. Results that only link posts are opened, and a kind the found search cannot find tries its own section and the site's other search addresses. Results laid out differently from the feed get their own fields.</span></li>
    <li data-ui><strong data-ui>Downloads:</strong> <span data-ui>Quasarr opens a release page and frames its download or crypter links. When there are none, the site needs a userscript.</span></li>
    <li data-ui><strong data-ui>Save:</strong> <span data-ui>a summary of everything set up, with each kind's search test, and the template to export.</span></li>
  </ol>
  <p data-ui>Every step has a test that runs the same code Quasarr uses for your apps, so you see the releases and links before saving.</p>
  <p data-ui>Sites that need a login cannot be set up this way. They need Python code, contributed as a pull request.</p>
  <p data-ui>A site you set up yourself is yours to maintain. Issues about it are not supported.</p>

  <details>
    <summary data-ui>Links that only appear in a browser</summary>
    <p data-ui>Some sites show their download links only after a CAPTCHA or a click. In the downloads step you can hand such release pages to a userscript you write: when your app grabs a release, the CAPTCHA page opens it in your browser and your script sends the links back.</p>
    <p data-ui><span data-ui>Install</span> <a href="https://www.tampermonkey.net/" target="_blank" rel="noopener noreferrer" translate="no">Tampermonkey</a> <span data-ui>first, then the userscript template the setup links to. The template does not work out of the box. It only connects the page to Quasarr, and you add the code that finds the links. Unlike the shipped userscripts it is not obfuscated, so you can read and extend it. It never updates itself, so your code stays. Do not change the part marked as the Quasarr connection.</span></p>
  </details>

  <h4 data-ui>Share a site</h4>
  <p data-ui><span data-ui>Once a site of your own reads its newest releases and finds what you search for,</span> <strong data-ui>Share</strong> <span data-ui>on the sites page turns it into a template. The hostname is never part of it. Others can import it under</span> <strong data-ui>Set it up yourself</strong>. <span data-ui>If it runs stable for you, please open a pull request with it, so the site becomes built-in for everyone.</span></p>

  <h4 data-ui>Changing a built-in site</h4>
  <p data-ui><span data-ui>When a site changes and an update is not out yet, experienced users can change its template under</span> <strong data-ui>Sites → Edit</strong>. <span data-ui>It opens in the same editor as sites you set up yourself, with each step tested before you save, and its template as JSON on the last step. Steps a site runs in Quasarr's own code cannot change; you can change the addresses that code requests.</span></p>
  <p data-ui>A changed site is yours to maintain. Issues about it are not supported, so reset it to the shipped version before you report a problem. A changed site is reset, not removed.</p>

  <h4 data-ui>Hostname rules</h4>
  <p data-ui>Quasarr refuses hostnames of link protection services (such as FileCrypt) and file hosters. Those are where downloads end up, not sites that list releases.</p>
  <p data-ui>Sites behind a browser check are loaded through FlareSolverr when it is set up. Quasarr passes the check once per site and reuses it, so FlareSolverr only steps in again when the check expires.</p>

  <h3 id="captchas-and-protected-links" data-ui>CAPTCHAs and protected links</h3>
  <p data-ui><span data-ui>Quasarr includes a way to quickly decrypt protected links.</span> <a href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#sponsorshelper" target="_blank" rel="noopener noreferrer" data-ui>Active monthly sponsors get access to SponsorsHelper to do so automatically.</a> <span data-ui>Otherwise, follow the link from the console output or a notification and solve the CAPTCHA in your browser.</span></p>
  <p data-ui><span data-ui>This needs</span> <a href="https://www.tampermonkey.net/" target="_blank" rel="noopener noreferrer" translate="no">Tampermonkey</a> <span data-ui>and the matching Quasarr userscript; the CAPTCHA page guides you through installing both once. You solve the CAPTCHA on the crypter's own page, and the userscript sends the links back to Quasarr. The shipped userscripts are obfuscated, which makes it harder for crypters to detect and block them.</span></p>
  <p data-ui><span data-ui>If a crypter stops working for a while, switch it off under</span> <strong data-ui>Web UI → Crypter Kill Switches</strong>. <span data-ui>New grabs that only have links from it then fail, so your app can try another release instead of stalling.</span></p>

  <h3 id="jdownloader" data-ui>JDownloader</h3>
  <blockquote>
    <p data-ui><span aria-hidden="true">⚠️</span> <span data-ui>If using Docker:</span></p>
    <p data-ui><span data-ui>JDownloader's download path must be available to Radarr/Sonarr/Lidarr/Magazarr with</span> <strong data-ui>identical internal and external path mappings</strong>. <span data-ui>Matching only the external path is not enough.</span></p>
  </blockquote>
  <ol>
    <li data-ui><span data-ui>Start JDownloader and connect it to</span> <a href="https://my.jdownloader.org" target="_blank" rel="noopener noreferrer" translate="no">My JDownloader</a>.</li>
    <li data-ui>Enter your My JDownloader credentials during Quasarr setup.</li>
  </ol>

  <details>
    <summary data-ui>Fresh install recommended</summary>
    <p data-ui>Consider a fresh JDownloader instance. Quasarr changes JDownloader's settings for the Radarr/Sonarr/Lidarr/Magazarr integration.</p>
  </details>

  <h3 data-ui>Categories and mirrors</h3>
  <p data-ui>Manage categories in the web UI.</p>
  <ul>
    <li data-ui><strong data-ui>Download categories</strong> <span data-ui>organize your downloads. Inside one you can allow only certain mirrors: downloads then fail unless the release is available from them. Every allowed mirror is used; their order sets the priority, so the first one comes first, as when solving a CAPTCHA. This affects the</span> <strong data-ui>Quasarr download client</strong> <span data-ui>in your apps, not search results.</span></li>
    <li data-ui><strong data-ui>Search categories</strong> <span data-ui>can be limited to certain sites. Only those sites are then searched for that category. This affects the</span> <strong data-ui>Quasarr Newznab indexer</strong> <span data-ui>in your apps.</span></li>
  </ul>

  <h3 id="radarr--sonarr--lidarr" data-ui>Radarr / Sonarr / Lidarr</h3>
  <p data-ui><span data-ui>Add Quasarr as both a</span> <strong data-ui>Newznab Indexer</strong> <span data-ui>and a</span> <strong data-ui>SABnzbd Download Client</strong> <span data-ui>with your Quasarr URL and API key.</span></p>
  <p data-ui><span data-ui>Set a category in the</span> <strong data-ui>SABnzbd Download Client</strong> (<span data-ui>default:</span> <code translate="no">movies</code> <span data-ui>for Radarr,</span> <code translate="no">tv</code> <span data-ui>for Sonarr and</span> <code translate="no">music</code> <span data-ui>for Lidarr</span>).</p>

  <details>
    <summary data-ui>Show download status in Radarr/Sonarr/Lidarr</summary>
    <p data-ui><strong data-ui>Activity → Queue → Options</strong> → <span data-ui>enable</span> <code translate="no">Release Title</code>.</p>
  </details>

  <h3 id="prowlarr" data-ui>Prowlarr</h3>
  <p data-ui><span data-ui>Add Quasarr as a</span> <strong data-ui>Generic Newznab Indexer</strong>.</p>
  <ul>
    <li data-ui><strong data-ui>Url:</strong> <span data-ui>your Quasarr URL</span></li>
    <li data-ui><strong data-ui>ApiKey:</strong> <span data-ui>your Quasarr API key</span></li>
  </ul>

  <details>
    <summary data-ui>Allowed search parameters and categories</summary>
    <h4 data-ui>Movies / TV</h4>
    <ul>
      <li data-ui><span data-ui>Search by IMDb ID, syntax</span> <code translate="no">{ImdbId:tt0133093}</code><span data-ui>, with category</span> <code translate="no">2000</code> (<span data-ui>Movies</span>) <span data-ui>or</span> <code translate="no">5000</code> (<span data-ui>TV</span>).</li>
      <li data-ui><span data-ui>Plain text search is</span> <strong data-ui>not supported.</strong></li>
    </ul>
    <h4 data-ui>Music / Books / Magazines</h4>
    <ul>
      <li data-ui><span data-ui>Plain text search with category</span> <code translate="no">3000</code> (<span data-ui>Music</span>) <span data-ui>or</span> <code translate="no">7000</code> (<span data-ui>Books/Magazines</span>).</li>
    </ul>
  </details>

  <h3 id="magazarr" data-ui>Magazarr</h3>
  <p data-ui><a href="https://github.com/rix1337/Magazarr" target="_blank" rel="noopener noreferrer" translate="no">Magazarr</a> <span data-ui>is the magazine companion for Quasarr. It keeps your magazine list, searches Quasarr, sends selected releases to Quasarr for download, imports completed PDFs from JDownloader folders and serves your library through OPDS.</span></p>

  <details>
    <summary data-ui>Configure Magazarr</summary>
    <p data-ui><span data-ui>Run Magazarr and open</span> <code translate="no">http://127.0.0.1:8090</code>:</p>
    <pre translate="no"><code>docker run -d \
  --name="Magazarr" \
  -p 8090:8090 \
  -v /path/to/magazarr-config:/config:rw \
  -v /path/to/magazine-library:/library:rw \
  -v /path/to/jdownloader-output:/output:rw \
  -e TZ=Europe/Berlin \
  ghcr.io/rix1337/magazarr:latest</code></pre>
    <p data-ui>Set these values in Magazarr:</p>
    <table>
      <thead>
        <tr><th data-ui>Setting</th><th data-ui>Value</th></tr>
      </thead>
      <tbody>
        <tr><td data-ui>Quasarr URL</td><td data-ui>Your Quasarr URL</td></tr>
        <tr><td data-ui>Quasarr API Key</td><td data-ui>Your Quasarr API key</td></tr>
        <tr><td data-ui>Search category</td><td data-ui><code translate="no">7000</code></td></tr>
        <tr><td data-ui>Download category</td><td data-ui><code translate="no">docs</code></td></tr>
        <tr><td data-ui>JDownloader import root</td><td data-ui><code translate="no">/output</code><span data-ui>, or the same internal path where completed JDownloader packages are visible</span></td></tr>
        <tr><td data-ui>Library directory</td><td data-ui><code translate="no">/library</code><span data-ui>, or wherever Magazarr should store imported PDFs</span></td></tr>
      </tbody>
    </table>
    <p data-ui>Magazarr imports the PDF and cleans up the completed package folder.</p>
  </details>

  <h3 id="docker" data-ui>Docker</h3>
  <p data-ui>Run the latest image with all optional variables set.</p>
  <pre translate="no"><code>docker run -d \
  --name="Quasarr" \
  -p port:8080 \
  -v /path/to/config/:/config:rw \
  -e INTERNAL_ADDRESS=http://192.168.0.1:8080 \
  -e EXTERNAL_ADDRESS=https://foo.bar/ \
  -e USER=admin \
  -e PASS=change-me \
  -e AUTH=form \
  -e TZ=Europe/Berlin \
  ghcr.io/rix1337/quasarr:latest</code></pre>
  <table>
    <thead>
      <tr><th data-ui>Parameter</th><th data-ui>Description</th></tr>
    </thead>
    <tbody>
      <tr><td data-ui><code translate="no">INTERNAL_ADDRESS</code></td><td data-ui><strong data-ui>Required.</strong> <span data-ui>Internal URL so Radarr/Sonarr/Lidarr/Magazarr can reach Quasarr.</span> <strong data-ui>Include the port.</strong></td></tr>
      <tr><td data-ui><code translate="no">EXTERNAL_ADDRESS</code></td><td data-ui>Optional. External URL, for example behind a reverse proxy. Always protect it with authentication.</td></tr>
      <tr><td data-ui><code translate="no">USER</code> / <code translate="no">PASS</code></td><td data-ui>Optional, but recommended. Username and password for the web UI.</td></tr>
      <tr><td data-ui><code translate="no">AUTH</code></td><td data-ui><span data-ui>Authentication mode:</span> <code translate="no">form</code> <span data-ui>or</span> <code translate="no">basic</code>.</td></tr>
      <tr><td data-ui><code translate="no">TZ</code></td><td data-ui>Timezone. A wrong value can cause HTTPS/SSL errors.</td></tr>
      <tr><td data-ui><code translate="no">QUASARR_LANGUAGE</code></td><td data-ui><span data-ui>CLI and log language. Defaults to</span> <code translate="no">auto</code><span data-ui>, which uses</span> <code translate="no">TZ</code> <span data-ui>and falls back to English. Set</span> <code translate="no">en</code>, <code translate="no">de</code>, <code translate="no">fr</code> <span data-ui>or</span> <code translate="no">es</code> <span data-ui>to override it.</span></td></tr>
    </tbody>
  </table>
  <p data-ui><span data-ui>Keep</span> <code translate="no">/config</code> <span data-ui>on persistent storage. It holds your settings, including your own sites.</span></p>

  <h3 data-ui>Manual setup</h3>
  <blockquote>
    <p data-ui>Only use this if you can't run the Docker image.</p>
    <p data-ui><span aria-hidden="true">⚠️</span> <span data-ui>Requires Python 3.12 or later and</span> <a href="https://docs.astral.sh/uv/#installation" target="_blank" rel="noopener noreferrer" translate="no">uv</a>.</p>
  </blockquote>
  <pre translate="no"><code>uv tool install quasarr</code></pre>
  <pre translate="no"><code>export INTERNAL_ADDRESS=http://192.168.0.1:8080
export EXTERNAL_ADDRESS=https://foo.bar/
quasarr</code></pre>
  <p data-ui><code translate="no">EXTERNAL_ADDRESS</code> <span data-ui>works as described for Docker.</span></p>

  <h3 data-ui>Notifications</h3>
  <p data-ui><span data-ui>Quasarr notifies you through Discord, Telegram or Pushover. Configure them under</span> <strong data-ui>Web UI → Notifications Configuration</strong><span data-ui>: set provider credentials and choose which notifications each provider gets.</span> <em data-ui>Silent</em> <span data-ui>notifications play no sound.</span></p>

  <h4 data-ui>Discord</h4>
  <details>
    <summary data-ui>Configure Discord</summary>
    <ol>
      <li data-ui><span data-ui>In your Discord server, open</span> <strong data-ui>Server Settings → Integrations → Webhooks</strong>.</li>
      <li data-ui><span data-ui>Click</span> <strong data-ui>New Webhook</strong><span data-ui>, choose the target channel and copy the</span> <strong data-ui>Webhook URL</strong>.</li>
      <li data-ui><span data-ui>In Quasarr, open</span> <strong data-ui>Notifications</strong>.</li>
      <li data-ui><span data-ui>Paste the webhook URL into</span> <strong data-ui>Discord → Webhook URL</strong>.</li>
      <li data-ui><span data-ui>Click</span> <strong data-ui>Save Notification Settings</strong><span data-ui>, then</span> <strong data-ui>Send Discord Test</strong>.</li>
    </ol>
  </details>

  <h4 data-ui>Telegram</h4>
  <details>
    <summary data-ui>Configure a Telegram bot</summary>
    <ol>
      <li data-ui><strong data-ui>Create a bot:</strong> <span data-ui>in Telegram, open</span> <a href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer" translate="no">@BotFather</a>, <span data-ui>send</span> <code translate="no">/newbot</code> <span data-ui>and follow the prompts.</span></li>
      <li data-ui><strong data-ui>Copy the token:</strong> <span data-ui>BotFather replies with an HTTP API token (e.g.</span> <code translate="no">123456789:ABCdefGHI...</code><span data-ui>). This is your</span> <code translate="no">TELEGRAM_BOT_TOKEN</code>.</li>
      <li data-ui><strong data-ui>Start a chat with the bot:</strong> <span data-ui>send it any message (e.g.</span> <code translate="no">/start</code><span data-ui>) so it can message you back.</span></li>
      <li data-ui><strong data-ui>Get your chat ID:</strong> <span data-ui>open this URL in a browser, with</span> <code translate="no">&lt;TOKEN&gt;</code> <span data-ui>replaced by your bot token:</span>
        <pre translate="no"><code>https://api.telegram.org/bot&lt;TOKEN&gt;/getUpdates</code></pre>
        <p data-ui><span data-ui>The number after</span> <code translate="no">"chat":{"id":</code> <span data-ui>is your</span> <code translate="no">TELEGRAM_CHAT_ID</code>.</p>
        <blockquote>
          <p data-ui><strong data-ui>Tip:</strong> <span data-ui>for a group chat, add the bot to the group, send a message there, then call</span> <code translate="no">getUpdates</code>.</p>
        </blockquote>
      </li>
      <li data-ui><span data-ui>In Quasarr, open</span> <strong data-ui>Notifications</strong>.</li>
      <li data-ui><span data-ui>Paste both values into</span> <strong data-ui>Telegram → Bot Token / Chat ID</strong>.</li>
      <li data-ui><span data-ui>Click</span> <strong data-ui>Save Notification Settings</strong><span data-ui>, then</span> <strong data-ui>Send Telegram Test</strong>.</li>
    </ol>
  </details>

  <h4 data-ui>Pushover</h4>
  <details>
    <summary data-ui>Configure Pushover</summary>
    <p data-ui><a href="https://pushover.net" target="_blank" rel="noopener noreferrer" translate="no">Pushover</a> <span data-ui>sends notifications to its iOS, Android and desktop apps. After a 30-day trial, each platform needs a one-time purchase. Up to 10,000 messages a month are free.</span></p>
    <ol>
      <li data-ui><strong data-ui>Get your user key:</strong> <span data-ui>sign up at</span> <a href="https://pushover.net" target="_blank" rel="noopener noreferrer" translate="no">pushover.net</a><span data-ui>, log in and copy the</span> <strong data-ui>User Key</strong> <span data-ui>shown on your dashboard. To notify several people, create a group in Pushover and use its group key instead.</span></li>
      <li data-ui><strong data-ui>Register an application:</strong> <span data-ui>open</span> <a href="https://pushover.net/apps/build" target="_blank" rel="noopener noreferrer" translate="no">pushover.net/apps/build</a><span data-ui>, name it</span> <code translate="no">Quasarr</code> (<span data-ui>an icon is optional</span>), <span data-ui>accept the terms and copy the application's API token.</span></li>
      <li data-ui><strong data-ui>Install the Pushover app</strong> <span data-ui>on your phone or computer and log in, so the device receives messages.</span></li>
      <li data-ui><span data-ui>In Quasarr, open</span> <strong data-ui>Notifications</strong>.</li>
      <li data-ui><span data-ui>Paste the values into</span> <strong data-ui>Pushover → Application API Token</strong> <span data-ui>and</span> <strong data-ui>User or Group Key</strong>. <span data-ui>Both are 30 letters and digits.</span></li>
      <li data-ui><span data-ui>Click</span> <strong data-ui>Save Notification Settings</strong><span data-ui>, then</span> <strong data-ui>Send Pushover Test</strong>.</li>
    </ol>
    <p data-ui><span data-ui>Notifications arrive with their links, and with the poster when one is available.</span> <em data-ui>Silent</em> <span data-ui>notifications use Pushover's lowest priority: they show up in the app without a sound or an alert. The notice that SponsorsHelper was switched off uses high priority, so it sounds even during quiet hours.</span></p>
  </details>
</div>
""")
