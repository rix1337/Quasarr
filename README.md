<img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/Quasarr.png" alt="Quasarr" width="96">

# Quasarr

Quasarr emulates a Newznab indexer and a SABnzbd download client so Radarr, Sonarr, Lidarr, and Magazarr can find releases and send them to JDownloader. It handles CAPTCHA-protected links, too. No NZBs, no torrents.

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
