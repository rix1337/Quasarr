---
title: DL inline password badges fall back to the bare domain
date: 2026-12-29
author: Quasarr
touches:
  - quasarr/search/sources/templates/dl/download.py
  - quasarr/search/sources/templates/dl/password_image.py
---

## Decided

An image directly after a password label, outside a spoiler, is checked before any text matching. When it cannot be read, the password is the site's bare domain. Every such badge found live in December 2026 showed exactly that, and the link protector accepted it on all sampled containers.

## Tried and ruled out

Falling back to the usual default with the `www.` prefix. The link protector refused it on every sampled container.

Reading the badges with OCR. They are large neon artwork, partly animated, beyond the small text reader.

## Watch out

The caption below a badge starts with the word for password, so text matching turns prose into a password. Spoiler password images keep the `www.` default when unreadable.
