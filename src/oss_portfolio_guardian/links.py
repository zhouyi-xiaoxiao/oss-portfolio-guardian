"""Find links in a README and check that they open.

Each distinct URL is requested once per run, with GET, and the body is not
read. Addresses on private networks are never requested, because README text
and redirects are untrusted input.
"""
from __future__ import annotations

import html
import http.client
import ipaddress
import posixpath
import re
import socket
import ssl
import threading
import urllib.error
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit

CONTROL_URL = "https://github.com/"
MAX_REDIRECTS = 8
# OpenSSL verify codes that describe the site's certificate, not this computer:
# expired, self-signed, wrong host name.
_SITE_CERTIFICATE_ERRORS = {10, 18, 62}
_PRIVATE_NETWORKS = [ipaddress.ip_network(item) for item in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.168.0.0/16", "224.0.0.0/3",
    "::/96", "64:ff9b:1::/48", "2001::/32", "fc00::/7", "fe80::/9", "ff00::/8")]
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_RESERVED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".test", ".invalid", ".example")
_RESERVED_DOMAINS = ("example.com", "example.org", "example.net")


class Hop(NamedTuple):
    """The outcome of one request."""

    kind: str  # http, dns, refused, certificate, blocked, limit or error
    status: int = 0
    location: str = ""
    detail: str = ""


class LinkResult(NamedTuple):
    state: str  # ok, broken or unverified
    detail: str
    status: int = 0


def _private_address(address: str) -> bool:
    try:
        value = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if value.version == 6:  # Some IPv6 addresses carry an IPv4 address.
        inner = ipaddress.ip_address(int(value) & 0xFFFFFFFF) if value in _NAT64 else value.ipv4_mapped or value.sixtofour
        value = inner or value
    return any(value in network for network in _PRIVATE_NETWORKS if network.version == value.version)


def is_public_url(url: str) -> bool:
    """False for local, private-network and documentation-only addresses."""
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if not host or host == "localhost" or host.endswith(_RESERVED_SUFFIXES):
        return False
    if any(host == item or host.endswith("." + item) for item in _RESERVED_DOMAINS):
        return False
    if re.fullmatch(r"[0-9.]+|0x[0-9a-f.x]+", host):
        try:
            host = socket.inet_ntoa(socket.inet_aton(host))
        except OSError:
            return False
    elif "." not in host and ":" not in host:
        return False
    return not _private_address(host)


def normalise_url(url: str) -> str:
    """Drop the fragment and percent-encode, so one page is one URL."""
    parts = urlsplit(urldefrag(url.strip())[0])
    host = (parts.hostname or "").rstrip(".")
    if not host.isascii():
        host = host.encode("idna").decode("ascii")
    netloc = "[%s]" % host if ":" in host else host
    if parts.port:
        netloc += ":%d" % parts.port
    safe = "/:@!$&'()*+,;=~%-._"
    return urlunsplit((parts.scheme.lower(), netloc, quote(parts.path or "/", safe=safe), quote(parts.query, safe=safe + "?"), ""))


class _PrivateAddress(OSError):
    pass


def _connect(host: str, port: int, timeout: float) -> socket.socket:
    """Resolve once, refuse private addresses, and connect only to an address that was checked."""
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if any(_private_address(str(item[4][0])) for item in found):
        raise _PrivateAddress("address is on a private network")
    error: OSError = OSError("no address found")
    for family, kind, protocol, _, address in found:
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(timeout)
            connection.connect(address)
            return connection
        except OSError as exc:
            connection.close()
            error = exc
    raise error


class _GuardedHTTP(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = _connect(self.host, self.port, self.timeout)


class _GuardedHTTPS(http.client.HTTPSConnection):
    def connect(self) -> None:
        self.sock = self._context.wrap_socket(_connect(self.host, self.port, self.timeout), server_hostname=self.host)


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_GuardedHTTP, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_GuardedHTTPS, req, context=self._context)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_once(url: str, timeout: float) -> Hop:
    """Send one GET request without following redirects."""
    if urlsplit(url).scheme not in ("http", "https") or not is_public_url(url):
        return Hop("blocked", detail="not a public web address")
    # No proxy: the address that a proxy connects to cannot be checked.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _HTTPHandler(),
                                         _HTTPSHandler(context=ssl.create_default_context()), _NoRedirect())
    request = urllib.request.Request(url, method="GET", headers={
        "User-Agent": "Mozilla/5.0 (compatible; link-check)", "Accept": "*/*"})
    try:
        with opener.open(request, timeout=timeout) as response:
            return Hop("http", response.status)
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") or "" if exc.headers else ""
        exc.close()
        return Hop("http", exc.code, location)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return _failure(getattr(exc, "reason", exc))


def _failure(reason: object) -> Hop:
    if isinstance(reason, _PrivateAddress):
        return Hop("blocked", detail=str(reason))
    if isinstance(reason, socket.gaierror):
        if reason.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)):
            return Hop("dns", detail="host name not found")
        return Hop("error", detail="host name lookup failed")
    if isinstance(reason, ssl.SSLCertVerificationError):
        kind = "certificate" if reason.verify_code in _SITE_CERTIFICATE_ERRORS else "error"
        return Hop(kind, detail="certificate error: %s" % reason.verify_message)
    if isinstance(reason, ConnectionRefusedError):
        return Hop("refused", detail="connection refused")
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return Hop("error", detail="timed out")
    return Hop("error", detail=str(reason)[:120] or type(reason).__name__)


class LinkChecker:
    """Check URLs in parallel, requesting each distinct one once."""

    def __init__(self, timeout: float = 15, max_requests: int = 1000, workers: int = 16, per_host: int = 4,
                 fetch: Optional[Callable[[str, float], Hop]] = None) -> None:
        self.timeout = timeout
        self.max_requests = max_requests
        self.workers = workers
        self.per_host = per_host
        self.requests = 0
        self._fetch = fetch or (lambda url, limit: fetch_once(url, limit))
        self._hops: Dict[str, "Future[Hop]"] = {}
        self._hosts: Dict[str, threading.Semaphore] = {}
        self._lock = threading.Lock()

    def _hop(self, url: str) -> Hop:
        with self._lock:
            future = self._hops.get(url)
            if future is None:
                future = self._hops[url] = Future()
                over_limit = self.requests >= self.max_requests
                if not over_limit:
                    self.requests += 1
                host = self._hosts.setdefault(urlsplit(url).netloc, threading.Semaphore(self.per_host))
                owner = True
            else:
                owner = False
        if not owner:
            return future.result()
        hop = Hop("limit", detail="not requested: the link limit for this run was reached")
        try:
            if not over_limit:
                with host:
                    hop = self._fetch(url, self.timeout)
        except Exception as exc:  # A bad URL must not stop the report.
            hop = Hop("error", detail=type(exc).__name__)
        finally:
            future.set_result(hop)
        return hop

    def _resolve(self, url: str) -> Hop:
        """Follow redirects by hand so that a redirect target also counts as one request."""
        seen: Set[str] = set()
        for _ in range(MAX_REDIRECTS):
            try:
                url = normalise_url(url)
            except (ValueError, UnicodeError):
                return Hop("error", detail="invalid address")
            if url in seen:
                return Hop("error", detail="redirect loop")
            seen.add(url)
            hop = self._hop(url)
            if hop.kind == "http" and hop.status in (301, 302, 303, 307, 308) and hop.location:
                url = urljoin(url, hop.location)
                continue
            return hop
        return Hop("error", detail="too many redirects")

    def check(self, urls: Iterable[str]) -> Dict[str, LinkResult]:
        wanted = sorted(set(urls))
        if not wanted:
            return {}
        with ThreadPoolExecutor(self.workers) as pool:
            hops = dict(zip(wanted, pool.map(self._resolve, wanted)))
        online = any(hop.kind == "http" for hop in hops.values())
        if not online and any(hop.kind in ("dns", "refused", "certificate") for hop in hops.values()):
            # Nothing answered. Ask one well-known site before blaming the links.
            online = self._resolve(CONTROL_URL).kind == "http"
        return {url: _judge(hop, online) for url, hop in hops.items()}


def _judge(hop: Hop, online: bool) -> LinkResult:
    if hop.kind == "http":
        if 200 <= hop.status < 300:
            return LinkResult("ok", "HTTP %d" % hop.status, hop.status)
        state = "broken" if hop.status in (404, 410) else "unverified"
        return LinkResult(state, "HTTP %d" % hop.status, hop.status)
    if hop.kind in ("dns", "refused", "certificate"):
        if online:
            return LinkResult("broken", hop.detail)
        return LinkResult("unverified", "no web request succeeded in this run")
    return LinkResult("unverified", hop.detail)


_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[`~]*[ \t]*$|\Z)", re.M | re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_CODE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.S)
_INLINE = re.compile(r"\]\(\s*(?:<([^<>\n]*)>|((?:[^\s()<>]|\([^\s()]*\))+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_REFERENCE = re.compile(r"^ {0,3}\[(?!\^)[^\]\n]+\]:\s*<?([^\s<>]+)>?", re.M)
_ATTRIBUTE = re.compile(r"<[a-zA-Z][^<>]*?\s(?:href|src)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_BARE = re.compile(r"https?://[^\s<>\"'`|\\\u3000-\u303f\uff00-\uffef]+", re.I)


def extract_links(text: str) -> List[str]:
    """Return link targets in order, without code samples, comments or duplicates."""
    for pattern in (_COMMENT, _FENCE, _CODE):
        text = pattern.sub(" ", text)
    found: List[Tuple[int, str]] = []

    def take(match: "re.Match[str]") -> str:
        target = next((group for group in match.groups() if group), "")
        found.append((match.start(), target))
        return " " * len(match.group(0))

    for pattern in (_INLINE, _REFERENCE):
        text = pattern.sub(take, text)
    for match in _ATTRIBUTE.finditer(text):
        found.append((match.start(), match.group(1) or match.group(2) or ""))
    text = re.sub(r"<[a-zA-Z/][^<>]*>", lambda m: m.group(0) if "://" in m.group(0)[:10] else " " * len(m.group(0)), text)
    for match in _BARE.finditer(text):
        target = match.group(0).rstrip(".,;:!?*_~")
        while target.endswith((")", "]")) and target.count(target[-1]) > target.count("(" if target[-1] == ")" else "["):
            target = target[:-1].rstrip(".,;:!?*_~")
        found.append((match.start(), target))
    ordered: List[str] = []
    for _, target in sorted(found, key=lambda item: item[0]):
        target = html.unescape(target).strip()
        if target and target not in ordered:
            ordered.append(target)
    return ordered


def split_links(targets: Iterable[str], repo: str, branch: str, readme_path: str) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]], List[str]]:
    """Sort README targets into web URLs, repository paths and addresses that are not checked."""
    web: List[Tuple[str, str]] = []
    paths: List[Tuple[str, str]] = []
    skipped: List[str] = []
    folder = posixpath.dirname(readme_path)
    for target in targets:
        if target.startswith("#"):
            continue
        if target.startswith("//"):
            target = "https:" + target
        scheme = re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target)
        if scheme:
            if scheme.group(0).lower() not in ("http:", "https:"):
                continue
            if is_public_url(target) and not re.search(r"[{}<>$]", target):
                web.append((target, target))
            else:
                skipped.append(target)
            continue
        path = unquote(re.split(r"[?#]", target, maxsplit=1)[0])
        if not path:
            continue
        joined = posixpath.normpath(path.lstrip("/") if path.startswith("/") else posixpath.join(folder, path))
        if joined == ".." or joined.startswith("../"):
            base = "https://github.com/%s/blob/%s/%s" % (repo, quote(branch), quote(readme_path))
            web.append((target, urljoin(base, target)))
        else:
            paths.append((target, "" if joined == "." else joined))
    return web, paths, skipped
