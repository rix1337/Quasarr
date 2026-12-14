# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
"""Live check of the site wizard against the built-in sites that need no code.

Every built-in site whose template is pure data must be one a user could set up
in the wizard alone. This drives the real wizard in a WebKit browser for each
such site configured in the running Quasarr, lets it set every step up on its
own, and compares the outcome with the shipped template. Nothing is saved.

    uv run --with playwright python wizard_tester.py [KEY ...]

Needs a running Quasarr, `playwright install webkit` once, and USER, PASS and
QUASARR_API_KEY in .env. Hostnames are never printed.
"""

import argparse
import json
import os
import sys
import time

from dotenv import load_dotenv

STEP_TIMEOUT_MS = 300_000


def _wait(page, condition, timeout=STEP_TIMEOUT_MS):
    try:
        page.wait_for_function(condition, timeout=timeout)
        return True
    except Exception:
        return False


def _idle(page, step):
    """Wait until a step has stayed idle for a moment: no busy note or button, not locked."""
    section = f"document.querySelector('.wizard-step[data-step={step}]')"
    condition = (
        f"!{section}.hidden && !{section}.hasAttribute('inert')"
        f" && !{section}.querySelector('.note.busy')"
        f" && !{section}.querySelector('[aria-busy=true]')"
    )
    deadline = time.time() + STEP_TIMEOUT_MS / 1000
    while time.time() < deadline:
        if not _wait(page, condition, int((deadline - time.time()) * 1000)):
            return False
        page.wait_for_timeout(1500)
        if page.evaluate(condition):
            return True
    return False


def run_wizard(page, base, hostname):
    """Build from scratch so a built-in match cannot mask discovery failures."""
    page.goto(f"{base}/sources/custom?hostname={hostname}")
    page.wait_for_timeout(1000)
    page.click("#site-next")
    page.wait_for_timeout(500)
    _wait(
        page,
        "!document.getElementById('site-next').hasAttribute('aria-busy')",
    )
    # a built-in match is reported first; the check sets the site up anyway
    if page.locator("#site-next.btn-secondary").is_visible():
        page.click("#site-next")
        page.wait_for_timeout(500)
        _wait(page, "!document.querySelector('.wizard-step[data-step=feed]').hidden")
    verified = set()
    for step in ("feed", "search", "download"):
        if not _idle(page, step):
            return verified, None
        if step == "search":
            verified = set(
                page.locator(".search-case:has(.verified) input").evaluate_all(
                    "inputs => inputs.map(input => Number(input.id.slice('query-'.length)))"
                )
            )
        next_button = page.locator(f"#{step}-next")
        if not next_button.is_enabled():
            return verified, None
        next_button.click()
    if not _idle(page, "save"):
        return verified, None
    template = json.loads(
        page.eval_on_selector("#w-template", "e => e.value") or "null"
    )
    return verified, template


def compare(shipped, built, verified):
    """Differences that matter to the apps: kinds read and how search finds titles."""
    problems = []
    if built is None:
        return ["the wizard stopped before the end"]
    shipped_kinds = {feed["category"] for feed in shipped.get("feeds", [])}
    built_kinds = {feed["category"] for feed in built.get("feeds", [])}
    missing = sorted(shipped_kinds - built_kinds)
    if missing:
        problems.append(f"feed misses categories {missing}")
    extra = sorted(built_kinds - shipped_kinds)
    if extra:
        problems.append(f"unexpected feed categories {extra}")
    if shipped.get("search") and not built.get("search"):
        problems.append("search not set up")
    elif shipped.get("search"):
        expected = set(shipped["search"].get("categories", shipped_kinds))
        unverified = sorted(expected - verified)
        if unverified:
            problems.append(f"no verified search match for {unverified}")
    return problems


def check_sites(page, base, keys, headers, errors):
    response = page.request.get(f"{base}/api/sites", headers=headers)
    if not response.ok:
        print(f"Cannot read sites (HTTP {response.status}). Check QUASARR_API_KEY.")
        return False
    sites = response.json()
    hosts = {
        s["key"]: s["hostname"]
        for s in sites.get("sites", [])
        if s.get("kind") == "builtin"
    }
    checked = failed = 0
    for key in keys or sorted(hosts):
        if key not in hosts:
            print(f"{key}: not configured")
            failed += 1
            continue
        response = page.request.get(
            f"{base}/api/sites/{key.lower()}/template", headers=headers
        )
        template = response.json() if response.ok else {}
        if not template.get("success") or not template.get("shipped"):
            print(f"{key}: cannot read the shipped template")
            failed += 1
            continue
        if template["code_steps"]:
            if keys:
                print(
                    f"{key}: runs Python code for {', '.join(template['code_steps'])}, skipped"
                )
            continue
        errors.clear()
        started = time.monotonic()
        verified, built = run_wizard(page, base, hosts[key])
        checked += 1
        problems = compare(template["shipped"], built, verified)
        if errors:
            problems.append(f"{len(errors)} browser errors")
        seconds = round(time.monotonic() - started)
        print(f"{key}: {'OK' if not problems else 'PROBLEMS'} in {seconds} s")
        print(f"  Verified searches: {sorted(verified)}")
        for problem in problems:
            print(f"  ! {problem}")
        failed += bool(problems)
    if not checked:
        print("No configured template-only sites were tested.")
    return checked > 0 and failed == 0


def main():
    load_dotenv(override=True)
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "keys",
        nargs="*",
        type=str.upper,
        help="two-letter keys; default: every code-free site",
    )
    parser.add_argument(
        "--url", default=f"http://localhost:{int(os.environ.get('PORT', '8080'))}"
    )
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright

    api_key = os.environ.get("QUASARR_API_KEY", "")
    headers = {"X-API-Key": api_key}
    with sync_playwright() as playwright:
        browser = playwright.webkit.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{args.url}/hostnames")
        if page.locator("#username").count():
            page.fill("#username", os.environ.get("USER", ""))
            page.fill("#password", os.environ.get("PASS", ""))
            page.click('button[type="submit"]')
            page.wait_for_url("**/hostnames")
        passed = check_sites(page, args.url, args.keys, headers, errors)
        browser.close()
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
