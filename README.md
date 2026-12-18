<img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/Quasarr.png" alt="Quasarr" width="96">

# Quasarr

Search across dozens of built-in sites from Radarr, Sonarr, Lidarr or Magazarr and let JDownloader 2 handle the downloads. Missing a site? Add it with the built-in template editor, no Python required.

Quasarr solves all CAPTCHAs automatically. [Monthly sponsors](https://github.com/users/rix1337/sponsorship) and contributors can enable automatic solving under **Settings → CAPTCHA solving**. Contributors get a year of access from their latest contribution merged into main.

```sh
docker run -d --name quasarr --restart unless-stopped \
  -p 8080:8080 -v quasarr-config:/config \
  ghcr.io/rix1337/quasarr:latest
```

Open [Quasarr](http://localhost:8080) and sign in. For a fresh install, use `admin` and the password shown in the first startup log. You can change the password later by setting `PASS` and recreating the container with the same config volume. See **Help** for setup and integrations.
