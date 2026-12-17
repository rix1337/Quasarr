# Quasarr

Quasarr connects JDownloader2 to Radarr, Sonarr, Lidarr, and Magazarr through Newznab and SABnzbd interfaces.

```sh
docker run -d --name quasarr \
  -p 8080:8080 \
  -v quasarr-config:/config \
  ghcr.io/rix1337/quasarr:latest
```

Open port 8080, sign in as `admin` with the password from `docker exec quasarr cat /config/admin-password`, and follow setup. Find integration instructions under **Help**.

## Automated CAPTCHA solving

[Monthly GitHub sponsors](https://github.com/users/rix1337/sponsorship) get access while their sponsorship is active. Contributors get 365 days of access from their latest contribution merged into Quasarr’s main branch. Sign in under **Settings → GitHub account**.
