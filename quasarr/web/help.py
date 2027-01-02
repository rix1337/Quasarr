# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
"""Built-in Getting-started guide, translated through the client catalogs."""

from quasarr.downloads.packages.presentation import source_emoji, status_legend
from quasarr.providers.html_templates import render_centered_html
from quasarr.web.captcha import PROVIDERS
from quasarr.web.userscript import SCRIPTS

_PYLOAD_SCRIPT = """  <h4 id="pyload-delete-script" data-ui>Delete files with pyLoad</h4>
  <p data-ui><span data-ui>Save this script in pyLoad's settings folder as</span> <code translate="no">scripts/package_deleted/quasarr.sh</code> <span data-ui>and make it executable. pyLoad then deletes the files of a download when you or your apps delete it with its files, as JDownloader and Haul do.</span></p>
  <p data-ui>Automatic cleanup only deletes archives after extraction. It does not replace this script.</p>
  <div class="help-copy">
    <button type="button" class="btn-secondary" id="pyload-script-copy">Copy script</button>
    <p class="group-note" id="pyload-script-status" role="status" aria-live="polite"></p>
  </div>
  <pre translate="no"><code id="pyload-script">#!/bin/sh
LC_ALL=C
case "$4" in "[quasarr-"*"][quasarr-delete]") ;; *) exit 0 ;; esac
case "$3" in /*) name=${3##*/} ;; *) exit 0 ;; esac
case "$name" in Quasarr-*--*) id=${name##*--} ;; *) exit 0 ;; esac
case "$id" in *[!0-9a-f]*) exit 0 ;; esac
if [ "${#id}" -eq 32 ]; then rm -rf -- "$3"; fi</code></pre>
<script defer src="/static/help.js"></script>
"""

_SITES = """  <h3 id="sites" data-ui>Sites</h3>
  <p data-ui>Quasarr needs at least one site to start. It does not provide or endorse any sources.</p>

  <h4 id="adding-sites" data-ui>Adding sites</h4>
  <p data-ui><span data-ui>Add the addresses of the sites you use under</span> <a href="/sites"><strong data-ui>Sites</strong></a> <span data-ui>in the web UI, one per line, or load a list from a URL. Lines such as</span> <code translate="no">xy = example.org</code> <span data-ui>work too. Quasarr opens each site, tells you which built-in reader matches it and adds them in one go. Sites that need your login ask for it right in the list.</span></p>

  <h4 data-ui>Teach Quasarr to read a site</h4>
  <p data-ui><span data-ui>When no built-in reader matches an address, Quasarr says so and offers</span> <strong data-ui>Teach Quasarr to read it</strong><span data-ui>: a guided setup for experienced users that works on desktop and phones and needs no code.</span></p>
  <ol>
    <li data-ui><strong data-ui>Site:</strong> <span data-ui>address, a name and the language of its releases, read from the site. You can also import a reader someone shared.</span></li>
    <li data-ui><strong data-ui>Feed:</strong> <span data-ui>Quasarr finds the page for each kind in the site menu, uses its RSS feed when the page offers one, picks the release block and the release name, link, size and date, and tests every page. A kind that reads nothing is left out. A preview shows what it read; pick a dropdown entry or click the page to change it.</span></li>
    <li data-ui><strong data-ui>Search:</strong> <span data-ui>Quasarr finds the site's search and tests it with each kind's newest release, by IMDb ID or, when the site cannot find IDs, by title. When results only link to posts, Quasarr opens the posts. When the search misses a kind, Quasarr tries that kind's own section and the site's other search addresses. Results laid out differently from the feed get their own fields.</span></li>
    <li data-ui><strong data-ui>Downloads:</strong> <span data-ui>Quasarr opens a release page and frames its download or crypter links. When there are none, the site needs a userscript.</span></li>
    <li data-ui><strong data-ui>Save:</strong> <span data-ui>a summary of everything set up, with each kind's search test, and the reader to export.</span></li>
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
  <p data-ui><span data-ui>Once a site of your own reads its newest releases and finds what you search for,</span> <a href="/sites"><strong data-ui>Share</strong></a> <span data-ui>on the sites page turns it into a reader. The address is never part of it. Others can import it under</span> <strong data-ui>Teach Quasarr to read it</strong>. <span data-ui>If it works reliably for you, please open a pull request so the site becomes built-in for everyone.</span></p>

  <h4 data-ui>Changing a built-in site</h4>
  <p data-ui><span data-ui>When a site changes and an update is not out yet, experienced users can change its reader under</span> <a href="/sites"><strong data-ui>Sites → Edit</strong></a>. <span data-ui>It opens in the same editor as sites you set up yourself, with each step tested before you save, and its reader as JSON on the last step. Steps a site runs in Quasarr's own code cannot change; you can change the addresses that code requests.</span></p>
  <p data-ui>A changed site is yours to maintain, and issues about it are not supported. Reset it to the shipped version before you report a problem. Resetting keeps the site and only undoes your changes.</p>

  <h4 data-ui>Address rules</h4>
  <p data-ui>Quasarr refuses addresses of link protection services (such as FileCrypt) and file hosters. Those are where downloads end up, not sites that list releases.</p>
"""


def pyload_script_hint():
    """Point both pyLoad forms to the script. The new tab keeps what was entered."""
    return """
        <div class="setup-alert">
            <p data-ui>pyLoad needs a script to delete downloaded files when a download is removed. Without it, the files stay on disk.</p>
            <p data-ui>Automatic cleanup only deletes archives after extraction. It does not replace this script.</p>
            <a href="/help#pyload-delete-script" target="_blank" rel="noopener" data-ui>Open the script in a new tab</a>
        </div>
    """


def render_pyload_script():
    """Only the script: the rest of the guide links to pages setup does not serve."""
    return render_centered_html(
        '<link rel="stylesheet" href="/static/help.css"><div class="groups help">'
        + _PYLOAD_SCRIPT
        + "</div>"
    )


def render_sites_help():
    """Only the part about sites, whose page is the start page during setup."""
    return render_centered_html(
        '<link rel="stylesheet" href="/static/help.css"><div class="groups help">'
        + _SITES.replace('href="/sites"', 'href="/"')
        + "</div>"
    )


def _status_symbols():
    return "".join(
        f"      <li>{emoji} "
        + " / ".join(f"<span data-ui>{label}</span>" for label in labels)
        + "</li>\n"
        for emoji, labels in status_legend().items()
    )


def _userscript_links(hostnames):
    """Link the userscripts that work now: some contain the address of a site."""
    names = [
        name
        for name, sites in SCRIPTS.items()
        if not sites or any(hostnames.get(site) for site in sites)
    ]
    return "".join(
        f'    <li><a href="/captcha/{name}.user.js" target="_blank" '
        f'rel="noopener noreferrer" translate="no">{PROVIDERS[name]}</a></li>\n'
        for name in names
    )


def render_help(hostnames):
    return render_centered_html(
        """
<link rel="stylesheet" href="/static/dashboard.css">
<link rel="stylesheet" href="/static/help.css">
<div class="dash groups help">
  <h2 class="dash-title" data-ui>Help</h2>

  <p data-ui>Your apps use Quasarr as an indexer and download client. Quasarr finds the releases on your sites and hands their links to JDownloader, Haul or pyLoad, which downloads the files for your apps to import.</p>
  <a class="help-diagram" href="/static/images/architecture.svg" target="_blank" rel="noopener">
    <img src="/static/images/architecture.svg" width="1120" height="744" alt="Quasarr architecture: your apps use Quasarr as a Newznab indexer and a SABnzbd download client. Quasarr searches your sites and sends the chosen links to JDownloader, Haul or pyLoad, which saves the files to your download folder for your app to import. Links with a CAPTCHA are solved in your browser, or automatically for monthly sponsors and contributors.">
    <span class="help-flow">
      <span><strong translate="no">Radarr · Sonarr · Lidarr · Magazarr</strong><span data-ui>Search and request a download</span></span>
      <span><strong translate="no">Quasarr</strong><span data-ui>Searches your sites and sends the links</span></span>
      <span><strong translate="no">JDownloader · Haul · pyLoad</strong><span data-ui>The selected downloader saves the files</span></span>
      <span><strong data-ui>Shared download folder</strong><span data-ui>Your app imports the files from here</span></span>
    </span>
    <span class="help-diagram-note" data-ui>Open the full diagram</span>
  </a>

  <ol>
    <li data-ui><span data-ui>Set up and run</span> <a href="https://jdownloader.org/download/index" target="_blank" rel="noopener noreferrer" translate="no">JDownloader 2</a>, <a href="https://github.com/firsttris/haul" target="_blank" rel="noopener noreferrer" translate="no">Haul</a> <span data-ui>or</span> <a href="https://github.com/pyload/pyload" target="_blank" rel="noopener noreferrer" translate="no">pyLoad-ng</a>.</li>
    <li data-ui><span data-ui>Run Quasarr, preferably with</span> <a href="#docker" translate="no">Docker</a>.</li>
    <li data-ui>Open the web UI and follow the setup: your downloader, then at least one site.</li>
    <li data-ui><span data-ui>Add Quasarr to</span> <a href="#radarr--sonarr--lidarr" translate="no">Radarr / Sonarr</a>, <a href="#lidarr" translate="no">Lidarr</a>, <a href="#prowlarr" translate="no">Prowlarr</a> <span data-ui>or</span> <a href="#magazarr" translate="no">Magazarr</a>.</li>
  </ol>

  <blockquote>
    <p data-ui><strong data-ui>Finding your Quasarr URL and API key</strong></p>
    <p data-ui><span data-ui>The console output shows both under</span> <strong data-ui>API Information</strong>. <span data-ui>In the web UI, open</span> <a href="/settings/arr-connection"><strong data-ui>Settings → Add Quasarr to your apps</strong></a>.</p>
  </blockquote>

  <blockquote>
    <p data-ui><strong data-ui>Authentication</strong> <span data-ui>is enabled automatically in Docker.</span></p>
    <ul>
      <li data-ui>🔐 <span data-ui>Set</span> <code translate="no">USER</code> <span data-ui>and</span> <code translate="no">PASS</code> <span data-ui>to enable form-based login (30-day session).</span></li>
      <li data-ui>🔑 <span data-ui>Set</span> <code translate="no">AUTH=basic</code> <span data-ui>to use HTTP Basic Authentication instead.</span></li>
    </ul>
  </blockquote>

"""
        + _SITES
        + """  <h3 data-ui>Community resources</h3>
  <p data-ui>These resources are independent and are not affiliated with Quasarr.</p>
  <ul>
    <li><a href="https://quasarr-hostnames.pages.dev" target="_blank" rel="noopener noreferrer" data-ui>Community hostname guide</a></li>
    <li><a href="https://pastebin.com/search?q=hostnames+quasarr" target="_blank" rel="noopener noreferrer" data-ui>Pastebin search</a> (<span data-ui>login required</span>)</li>
  </ul>

  <h3 id="recommended-services" data-ui>Recommended services</h3>
  <p data-ui>These multihosters support Quasarr.</p>
  <ul>
    <li><a href="/go/ls" target="_blank" rel="sponsored noopener noreferrer" translate="no">LinkSnappy</a> — <span data-ui>Fast premium downloads</span></li>
    <li><a href="/go/dl" target="_blank" rel="sponsored noopener noreferrer" translate="no">Debrid-Link</a> — <span data-ui>Fallback multihoster</span></li>
  </ul>

  <p id="browser-checks" data-ui>The Quasarr Docker image includes a browser for sites that show a browser check. Native installs can use sites that work without the browser.</p>

  <h3 id="captchas-and-protected-links" data-ui>CAPTCHAs and protected links</h3>
  <h4 data-ui>Automatic CAPTCHA solving</h4>
  <p data-ui>Monthly sponsors and contributors can enable automatic CAPTCHA solving in Settings.</p>
  <p data-ui>Contributors get 365 days of access from their latest contribution merged into Quasarr’s main branch.</p>
  <p data-ui>GitHub sign-in and automatic CAPTCHA solving need the official Quasarr Docker image.</p>
  <ol>
    <li><a href="/settings/github" data-ui>Open CAPTCHA solving settings</a> <span data-ui>and select Sign in to GitHub.</span></li>
    <li data-ui>Enter the displayed code on GitHub and approve access. Quasarr detects the approval and saves your token in encrypted settings.</li>
    <li data-ui>Save a valid 2Captcha API key on the same page and keep its balance above zero.</li>
  </ol>
  <h4 data-ui>Manual CAPTCHA solving with Tampermonkey</h4>
  <p data-ui><span data-ui>Solve waiting CAPTCHAs in your browser from</span> <a href="/captcha"><strong data-ui>CAPTCHAs</strong></a><span data-ui>, or from the CAPTCHA link in the console or a notification.</span></p>
  <p data-ui><span data-ui>Install</span> <a href="https://www.tampermonkey.net/" target="_blank" rel="noopener noreferrer" translate="no">Tampermonkey</a> <span data-ui>and the matching Quasarr userscript. The CAPTCHA page guides you through installing both once. You solve the CAPTCHA on the crypter's own page, and the userscript sends the links back to Quasarr. The shipped userscripts are obfuscated, which makes it harder for crypters to detect and block them.</span></p>
  <p id="userscripts" data-ui>You can also install the userscripts here, for example in a new browser:</p>
  <ul>
"""
        + _userscript_links(hostnames)
        + """  </ul>
  <p data-ui><span data-ui>If a crypter stops working for a while, switch it off under</span> <a href="/settings/crypters"><strong data-ui>Settings → Link protection services</strong></a>. <span data-ui>New grabs that only have links from it then fail, so your app can try another release instead of stalling.</span></p>

  <h3 id="downloader" data-ui>Downloader</h3>
  <p data-ui>Quasarr works with JDownloader, Haul and pyLoad. Choose one during setup and switch at any time in Settings. Quasarr only uses the selected one, so let running downloads finish before you switch.</p>

  <h4 id="jdownloader" translate="no">JDownloader</h4>
  <blockquote>
    <p data-ui><span aria-hidden="true">⚠️</span> <span data-ui>If using Docker:</span></p>
    <p data-ui><span data-ui>JDownloader's download path must be available to Radarr/Sonarr/Lidarr/Magazarr with</span> <strong data-ui>identical internal and external path mappings</strong>. <span data-ui>Matching only the external path is not enough.</span></p>
  </blockquote>
  <ol>
    <li data-ui><span data-ui>Start JDownloader and connect it to</span> <a href="https://my.jdownloader.org" target="_blank" rel="noopener noreferrer" translate="no">My JDownloader</a>.</li>
    <li data-ui><span data-ui>Enter your My JDownloader credentials during Quasarr setup. To change them later, open</span> <a href="/settings/downloader?client=jdownloader"><strong data-ui>Settings → Downloader</strong></a>.</li>
  </ol>

  <details>
    <summary data-ui>Fresh install recommended</summary>
    <p data-ui>Consider a fresh JDownloader instance. Quasarr changes JDownloader's settings for the Radarr/Sonarr/Lidarr/Magazarr integration.</p>
  </details>

  <h4 id="haul" translate="no">Haul</h4>
  <ol>
    <li data-ui>Haul extracts the downloads from Quasarr and deletes their archives. Your other downloads in Haul keep your settings.</li>
    <li data-ui>You need Haul 0.1.27 or newer with an archive extractor. Its Docker image includes one.</li>
    <li data-ui><span data-ui>Enter Haul's base URL and API token during Quasarr setup. To change them later, open</span> <a href="/settings/downloader?client=haul"><strong data-ui>Settings → Downloader</strong></a>.</li>
    <li data-ui>Your apps must see Haul's completed folder under the same path as Haul.</li>
  </ol>

  <h4 id="pyload" translate="no">pyLoad</h4>
  <blockquote>
    <p data-ui><span aria-hidden="true">⚠️</span> <span data-ui>Quasarr needs pyLoad-ng 0.5 with an API key. pyLoad 0.4 is not supported.</span></p>
  </blockquote>
  <ol>
    <li data-ui>When you use pyLoad, Quasarr turns on automatic extraction and the deletion of extracted archives. This affects every download in that pyLoad instance, not only those from Quasarr.</li>
    <li data-ui><span data-ui>Create an API key in pyLoad under</span> <code translate="no">Settings → Users → Manage API Keys</code>. <span data-ui>A user who is not an administrator needs these permissions:</span> <code translate="no">List, Add, Modify, Delete, Settings</code>.</li>
    <li data-ui><span data-ui>Enter pyLoad's base URL and API key during Quasarr setup. To change them later, open</span> <a href="/settings/downloader?client=pyload"><strong data-ui>Settings → Downloader</strong></a>.</li>
    <li data-ui>Your apps must see pyLoad's download folder under the same path as pyLoad.</li>
  </ol>
  <details>
    <summary data-ui>What works differently with pyLoad</summary>
    <ul>
      <li data-ui>pyLoad checks most links only when it downloads them. If a mirror turns out to be offline, Quasarr starts the next one.</li>
      <li data-ui>pyLoad does not report failed extractions. The download then counts as completed, but your app finds nothing to import.</li>
      <li data-ui>pyLoad has one password per package. If a release has one for its archives and one for its links, Quasarr uses the archive password.</li>
      <li data-ui>Links to folders of a file hoster are skipped.</li>
      <li data-ui>pyLoad cannot delete files through its API. Without the script below, they stay when a download is deleted, and you clean them up yourself.</li>
    </ul>
  </details>
"""
        + _PYLOAD_SCRIPT
        + """
  <h3 data-ui>Categories and mirrors</h3>
  <p data-ui><span data-ui>Manage them under</span> <a href="/categories"><strong data-ui>Categories</strong></a>.</p>
  <ul>
    <li data-ui><strong data-ui>Download categories</strong> <span data-ui>organize your downloads. In each one you can allow only certain mirrors; a download then fails when the release is on none of them. Quasarr uses every allowed mirror in the order you set, so the first one is tried first, also when you solve a CAPTCHA. This affects the</span> <strong data-ui>Quasarr download client</strong> <span data-ui>in your apps, not search results.</span></li>
    <li data-ui><strong data-ui>Search categories</strong> <span data-ui>can be limited to certain sites. Only those sites are then searched for that category. This affects the</span> <strong data-ui>Quasarr indexer</strong> <span data-ui>in your apps.</span></li>
  </ul>

  <h3 id="radarr--sonarr--lidarr" translate="no">Radarr / Sonarr</h3>
  <blockquote>
    <p data-ui><strong data-ui>Recommended: the images with direct downloads (DDL)</strong></p>
    <p data-ui><span data-ui>Use the Docker images from</span> <a href="https://github.com/rix1337/arr-ddl" target="_blank" rel="noopener noreferrer" translate="no">arr-ddl</a> <span data-ui>instead of the official ones. They add direct downloads to Radarr and Sonarr, so Quasarr no longer has to pose as Usenet there. Release titles stay clean, and a waiting CAPTCHA shows as a warning with a link in the queue.</span></p>
    <p data-ui>The Radarr and Sonarr teams do not maintain these images. Please report problems with them in the arr-ddl project.</p>
  </blockquote>
  <table>
    <thead>
      <tr><th data-ui>App</th><th data-ui>Docker image</th></tr>
    </thead>
    <tbody>
      <tr><td class="app-name" translate="no">Radarr</td><td><code translate="no">ghcr.io/rix1337/radarr-ddl:latest</code></td></tr>
      <tr><td class="app-name" translate="no">Sonarr</td><td><code translate="no">ghcr.io/rix1337/sonarr-ddl:latest</code></td></tr>
    </tbody>
  </table>
  <ol>
    <li data-ui>Change the image of your linuxserver.io container to the one in the table. Volumes, ports and variables stay the same.</li>
    <li data-ui>Open Settings → Download Clients and add DDL API with the host, port and API key of Quasarr. Keep the preset category.</li>
    <li data-ui>Open Settings → Indexers and add DDL API with your Quasarr URL and the same API key.</li>
    <li data-ui>If the app already used Quasarr, let its running downloads finish. Then delete the old Newznab indexer and SABnzbd download client.</li>
  </ol>

  <h4 id="sonarr-anime" data-ui>Anime in Sonarr</h4>
  <p data-ui>Set the series type of all shows in Sonarr to Standard, including anime. Quasarr does not support the Anime series type.</p>
  <p data-ui>With the Anime series type, Sonarr may miss releases and season packs.</p>

  <h3 id="lidarr" translate="no">Lidarr</h3>
  <p data-ui><span data-ui>There is no image with direct downloads for Lidarr. Add Quasarr there as both a</span> <strong data-ui>Newznab Indexer</strong> <span data-ui>and a</span> <strong data-ui>SABnzbd Download Client</strong> <span data-ui>with your Quasarr URL and API key.</span></p>
  <p data-ui><span data-ui>Set a category in the</span> <strong data-ui>SABnzbd Download Client</strong> (<span data-ui>default:</span> <code translate="no">music</code>).</p>

  <details>
    <summary data-ui>Show download status in Lidarr</summary>
    <p data-ui><strong data-ui>Activity → Queue → Options</strong> → <span data-ui>enable</span> <code translate="no">Release Title</code>.</p>
    <p data-ui>Each title in the queue starts with a symbol for its status:</p>
    <ul>
"""
        + _status_symbols()
        + """    </ul>
  </details>

  <details>
    <summary data-ui>Custom formats and the source of a release</summary>
    <p data-ui><span data-ui>Search results start with the two characters of their site as symbols, for example</span> <span translate="no">"""
        + source_emoji("ab")
        + """</span> <span data-ui>for</span> <code translate="no">AB</code>.</p>
    <ul>
      <li data-ui>Custom formats by release group work as usual.</li>
      <li data-ui>To score releases by site, copy the symbols from a search result into a custom format of the type Release Title.</li>
    </ul>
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
  <p data-ui><a href="https://github.com/rix1337/Magazarr" target="_blank" rel="noopener noreferrer" translate="no">Magazarr</a> <span data-ui>is the magazine companion for Quasarr. It keeps your magazine list, searches Quasarr, sends selected releases to Quasarr for download, imports completed PDFs from your download folder and serves your library through OPDS.</span></p>

  <details>
    <summary data-ui>Configure Magazarr</summary>
    <p data-ui><span data-ui>Run Magazarr and open</span> <code translate="no">http://127.0.0.1:8090</code>:</p>
    <pre translate="no"><code>docker run -d \
  --name="Magazarr" \
  -p 8090:8090 \
  -v /path/to/magazarr-config:/config:rw \
  -v /path/to/magazine-library:/library:rw \
  -v /path/to/downloads:/output:rw \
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
        <tr><td data-ui>Library directory</td><td data-ui><code translate="no">/library</code><span data-ui>, or wherever Magazarr should store imported PDFs</span></td></tr>
      </tbody>
    </table>
    <p data-ui>Magazarr imports the PDF and cleans up the completed package folder.</p>
  </details>

  <h3 id="docker" data-ui>Docker</h3>
  <pre translate="no"><code>docker run -d --name quasarr -p 8080:8080 -v quasarr-config:/config ghcr.io/rix1337/quasarr:latest</code></pre>
  <p data-ui>On a new installation, sign in as admin with the password in the first startup log. If the log is gone, read the password file:</p>
  <pre translate="no"><code>docker exec quasarr cat /config/admin-password</code></pre>
  <p data-ui>Enter the address your integrations use to reach Quasarr when setup asks for it.</p>
  <p data-ui>When upgrading, reuse your existing Quasarr config volume to keep the API key, sites and download state. Sign in to GitHub from Quasarr to enable automatic CAPTCHA solving on this installation.</p>
  <table>
    <thead>
      <tr><th data-ui>Parameter</th><th data-ui>Description</th></tr>
    </thead>
    <tbody>
      <tr><td data-ui><code translate="no">INTERNAL_ADDRESS</code></td><td data-ui><span data-ui>Overrides the address saved during setup.</span> <strong data-ui>Include the port.</strong></td></tr>
      <tr><td data-ui><code translate="no">EXTERNAL_ADDRESS</code></td><td data-ui>Optional. External URL, for example behind a reverse proxy. Always protect it with authentication.</td></tr>
      <tr><td data-ui><code translate="no">USER</code> / <code translate="no">PASS</code></td><td data-ui>Override the generated login for the web UI.</td></tr>
      <tr><td data-ui><code translate="no">AUTH</code></td><td data-ui><span data-ui>Authentication mode:</span> <code translate="no">form</code> <span data-ui>or</span> <code translate="no">basic</code>.</td></tr>
      <tr><td data-ui><code translate="no">TZ</code></td><td data-ui>Timezone. A wrong value can cause HTTPS/SSL errors.</td></tr>
      <tr><td data-ui><code translate="no">QUASARR_LANGUAGE</code></td><td data-ui><span data-ui>CLI and log language. Defaults to</span> <code translate="no">auto</code><span data-ui>, which uses</span> <code translate="no">TZ</code> <span data-ui>and falls back to English. Set</span> <code translate="no">en</code>, <code translate="no">de</code>, <code translate="no">fr</code>, <code translate="no">es</code>, <code translate="no">it</code>, <code translate="no">pt</code>, <code translate="no">ru</code>, <code translate="no">uk</code> <span data-ui>or</span> <code translate="no">zh</code> <span data-ui>to override it.</span></td></tr>
    </tbody>
  </table>
  <p data-ui><span data-ui>Keep</span> <code translate="no">/config</code> <span data-ui>on persistent storage. It holds your settings, including your own sites.</span></p>

  <h3 data-ui>Notifications</h3>
  <p data-ui><span data-ui>Quasarr notifies you through Discord, Telegram, Pushover or Slack. Configure them under</span> <a href="/settings/notifications"><strong data-ui>Settings → Notifications</strong></a><span data-ui>: set provider credentials and choose which notifications each provider gets.</span> <em data-ui>Silent</em> <span data-ui>notifications play no sound.</span></p>

  <h4 data-ui>Discord</h4>
  <details>
    <summary data-ui>Configure Discord</summary>
    <ol>
      <li data-ui><span data-ui>In your Discord server, open</span> <strong data-ui>Server Settings → Integrations → Webhooks</strong>.</li>
      <li data-ui><span data-ui>Click</span> <strong data-ui>New Webhook</strong><span data-ui>, choose the target channel and copy the</span> <strong data-ui>Webhook URL</strong>.</li>
      <li data-ui><span data-ui>In Quasarr, open</span> <a href="/settings/notifications"><strong data-ui>Notifications</strong></a>.</li>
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
      <li data-ui><span data-ui>In Quasarr, open</span> <a href="/settings/notifications"><strong data-ui>Notifications</strong></a>.</li>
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
      <li data-ui><span data-ui>In Quasarr, open</span> <a href="/settings/notifications"><strong data-ui>Notifications</strong></a>.</li>
      <li data-ui><span data-ui>Paste the values into</span> <strong data-ui>Pushover → Application API Token</strong> <span data-ui>and</span> <strong data-ui>User or Group Key</strong>. <span data-ui>Both are 30 letters and digits.</span></li>
      <li data-ui><span data-ui>Click</span> <strong data-ui>Save Notification Settings</strong><span data-ui>, then</span> <strong data-ui>Send Pushover Test</strong>.</li>
    </ol>
    <p data-ui><span data-ui>Notifications arrive with their links, and with the poster when one is available.</span> <em data-ui>Silent</em> <span data-ui>notifications use Pushover's lowest priority: they show up in the app without a sound or an alert.</span></p>
  </details>

  <h4 data-ui>Slack</h4>
  <details>
    <summary data-ui>Configure Slack</summary>
    <ol>
      <li data-ui><span data-ui>Create a Slack app at</span> <a href="https://api.slack.com/apps" target="_blank" rel="noopener noreferrer" translate="no">api.slack.com/apps</a>.</li>
      <li data-ui>Under OAuth &amp; Permissions, add the chat:write bot scope and install the app to your workspace.</li>
      <li data-ui>Invite the bot to the target channel and copy the channel ID from the channel details.</li>
      <li><span data-ui>Copy the Bot User OAuth Token and enter it with the Channel ID under</span> <span data-ui>Settings → Notifications</span><span translate="no"> → Slack.</span></li>
      <li><span data-ui>Click</span> <strong data-ui>Test and turn on</strong> <span data-ui>to send a test message.</span></li>
    </ol>
  </details>
</div>
"""
    )
