---
title: A file Haul groups across hosters counts for every one of them
author: Quasarr
date: 2026-12-30
touches:
  - quasarr/downloads/backends/links.py
  - quasarr/downloads/backends/haul.py
  - quasarr/downloads/mirror_filters.py
---

## Decided
Haul lists files with the same name, size and folder as one download and keeps the other hosters as its mirrors. Such a file counts for every hoster that has it when Quasarr looks for a complete one.

Why: Counting it only for the hoster shown first made both hosters of a release look incomplete, and a release that one hoster had completely was refused. Without a visible gap in the part numbers a short hoster even passed as complete, and files were missing without an error.

A hoster ruled out by a dead link still tells which files the release has. It must not let a shorter hoster pass, because a failed release is searched again and a silently incomplete one is not.

AL puts an offline tag in front of links it knows to be dead. Those are dropped before the downloader sees them. Real releases showed one hoster mostly dead while the other still had every file.

## Tried and ruled out
Passing the tagged links on without the tag. The source already knows they are dead, and the downloader would only check them again.

## Watch out
Haul decides which link of a grouped file it loads, so a chosen release may mix hosters. Only Haul may do that, because it compares the size too. Quasarr itself never combines links that Haul lists apart, since separate uploads can be packed differently.
