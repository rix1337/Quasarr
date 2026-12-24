---
title: Use package UUIDs to preserve download ownership
date: 2026-10-19
author: Quasarr
touches:
  - quasarr/downloads/packages/__init__.py
  - quasarr/storage/categories.py
  - tests/test_package_identity.py
  - quasarr/downloads/backends/job_store.py
  - quasarr/downloads/backends/haul.py
  - quasarr/downloads/backends/jdownloader.py
  - quasarr/downloads/backends/pyload.py
---

## Decided

Encode Quasarr package identity in the package ID and use JDownloader's package UUID to join package and link state.

Why: Names and comments can be changed by JDownloader or collide across jobs. The package UUID gives status, comments, cleanup, and category recovery one stable join key, while the strict ID pattern prevents unrelated packages from entering Quasarr lifecycle logic.

Haul creates a new package per POST. Persist a unique claim before submitting and retain ownership through ambiguous responses and partial removal. Pin the instance, native ID and exact output directory. Send the package ID as `externalId`, and refuse a package that carries another one. Compare the claim generation on updates so a delayed response cannot attach to a later submission of the same public ID. Trim unwanted mirrors inside the staged Haul package before starting all of it: starting a subset creates a second package with a new ID.

Haul's output directory is the plain release title, because people see it. It once ended in a random ID to be unique. Uniqueness now comes from asking Haul which folders exist before the claim and numbering the name if it is in use, so a deletion still never reaches files of something else.

pyLoad follows the same claims in the shared job store. It returns the package ID before any link is added, so create the package empty and store its ID first. Tag the password, because that is the only field pyLoad copies into packages it creates from a link. Remove the tag from the package that starts, or extraction uses it as the password.

## Watch out

JD package operations filter links by package UUID and recognize only IDs matching the project pattern.

Deleting is the exception. When no package has the ID, it falls back to the title, also when one title only contains the other. JDownloader can lose the comment that holds the ID, and then the title is all that is left to find the package by. The web pages and the SABnzbd-compatible API therefore send the title along. The fallback was dropped once as unsafe and restored, because those packages could no longer be deleted. Haul and pyLoad do not need it, since Quasarr records their packages itself.
