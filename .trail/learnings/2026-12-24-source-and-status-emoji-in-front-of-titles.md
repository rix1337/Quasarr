---
title: Titles for the arr apps start with emoji for source and status
date: 2026-12-24
author: Quasarr
touches:
  - quasarr/downloads/packages/presentation.py
  - quasarr/api/arr/__init__.py
  - quasarr/web/packages.py
---

## Decided

Titles for Radarr, Sonarr and Lidarr start with emoji: the source key as letter emoji in search results and feeds, a status emoji in the queue. Users sort by both. The former tags in brackets were read as the release group, so custom formats by group scored wrongly. An invisible joiner sits directly before the title, because Sonarr drops a "The" that follows a word boundary and would not find the series. Queue slots carry the plain title and the status in fields of their own, so nothing has to parse the title.

## Tried and ruled out

- Emoji without the joiner: Sonarr rejects every release of a series starting with "The" as an unknown series.
- Emoji or several words inside brackets: read as the release group.
- A bracket that looks like a website name, one word, a dot and a suffix: parses well and sorts, but the owner disliked the look.
- An emoji only at the end: cannot sort.
- Flag letters: some pairs turn into country flags, and there are no digits for custom source keys.
- Different emoji for search and feed results: the apps compare blocklisted releases by title, so a release that failed from the feed was grabbed again from the search.

## Watch out

- Test title changes through a real search or feed, not only the parse or push endpoints of the apps. They strip letter emoji from the raw feed text and keep them only when written as numeric character references.
- Radarr replaces everything up to the movie title before it matches custom formats, so scoring by source does not work there. Accepted by the owner.
- A raw title starting with a bracketed group loses that group behind the emoji.
- Magazarr gets untagged titles.
- Custom format scoring was the reason for the change, so compare scores, not only the parsed group: the same title with and without the prefix, against the community's published formats. With the emoji only formats that demand the title's own first word at the start behave differently, in Sonarr and Lidarr; the bracket tags changed the group score of every release.
- The Help page explains the symbols. Its status list is built from the same table as the queue, so a new status only needs its emoji and its translations.
- An iPhone colors the letters A, B, O and P red and blue, which the owner rejected. An invisible text selector after these four keeps them plain. Custom formats by source with these letters must be copied from a search result, because typed symbols lack the selector.
