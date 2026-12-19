<img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/Quasarr.png" alt="Quasarr" width="96">

# Quasarr

Quasarr emulates a Newznab indexer and a SABnzbd download client so Radarr, Sonarr, Lidarr, and Magazarr can find releases and send them to JDownloader. It handles CAPTCHA-protected links, too. No NZBs, no torrents.

<a href="https://raw.githubusercontent.com/rix1337/Quasarr/main/quasarr/web/static/images/architecture.svg"><img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/quasarr/web/static/images/architecture.svg" alt="Quasarr architecture: your apps use Quasarr as a Newznab indexer and a SABnzbd download client. Quasarr searches your sites and sends the chosen links to JDownloader, which saves the files to your download folder for your app to import. Links with a CAPTCHA are solved in your browser, or automatically for monthly sponsors and contributors." width="100%"></a>

Quasarr solves all CAPTCHAs automatically. [Monthly sponsors](https://github.com/users/rix1337/sponsorship) and contributors can enable automatic solving under **Settings → CAPTCHA solving**. Contributors get a year of access from their latest contribution merged into main.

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

## Native API

Quasarr implements the [DDL API v1](docs/ddl-api.md), an open JSON API for direct download (DDL) servers, at `/api/v1`. The Newznab and SABnzbd APIs keep answering at `/api` and `/download/`, unchanged. Both use the same API key; the DDL API takes it in the `X-Api-Key` header. It returns releases with stable IDs and downloads with explicit states, including CAPTCHAs waiting to be solved.

DDL API support in Sonarr and Radarr is a proposed upstream change and not released yet. Until it is, keep using Quasarr as a Newznab indexer and SABnzbd download client there.

- [DDL API v1 specification](docs/ddl-api.md) and [OpenAPI file](docs/ddl-api.openapi.yaml)
- [Quasarr native API guide](docs/native-api.md)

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
