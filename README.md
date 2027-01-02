<img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/Quasarr.png" alt="Quasarr" width="96">

# Quasarr

Quasarr connects Radarr, Sonarr, Lidarr, and Magazarr to direct download (DDL) sites. It finds releases on the sites you add and sends them to [JDownloader](https://jdownloader.org), [Haul](https://github.com/firsttris/haul), or [pyLoad](https://github.com/pyload/pyload). It handles CAPTCHA-protected links, too. No NZBs, no torrents.

For Radarr and Sonarr, use the [arr-ddl](https://github.com/rix1337/arr-ddl) Docker images, which have direct downloads built in. Other apps connect to Quasarr as a Newznab indexer and a SABnzbd download client.

<a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/quasarr/web/static/images/architecture.svg"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/quasarr/web/static/images/architecture.svg" alt="Quasarr architecture: your apps use Quasarr as a Newznab indexer and a SABnzbd download client. Quasarr searches your sites and sends the chosen links to JDownloader, Haul or pyLoad, which saves the files to your download folder for your app to import. Links with a CAPTCHA are solved in your browser, or automatically for monthly sponsors and contributors." width="100%"></a>

Your downloader saves the files to a folder your app can import from. Use the same path in both. Quasarr only needs API access to the downloader.

You can solve CAPTCHAs in your browser with the Quasarr userscript. [Monthly sponsors](https://github.com/users/rix1337/sponsorship) and contributors can enable automatic solving under **Settings → CAPTCHA solving**. Contributors get a year of access from their latest contribution merged into main.

```sh
docker run -d --name quasarr --restart unless-stopped \
  -p 8080:8080 -v quasarr-config:/config \
  ghcr.io/rix1337/quasarr:latest
```

Open `http://<docker-host>:8080` in your browser. If you changed the port mapping, use the published host port.

Set these environment variables on the container to customize the login.

- `USER` sets the username (default `admin`).
- `PASS` sets the password. If unset, use the password printed in the first startup log.

Open **Help** in Quasarr for setup and integrations.

## Screenshots

<p>
  <a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/overview-desktop.webp"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/overview-desktop.webp" alt="Overview: status of Quasarr, JDownloader, sites, CAPTCHAs and your apps (desktop)" width="75%"></a>
  <a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/overview-mobile.webp"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/overview-mobile.webp" alt="Overview: status of Quasarr, JDownloader, sites, CAPTCHAs and your apps (mobile)" width="23%"></a>
</p>

<p>
  <a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/packages-desktop.webp"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/packages-desktop.webp" alt="Packages: downloads in progress and recent history (desktop)" width="75%"></a>
  <a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/packages-mobile.webp"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/packages-mobile.webp" alt="Packages: downloads in progress and recent history (mobile)" width="23%"></a>
</p>

<p>
  <a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/statistics-desktop.webp"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/statistics-desktop.webp" alt="Statistics: downloads, CAPTCHAs and site availability over 30 days (desktop)" width="75%"></a>
  <a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/statistics-mobile.webp"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/.github/assets/statistics-mobile.webp" alt="Statistics: downloads, CAPTCHAs and site availability over 30 days (mobile)" width="23%"></a>
</p>
