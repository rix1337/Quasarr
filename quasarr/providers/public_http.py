import ipaddress
import socket
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter


def _public_address(value):
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        elif (
            address.scope_id is not None
            or address not in ipaddress.ip_network("2000::/3")
            or address.sixtofour is not None
            or address.teredo is not None
        ):
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def _resolve_public_host(host, port):
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise requests.ConnectionError("The destination could not be resolved") from exc
    addresses = [record[4][0] for record in records]
    if not addresses or not all(_public_address(address) for address in addresses):
        raise requests.exceptions.InvalidURL(
            "The destination must use public IP addresses"
        )
    # Prefer IPv4 where available, including on installations without IPv6 routing.
    return next((address for address in addresses if ":" not in address), addresses[0])


class _PublicAddressAdapter(HTTPAdapter):
    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        parsed = urlsplit(request.url)
        if not parsed.hostname or parsed.username is not None or proxies:
            raise requests.exceptions.InvalidURL("Expected a direct public HTTP URL")

        origin, tls = self.build_connection_pool_key_attributes(request, verify, cert)
        host = parsed.hostname.rstrip(".")
        # Requests invokes the adapter again for redirects. Pin each connection
        # to its checked IP while retaining the original HTTP and TLS identity.
        origin["host"] = _resolve_public_host(host, parsed.port)
        request.headers["Host"] = parsed.netloc
        if parsed.scheme == "https":
            tls.update(server_hostname=host, assert_hostname=host)
        return self.poolmanager.connection_from_host(**origin, pool_kwargs=tls)


def public_http_session():
    """Create a session whose connections and redirects must go to public IPs."""
    session = requests.Session()
    session.trust_env = False
    for scheme in ("http://", "https://"):
        session.adapters[scheme].close()
        session.mount(scheme, _PublicAddressAdapter())
    return session
