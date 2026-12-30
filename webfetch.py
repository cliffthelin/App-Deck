"""Fetching public web pages safely (no API keys, no accounts, no cookies).

The risk with "fetch this URL" code is being tricked into reaching things inside your own
network (SSRF). So every request here:
  * is https on port 443 only, with no embedded credentials;
  * resolves the host itself and refuses it unless EVERY address is a public one
    (no loopback, private ranges, link-local, carrier-grade NAT, multicast, reserved);
  * connects to the address it just checked (so DNS cannot change its answer in between),
    while still verifying the site's TLS certificate for the real hostname;
  * re-applies all of the above to every redirect (at most 3);
  * gives up after 15 s per request (one retry on a timeout or a 5xx) and keeps only the first 1 MB;
  * accepts only text-like content types.
"""

import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urljoin, urlparse

MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3
TRANSIENT_STATUS = (500, 502, 503, 504)
RETRY_PAUSE = 1.5
TIMEOUT = 15
USER_AGENT = "AppDeck/1.0 (personal use; reads one public page on request)"
ALLOWED_TYPES = {"text/html", "text/plain", "text/markdown", "text/xml", "application/xml",
                 "application/xhtml+xml", "application/atom+xml", "text/x-markdown"}


class FetchError(Exception):
    pass


def check_url(url: str):
    """(host, path) for an acceptable URL, else FetchError."""
    if not isinstance(url, str) or len(url) > 1000:
        raise FetchError("bad URL")
    p = urlparse(url)
    if p.scheme != "https":
        raise FetchError("only https:// URLs are fetched")
    if not p.hostname or p.username or p.password:
        raise FetchError("URL must have a host and no embedded credentials")
    try:
        port = p.port
    except ValueError:
        raise FetchError("bad port")
    if port not in (None, 443):
        raise FetchError("only port 443 is allowed")
    return p.hostname, (p.path or "/") + (f"?{p.query}" if p.query else "")


def resolve_public(host: str) -> str:
    """One public IP for host; FetchError if ANY of its addresses is not public."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchError(f"could not resolve {host}: {exc}")
    ips = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise FetchError(f"{host} resolves to a non-public address ({ip}); refused")
        ips.append(str(ip))
    if not ips:
        raise FetchError(f"{host} has no address")
    return ips[0]


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to a pre-checked IP, verifying the certificate for the real hostname."""

    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout)
        self._pinned_ip = ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, 443), self.timeout)
        ctx = ssl.create_default_context()
        self.sock = ctx.wrap_socket(sock, server_hostname=self.host)


def fetch(url: str, accept: str = "text/html,text/plain;q=0.9,*/*;q=0.5") -> dict:
    """GET a public page. Returns {"url": final url, "text": str, "content_type": str}."""
    retried = False
    for _ in range(MAX_REDIRECTS + 2):          # redirects, plus the one retry
        host, path = check_url(url)
        ip = resolve_public(host)
        conn = _PinnedHTTPS(host, ip, TIMEOUT)
        try:
            conn.request("GET", path, headers={"Host": host, "User-Agent": USER_AGENT, "Accept": accept,
                                               "Accept-Encoding": "identity", "Connection": "close"})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader("Location")
                if not location:
                    raise FetchError("redirect without a Location")
                url = urljoin(url, location)
                continue
            if resp.status in TRANSIENT_STATUS and not retried:
                retried = True                      # one polite retry: these sites return a 502 now and then
                resp.read(1024)
                time.sleep(RETRY_PAUSE)
                continue
            if resp.status != 200:
                raise FetchError(f"HTTP {resp.status}")
            ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype not in ALLOWED_TYPES:
                raise FetchError(f"not a text page ({ctype or 'unknown type'})")
            data = resp.read(MAX_BYTES)             # anything past 1 MB is dropped
            charset = "utf-8"
            if "charset=" in (resp.getheader("Content-Type") or "").lower():
                charset = (resp.getheader("Content-Type") or "").lower().split("charset=")[1].split(";")[0].strip() or "utf-8"
            try:
                text = data.decode(charset, "replace")
            except LookupError:
                text = data.decode("utf-8", "replace")
            return {"url": url, "text": text, "content_type": ctype}
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            if isinstance(exc, TimeoutError) and not retried:
                retried = True                      # a slow answer from a busy site: try once more
                continue
            raise FetchError(str(exc) or exc.__class__.__name__)
        finally:
            conn.close()
    raise FetchError("too many redirects")
