<img src="https://raw.githubusercontent.com/rix1337/Quasarr/main/Quasarr.png" alt="Quasarr" width="96">

# Quasarr

Search across dozens of built-in sites from Radarr, Sonarr, Lidarr or Magazarr and let JDownloader 2 handle the downloads. Missing a site? Add it with the built-in template editor, no Python required.

Quasarr solves all CAPTCHAs automatically. [Monthly sponsors](https://github.com/users/rix1337/sponsorship) and contributors can enable automatic solving under **Settings → CAPTCHA solving**. Contributors get a year of access from their latest contribution merged into main.

```sh
docker run -d --name quasarr --restart unless-stopped \
  -p 8080:8080 -v quasarr-config:/config \
  ghcr.io/rix1337/quasarr:latest
```

Open the Quasarr WebUI from your Docker host’s container manager, or visit `http://<docker-host>:8080` using the host’s IP address or hostname. If you published a different host port, use that port instead. For a fresh install, use `admin` and the password shown in the first startup log. See **Help** for setup and integrations.

To change your Docker login, set the container’s `USER` environment variable for the username and `PASS` for the password. Recreate the container with the same config volume. You can set `USER` alone to keep using the automatically generated password. For older installs that still allow passwordless access, set both variables to enable login.
