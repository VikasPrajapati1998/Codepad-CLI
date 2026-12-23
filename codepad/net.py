"""HTTP with streaming that can be stopped at any moment. Standard library only."""
import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .util import Cancelled


class HttpError(Exception):
    """lost: the connection failed in a way that may pass. unsent: the server certainly never saw the request."""

    def __init__(self, message, status=0, body="", headers=None, lost=False, unsent=False):
        super().__init__(message)
        self.status, self.body, self.headers, self.lost, self.unsent = status, body, headers or {}, lost, unsent


def lost(e):
    """A problem that may pass by itself, unlike a wrong address or certificate, or half an hour of silence."""
    if isinstance(e, ssl.SSLError):
        return isinstance(e, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
    if isinstance(e, TimeoutError):
        return False
    return isinstance(e, (OSError, http.client.IncompleteRead, http.client.BadStatusLine))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could send an API key or a request body to another server."""

    def redirect_request(self, *args, **kwargs):
        return None


def is_local(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_private(url):
    """This computer or the local network, as opposed to a service on the internet."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if is_local(url) or host.endswith((".local", ".lan", ".internal")) or (host and "." not in host and ":" not in host):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def page_url(url):
    """A web address in one clear form. The permission rules and the request must see the same server in it."""
    url = str(url).strip()
    if not re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", url):
        url = "https://" + url
    try:
        parts = urllib.parse.urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError as e:
        raise HttpError(f"Not a valid address: {e}")
    if parts.scheme not in ("http", "https") or not host:
        raise HttpError("Only http and https addresses are supported")
    if re.search(r"[\s\\\x00-\x20\x7f]", url) or "@" in parts.netloc:
        raise HttpError("This address has characters that can hide its real server")
    return parts.geturl()


def host_of(url):
    return (urllib.parse.urlsplit(page_url(url)).hostname or "").rstrip(".")


def _connection(base, sockets):
    class Tracked(base):
        def connect(self):
            super().connect()
            sockets.append(self.sock)
    return Tracked


def make_opener(url, sockets):
    plain, secure = _connection(http.client.HTTPConnection, sockets), _connection(http.client.HTTPSConnection, sockets)

    class Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(plain, req)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(secure, req, context=ssl.create_default_context())

    handlers = [Http(), Https(), NoRedirect()]
    if is_local(url):
        handlers.append(urllib.request.ProxyHandler({}))    # never send local traffic to a proxy
    return urllib.request.build_opener(*handlers)


class Stream:
    """A request that runs on its own thread, so that Ctrl+C works while we wait (also on Windows)."""

    def __init__(self, url, body=None, headers=None, timeout=1800, cancel=None, method=None):
        self.cancel, self.q, self.sockets, self.closed = cancel, queue.Queue(), [], False
        self.status, self.headers = 0, {}
        data = None if body is None else json.dumps(body).encode("utf-8")
        head = {"Content-Type": "application/json", "User-Agent": "Codepad-CLI"}
        head.update(headers or {})
        self.req = urllib.request.Request(url, data, head, method=method)
        self.timeout = timeout
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            opener = make_opener(self.req.full_url, self.sockets)
            with opener.open(self.req, timeout=self.timeout) as r:
                self.status, self.headers = r.status, r.headers
                self.q.put(("open", None))
                for line in r:
                    if self.closed:
                        return
                    self.q.put(("line", line))
            self.q.put(("end", None))
        except urllib.error.HTTPError as e:
            try:
                body = e.read(200_000).decode("utf-8", "replace")
            except (OSError, http.client.HTTPException):
                body = ""
            self.q.put(("error", HttpError(f"HTTP {e.code}", e.code, body, e.headers)))
        except urllib.error.URLError as e:
            self.q.put(("error", HttpError(str(e.reason), lost=lost(e.reason),
                                           unsent=isinstance(e.reason, (ConnectionRefusedError, socket.gaierror)))))
        except Exception as e:
            self.q.put(("error", HttpError(f"{type(e).__name__}: {e}", lost=lost(e))))

    def _next(self):
        while True:
            try:
                return self.q.get(timeout=0.1)
            except queue.Empty:
                if self.cancel is not None and self.cancel.is_set():
                    raise Cancelled()

    def lines(self):
        try:
            while True:
                kind, value = self._next()
                if self.cancel is not None and self.cancel.is_set():
                    raise Cancelled()
                if kind == "line":
                    yield value
                elif kind == "end":
                    return
                elif kind == "error":
                    raise value
        finally:
            self.close()

    def close(self):
        self.closed = True
        for s in self.sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass

    def text(self):
        return b"".join(self.lines()).decode("utf-8", "replace")

    def json(self):
        text = self.text()
        try:
            return json.loads(text) if text.strip() else {}
        except ValueError:
            raise HttpError("The server did not answer with JSON", self.status, text[:2000], self.headers)

    def sse(self):
        """Server-sent events: yields the data of each event."""
        data = []
        for raw in self.lines():
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                if data:
                    yield "\n".join(data)
                    data = []
            elif line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
        if data:
            yield "\n".join(data)


def get_json(url, headers=None, timeout=10, cancel=None):
    return Stream(url, None, headers, timeout, cancel).json()


def post_json(url, body, headers=None, timeout=600, cancel=None):
    return Stream(url, body, headers, timeout, cancel).json()


def public_connect(address, timeout=30, source_address=None, *args, **kwargs):
    """Connect only to public internet addresses, checked on the address we really connect to."""
    host, port = address
    error = None
    for family, kind, proto, _, addr in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        if not ipaddress.ip_address(addr[0].split("%")[0]).is_global:
            raise OSError(f"{host} is on this computer or the local network, which web_fetch may not reach")
        s = socket.socket(family, kind, proto)
        try:
            s.settimeout(timeout)
            s.connect(addr)
            return s
        except OSError as e:
            error = e
            s.close()
    raise error or OSError(f"no address found for {host}")


def fetch_page(url, cancel=None, limit=3_000_000):
    """GET a public web page. Returns (final url, content type, bytes, redirect target or None)."""
    proxies, url = urllib.request.getproxies(), page_url(url)
    parts = urllib.parse.urlsplit(url)
    if is_private(url):
        raise HttpError("web_fetch may not reach this computer or the local network")

    def factory(base):
        class Public(base):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self._create_connection = public_connect
        return Public

    class Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(factory(http.client.HTTPConnection), req)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(factory(http.client.HTTPSConnection), req, context=ssl.create_default_context())

    # With a proxy, the proxy makes the connection and so decides what is reachable.
    handlers = [NoRedirect()] if proxies.get(parts.scheme) else [Http(), Https(), NoRedirect()]
    result = {}

    def work():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Codepad-CLI", "Accept": "text/html,text/*,*/*;q=0.5"})
            with urllib.request.build_opener(*handlers).open(req, timeout=30) as r:
                result["value"] = (url, r.headers.get("Content-Type", ""), r.read(limit), None)
        except urllib.error.HTTPError as e:
            target = e.headers.get("Location")
            if e.code in (301, 302, 303, 307, 308) and target:
                result["value"] = (url, "", b"", urllib.parse.urljoin(url, target))
            else:
                result["error"] = HttpError(f"HTTP {e.code} from {parts.hostname}", e.code)
        except Exception as e:
            result["error"] = HttpError(str(getattr(e, "reason", e)))

    t = threading.Thread(target=work, daemon=True)
    t.start()
    end = time.monotonic() + 60
    while t.is_alive():
        t.join(0.1)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if time.monotonic() > end:
            raise HttpError("The page took too long")
    if "error" in result:
        raise result["error"]
    return result["value"]
