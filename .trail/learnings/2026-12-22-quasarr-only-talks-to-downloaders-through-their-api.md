---
title: Quasarr deletes downloaded files, but only through the downloader's API
author: Quasarr
date: 2026-12-22
touches:
  - quasarr/downloads/backends/pyload.py
  - quasarr/downloads/backends/pyload_http.py
  - quasarr/downloads/backends/haul.py
  - quasarr/web/help.py
  - DOWNLOADER-SPEC.md
---

## Decided
Quasarr only works through a downloader's API and never mounts its folders. Deleting files is part of the job: every downloader has to match JDownloader there, and pyLoad as well as its API allows.

Why: The owner wants the concerns separated. Quasarr finds releases and hands over links, the downloader downloads, extracts and deletes when asked, and the apps import.

For pyLoad this means that a release with archives counts as complete once all links are loaded and pyLoad has extracted nothing for a while. It reports no failed extraction, so the app is the one that finds nothing to import.

pyLoad's API has no call that deletes files. It does run scripts after a package is deleted and hands them the folder and the package password. So Quasarr marks the password before it deletes the package, and an optional script from the help page deletes the folder inside pyLoad.

Quasarr sets the options it needs in the selected downloader itself, as it always did in JDownloader, so that the user has nothing to configure there. It changes only what downloads without a user depend on, and leaves the rest alone. Overwriting files in pyLoad is left alone on purpose: it applies to the user's own downloads too.

Haul is the exception: each package brings its own extraction options, so Quasarr never changes Haul's settings. Older Haul versions are refused instead of supported, because no release of Quasarr ever worked with them. Quasarr also takes the package state and time left from Haul instead of working them out.

Only pyLoad-ng (Python 3) is supported. The old Python 2 version has no API keys and is no longer maintained.

## Tried and ruled out
- Listing the needed pyLoad and Haul settings on the help page. The owner wants no user interaction there.
- Leaving file deletion out for Haul and pyLoad. That misread "no mounts" as "no deletion" and would have been a regression.
- Mounting pyLoad's download folder into Quasarr to see whether archives are gone and to delete files, first with write access and then read-only. The owner rejected both, because it reaches into another tool.
- Reading the extraction result from the pyLoad log. Its wording is translated and has no package ID.
- The newer bulk endpoints of the development branch. Released images do not have them, so only the older camel case names are used.

## Watch out
- pyLoad answers 100 requests per minute and address, and the health check counts too. Share reads between polls. Only a grab may wait for the limit. A poll that sleeps blocks the queue request of the apps, so it leaves refused steps to the next poll. Never count time on a repeated old read.
- GET calls must not send a JSON content type, or pyLoad answers 500.
- An unknown package is also a 500.
- Extraction runs one package at a time. Measure a stalled one only while pyLoad processes nothing.
- Haul and pyLoad keep every password that opened an archive and try it on later ones. A live test with a wrong password only means something while that list is empty.
