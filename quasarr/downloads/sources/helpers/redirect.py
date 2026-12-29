# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from contextlib import nullcontext
from urllib.parse import urljoin, urlparse

import requests

from quasarr.constants import DOWNLOAD_REQUEST_TIMEOUT_SECONDS
from quasarr.i18n import translate
from quasarr.providers.hostname_issues import SiteRateLimitedError, mark_hostname_issue
from quasarr.providers.log import debug, warn
from quasarr.providers.public_http import public_http_session
from quasarr.providers.utils import (
    NAVIGATION_CHAIN_READ_JS,
    detect_crypter_type,
    first_crypter_in_chain,
    is_filecrypt_ban_page,
    navigation_chain_recorder_js,
)


def _warn_404(label, url):
    if is_filecrypt_ban_page(url):
        warn(
            translate(
                "filecrypt banned the IP for now, so {label} link is not resolved: <d>{url}</d>",
                label=label,
                url=url,
            )
        )
    else:
        warn(
            translate(
                "{label} link leads to a 404 page: <d>{url}</d>", label=label, url=url
            )
        )


def resolve_crypter_redirect(
    url, user_agent, cf_session, source_initials, host=None, accept_offsite=False
):
    """Resolve a source's link-protection redirect to a crypter / hoster URL.

    Shared by the Cloudflare-session download sources (FF, SF). It follows the
    redirect chain manually with plain requests while the host is reachable, and
    lets the shared solver browser follow the rest for Cloudflare-gated hosts.

    In the browser case the tab can be pushed *past* the real crypter container onto
    a hostile ad (Quasarr#419: an aliexpress affiliate page). The browser reports
    only its final URL, so we also read the recorded navigation chain
    (``navigation_chain_recorder_js`` / ``first_crypter_in_chain``) and take the first
    crypter the browser walked, ignoring anything after it.

    ``accept_offsite`` returns a non-crypter URL that has left the source domain (a
    direct hoster link, as FF exposes); sources that only publish crypter containers
    (SF) leave it False. ``host`` is only needed when ``accept_offsite`` is True.

    Returns the resolved URL, or None on 404 / error / IP-ban / loop.
    """
    label = source_initials.upper()
    source_netloc = urlparse(f"https://{host}").netloc if host else None
    current_url = url
    visited = set()
    chain_token, chain_recorder_js = navigation_chain_recorder_js()

    transport = (
        public_http_session() if cf_session is None else nullcontext(requests.Session())
    )
    with transport as session:
        for _hop in range(8):
            if current_url in visited:
                debug(
                    translate(
                        "{label} redirect loop detected for {current_url}",
                        label=label,
                        current_url=current_url,
                    )
                )
                return None
            visited.add(current_url)

            if detect_crypter_type(current_url) is not None:
                return current_url

            try:
                headers = {"User-Agent": user_agent}
                if cf_session is None:
                    r = session.get(
                        current_url,
                        headers=headers,
                        timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                        allow_redirects=False,
                        stream=True,
                    )
                    r.close()
                else:
                    r = cf_session.get(
                        current_url,
                        headers,
                        DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                        request_get=lambda request_url, headers, timeout: session.get(
                            request_url,
                            allow_redirects=False,
                            timeout=timeout,
                            headers=headers,
                        ),
                        document_start_js=chain_recorder_js,
                        execute_js=NAVIGATION_CHAIN_READ_JS,
                    )
            except SiteRateLimitedError:
                raise
            except Exception as e:
                warn(
                    translate(
                        "Error fetching redirected URL for {url}: {e}", url=url, e=e
                    )
                )
                mark_hostname_issue(
                    source_initials,
                    "download",
                    e,
                )
                return None

            # When the request went through the solver browser (Cloudflare-gated host),
            # it may have followed the chain past the real crypter into a hostile ad.
            # Take the first crypter the browser walked and stop; ignore anything after.
            crypter_url = first_crypter_in_chain(
                getattr(r, "execute_js_result", None), chain_token
            )
            if crypter_url is not None:
                debug(
                    translate(
                        "{label} resolved to crypter via navigation chain: <d>{crypter_url}</d>",
                        label=label,
                        crypter_url=crypter_url,
                    )
                )
                return crypter_url

            location = (r.headers.get("Location") or "").strip()
            if location:
                next_url = urljoin(current_url, location)
                debug(
                    translate(
                        "Redirected from <d>{current_url}</d> to <d>{next_url}</d>",
                        current_url=current_url,
                        next_url=next_url,
                    )
                )
                if "/404.html" in next_url:
                    _warn_404(label, next_url)
                    return None
                if detect_crypter_type(next_url) is not None:
                    return next_url
                if (
                    accept_offsite
                    and source_netloc
                    and urlparse(next_url).netloc != source_netloc
                ):
                    return next_url
                current_url = next_url
                continue

            final_url = (r.url or current_url).strip()
            if "/404.html" in final_url:
                _warn_404(label, final_url)
                return None
            if r.status_code >= 400:
                warn(
                    translate(
                        "Error fetching redirected URL for {url}: HTTP {status_code} at {final_url}",
                        url=url,
                        status_code=r.status_code,
                        final_url=final_url,
                    )
                )
                mark_hostname_issue(
                    source_initials,
                    "download",
                    requests.HTTPError(
                        f"HTTP {r.status_code} while resolving redirect", response=r
                    ),
                )
                return None
            if detect_crypter_type(final_url) is not None:
                return final_url
            if (
                accept_offsite
                and source_netloc
                and urlparse(final_url).netloc != source_netloc
            ):
                return final_url
            warn(
                translate(
                    "Blocked attempt to resolve {url}. Your IP may be banned. Try again later.",
                    url=url,
                )
            )
            return None

        debug(
            translate(
                "{label} redirect hop limit exceeded for {url}", label=label, url=url
            )
        )
        return None
