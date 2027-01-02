---
title: Direct download support for Sonarr and Radarr ships as a source patch rebuilt on every stock image
date: 2027-01-02
author: Quasarr
touches:
  - quasarr/web/help.py
---

## Decided
Upstream declined other protocols, so the feature is kept as new source files plus small hook patches. For each stock linuxserver image, the matching upstream release tag is patched and compiled, and only the changed libraries, texts and web UI are laid over that exact image. Upstream releases are noticed by polling, because GitHub does not send events for releases in someone else's repository.
The database change uses a very high migration number, so it can never take a number upstream will use later.

## Tried and ruled out
- Keeping the fork's own migration numbers: upstream later used the same number. A test upgrade then silently skipped upstream's change and its column was missing.
- A runtime plugin or container mod that loads an extra library: the stock apps delete indexers and clients they do not know at start, and the protocol is a fixed list in the core.
- Shipping a whole forked build: it would drop the stock image's own packaging and updates.

## Watch out
- Going back to the stock image removes the direct download indexers and clients from the settings, because stock deletes providers it does not know. The rest of the database keeps working.
- The stable Sonarr image is still version 4, while the fork's work was written for version 5. Both need their own hook patches.
- Version 4's build image is based on a Debian release whose package downloads are gone, so the SQLite library for its tests is copied from another image.

The help page recommends these images for Radarr and Sonarr and describes only their setup. Lidarr has no such image and keeps the Newznab and SABnzbd setup.
