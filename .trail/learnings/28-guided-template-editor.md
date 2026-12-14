---
title: Plan the editor around releases people can recognize and verify
date: 2026-12-13
author: Quasarr
touches:
  - quasarr/storage/setup/custom_sources.py
  - quasarr/storage/setup/site_editor.py
  - quasarr/api/config/custom_sources.py
  - quasarr/providers/html_templates.py
  - quasarr/web/editor.py
  - quasarr/web/static/editor.js
  - quasarr/web/static/search-guide.js
  - quasarr/search/sources/helpers/custom_suggest.py
  - wizard_tester.py
---

## Decided

Proposed UI plan. Keep the existing editor available throughout rollout. The first milestone is a person who has never heard of a CSS selector setting up one category, recognizing a wrong result and fixing it without losing work. A person who discovers a site needs unsupported login is also succeeding if they understand why and stop safely.

### What the walkthrough established

In a 390 px Chromium viewport, the original wizard ran against synthetic pages with real listing suggestions and preview extraction. Source fetches were substituted, search discovery was deliberately unavailable and nothing was saved. These are reproducible failure cases, not a usability study.

- Paste a Movies listing address on a site whose home page only says Welcome. The path disappears. Movies and TV are selected on the same empty root. The advice to pick a release cannot work on that page.
- Accept suggestions for a six-item Movies listing, continue past unavailable search, then open a release saying Members only. No links are present. The final review says “Your own userscript collects the links” even though nobody supplied one. The earlier warning disappears. A configured mode is being presented as evidence of success.

### First slice — make the evidence visible

Keep the five steps and existing save semantics. Add a plain-language outcome next to each step and repeat it on review. Give each problem one primary action that returns to the relevant field. Preserve every other answer. Start with the two failures above before extracting templates or changing discovery.

| Evidence | What the person sees | Next action |
| --- | --- | --- |
| Root shows no releases | “We checked the home page. It has no releases. You pasted a Movies page.” | Try the pasted page |
| Six recognizable rows | “We found 6 movies. Does each row show one movie?” | Confirm examples |
| Search failed | “New releases can still appear. Searching by title hasn’t worked yet.” | Try a title from the list |
| Search deliberately disabled | “You chose new releases only.” | Set up search |
| No links visible | “We couldn’t find links on this release. Does the page ask you to sign in?” | Try another release |
| Browser collection selected | “A browser script is required. Collection hasn’t been verified.” | Review browser setup |

Never infer login, JavaScript or CAPTCHA from zero links. Offer “I see links” to start picking, “The page asks me to sign in” to explain the limitation, and “I need browser collection” for the existing expert route. A link found on a page says nothing about availability. The review should state what works, what remains untested and what saving will enable. Keep partial saves possible with an explicit explanation of limitations. Never silently enable, disable or rewrite an existing source.

### Second slice — guide one real task

1. **Start from a page.** Ask “Which page shows the latest releases?” Accept the existing hostname workflow. Offer the pasted same-site path separately after validation, without forwarding credentials, fragments or private query values. Confirm the category in everyday language. With no menu evidence ask which kind to add first. Offer a matching built-in before custom setup. Explain the difference between adding, importing and editing.
2. **Recognize one release.** Show a short sample beside the preview with title, destination, size and date where present. Ask the person to choose one familiar title. Highlight the repeated rows and the matching title. If a whole page, menu or duplicate is selected, offer “Choose another title” and undo. Show missing fields honestly. Reveal manual selectors only on request. For RSS use the fixed fields. Add a second category only after checking the first.
3. **Prove search independently.** Use a distinctive known title and show which result matched. Compare against an unrelated query and unchanged home-page results before claiming success. Use existing checks first. Any new source request requires real traffic evidence. Distinguish title and ID support by category. If discovery fails, let the user intentionally choose feed-only or repair the search. Keep a working feed.
4. **Follow through to links.** Open the chosen release, show the selected link labels and count, then offer a second, different example. If the first works and the second fails, say “1 of 2 worked” and show the failing example. Separate a wrong detail page from an empty page or a fetch failure. Never test a hoster, initiate a grab or solve a CAPTCHA.
5. **Review and recover.** Show each category’s outcomes and a before/after summary for edits. Keep JSON, sharing, raw addresses and selectors in advanced controls. Show which built-in steps require code and which can be reset. After saving, reopen the saved definition and compare it with the reviewed draft. Preserve existing onboarding and settings destinations.

### Evidence and recovery rules

Use the production extractor and existing preview API. Keep evidence in memory per category and draft revision. Track untested, checking, example matched, failed, explicitly off and needs browser separately. Record the example and reason. A successful HTTP response alone proves nothing about extracted items.

Changing the site invalidates all evidence. Changing a listing invalidates its dependent examples. Changing only download settings leaves working feed and search evidence intact. Ignore late replies for an older revision. Back, retry and switching examples must preserve input. An expired preview should offer reload and reapply. Keep errors near their control, announce progress, move focus to the first actionable issue and provide keyboard alternatives to pointing. Test narrow screens without relying on hover or color.

### Low-maintenance Web UI sequence

1. Keep Bottle and current routes. Improve labels, recovery and review in place. Separate copy changes from request or extraction changes so each can be reverted independently.
2. Extract shared CSS and ordinary JavaScript into bundled local files one screen at a time. Start with a simple read-only view. Check authentication, relative URLs, offline startup and standalone packaging. Keep preview content isolated and generated userscripts untouched.
3. Keep configuration and queue reads in controllers. Pass explicit values to views and escape them for their output context. Browser code uses local scripts, inert JSON and DOM nodes. This lets a draft survive a language change and keeps titles and site data out of executable markup. The package refresh route still serves the same fragment as the initial page because clients expect HTML.
4. Keep the five-second interval while Packages is visible and refresh immediately on return. Hidden tabs pause requests, so they cannot be relied on for cleanup or automatic startup. Arr queue requests run that work independently.

## Watch out

### Release criteria for a future implementation

Run the old and proposed experience on equivalent unfamiliar examples in alternating order. Recruit at least five first-time users per round. Give goals without naming buttons. Observe silently and record first wrong turn, assistance, time, retries and what each person believes will work. Do not retain source addresses or release data.

- Ask users to add a movie listing, find a known item and explain whether downloads will work. On a supported example target at least four of five unaided completions within ten minutes. Compare with baseline and repeat with fresh users after fixes.
- Give them an empty home page, an ignored search query and a release without visible links. Require zero false claims of readiness and at least four of five unaided recoveries or correct stops. Record results separately for each failure.
- Ask them to edit one field on an existing template and cancel, then save and reopen. Check all untouched fields, encrypted identity, category order, hooks, overrides, reset behavior and existing payload compatibility. Repeat with import/export, multiple categories, RSS, keyboard-only and phone layouts.
- Exercise slow replies, expired previews and backtracking. Compare extracted rows, selected releases and link sets against the legacy path using authorized private evidence before changing any parser or matching rule. Keep synthetic regression cases for the two observed failures. Automated checks supplement observed sessions.

These are proposed thresholds. No novice completion rate has been measured. Keep the legacy path available until both behavioral parity and observed comprehension pass. Roll back the affected view if either fails without migrating saved definitions.

### What counts as a working search

Keep the matched template first. An editable copy of a verified data-only template can retain the original search sections and download rules without inheriting the built-in identity. A site with Python hooks cannot be copied this way. Preserve the separate blank path so testing a known template cannot hide failures in discovery.

A menu can include unrelated categories. A shared feed can contain only movies on the day someone tests TV. Use the site’s category page for examples without changing the saved feed. Show recognizable titles and keep lookup IDs separate. When the same field already contains every extracted video name, prefer that field. Combining a video extractor with a tag link made albums look like category names on SL.

Check the raw results against the feed before applying release filters. Otherwise a site that ignores the query can appear to return one perfect match. Verify each category against the final settings, including separate search sections. Changing a shared setting invalidates earlier matches. A search match alone says nothing about whether links are available or whether a first-time user understands the editor.

Recheck earlier matches before choosing which categories need another example. On FX, the layout that made TV search work invalidated the first movie result. Waiting until the final review to check it again left the editor reporting failure even though the next movie example matched. A walkthrough that never reaches a configured template-only site cannot establish that search works.
