"""Shared HTTP fetching with timeouts, size caps, and redirect policy.

Only http(s) URLs are allowed. Redirects may not downgrade https to http,
leave http(s), or jump from a public host to a private/loopback one.
"""
import ipaddress
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .config import USER_AGENT


def is_http_url(url):
    if not url or not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def is_local_or_private_host(hostname):
    if not hostname:
        return True
    host = hostname.lower().rstrip(".")
    if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def redact_url(url):
    """scheme://host/path only — drop credentials and query (may hold tokens)."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return "<invalid-url>"
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if parts.port:
        host = f"{host}:{parts.port}"
    return f"{parts.scheme}://{host}{parts.path}" if parts.scheme else "<invalid-url>"


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urlsplit(req.full_url)
        new = urlsplit(newurl)
        if new.scheme.lower() not in ("http", "https"):
            return None
        if old.scheme.lower() == "https" and new.scheme.lower() == "http":
            return None
        if is_local_or_private_host(new.hostname) and not is_local_or_private_host(old.hostname):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirectHandler())


def open_http(url, headers=None, timeout=15, data=None):
    """Open an http(s) URL with the safe redirect policy. Caller closes it."""
    if not is_http_url(url):
        raise ValueError("Only http(s) URLs are supported.")
    request_headers = {"User-Agent": USER_AGENT}
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(url, headers=request_headers, data=data)
    return _opener.open(req, timeout=timeout)


def fetch_bytes(url, max_bytes, timeout=15, headers=None):
    """Return (body, final_url), raising ValueError if the body exceeds the cap."""
    chunks = []
    total = 0
    with open_http(url, headers=headers, timeout=timeout) as resp:
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Response is too large.")
            chunks.append(chunk)
        final_url = resp.geturl() or url
    return b"".join(chunks), final_url
