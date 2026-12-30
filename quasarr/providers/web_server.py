"""One listener for the ordered setup steps and the complete Bottle app."""

import gzip
import hashlib
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from bottle import Bottle, request, response, static_file
from waitress import create_server, wasyncore

from quasarr.providers.version import get_version

_current = ContextVar("web_server")
_STATIC = Path(__file__).resolve().parents[1] / "web" / "static"
_TEXT_ASSETS = {".css", ".js", ".json", ".svg"}
# Smaller bodies fit into one network packet either way.
_GZIP_MIN_BYTES = 1000
_GZIP_LEVEL = 6


def _accepts_gzip():
    weights = {}
    for item in request.headers.get("Accept-Encoding", "").lower().split(","):
        coding, *parameters = (part.strip() for part in item.split(";"))
        weight = 1.0
        for parameter in parameters:
            name, _, value = parameter.partition("=")
            if name.strip() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        weights[coding] = weight
    accepted = weights.get("gzip", weights.get("x-gzip", weights.get("*", 0.0)))
    return accepted > 0 and accepted >= weights.get("identity", 0.0)


def compressed(html):
    """Gzip a response body for clients that accept it.

    Never use this for a body that holds the API key or the form token: its
    size would reveal them to someone who can add text to it (BREACH).
    """
    response.add_header("Vary", "Accept-Encoding")
    body = html.encode("utf-8")
    if len(body) < _GZIP_MIN_BYTES or not _accepts_gzip():
        return html
    response.set_header("Content-Encoding", "gzip")
    return gzip.compress(body, _GZIP_LEVEL)


def _signature(path):
    stat = path.stat()
    return str(path), stat.st_mtime_ns, stat.st_size


# The modification time and size are part of the key, so an edited file is read again.
@lru_cache(maxsize=256)
def _digest(path, _modified, _size):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=64)
def _gzipped(path, _modified, _size):
    return gzip.compress(Path(path).read_bytes(), _GZIP_LEVEL)


def asset_version():
    """The tag on asset URLs. It changes with the release and with any asset."""
    digest = hashlib.sha256()
    for path in sorted(_STATIC.rglob("*")):
        if path.is_file():
            digest.update(f"{path.name}:{_digest(*_signature(path))}\n".encode())
    return f"{get_version()}-{digest.hexdigest()[:12]}"


def finish_setup_step():
    """Only acknowledge the step that received this request."""
    request.environ["quasarr.complete"] = True


def setup_step_finished():
    done = request.environ.get("quasarr.step")
    return done is not None and done.is_set()


def serve_setup(app):
    return _current.get().serve(app, setup=True)


def serve_app(app):
    _current.get().serve(app, setup=False)


@contextmanager
def web_runtime():
    server = Server()
    token = _current.set(server)
    try:
        yield server
    finally:
        _current.reset(token)
        server.close()


class Server:
    def __init__(self):
        self.routes = None
        self.skipped = None
        self.channels = {}
        self.stopping = Event()
        self.setup_submission = Lock()
        self.thread = None
        self.assets = Bottle()
        self.assets.get("/static/<filename:path>", callback=self.asset)

    @staticmethod
    def asset(filename):
        headers = {
            "Cache-Control": "public, max-age=0, must-revalidate",
            "X-Content-Type-Options": "nosniff",
        }
        path = Path(os.path.abspath(_STATIC / filename.strip("/\\")))
        if not path.is_relative_to(_STATIC) or not path.is_file():
            return static_file(filename, root=str(_STATIC), headers=headers)

        signature = _signature(path)
        etag = f'"{_digest(*signature)}"'
        environ = request.environ
        # A part of a compressed copy cannot be continued with uncompressed bytes.
        if environ.get("HTTP_IF_RANGE", etag) != etag:
            environ.pop("HTTP_RANGE", None)
        body = None
        if path.suffix in _TEXT_ASSETS and signature[2] >= _GZIP_MIN_BYTES:
            headers["Vary"] = "Accept-Encoding"
            if "HTTP_RANGE" not in environ and _accepts_gzip():
                body = _gzipped(*signature)
                etag = f'{etag[:-1]}-gzip"'

        # Only the URL of these exact assets may be kept without asking again.
        if request.query.get("v") == asset_version():
            headers["Cache-Control"] = "public, max-age=31536000, immutable"

        known = environ.get("HTTP_IF_NONE_MATCH")
        if known:
            # The tag decides alone: a rebuilt file can carry an older date.
            environ.pop("HTTP_IF_MODIFIED_SINCE", None)
            # A reverse proxy that compresses marks the tag as weak.
            tags = {tag.strip().removeprefix("W/") for tag in known.split(",")}
            if etag in tags or "*" in tags:
                environ["HTTP_IF_NONE_MATCH"] = etag

        result = static_file(filename, root=str(_STATIC), etag=etag, headers=headers)
        if body is not None and result.status_code == 200:
            if hasattr(result.body, "close"):
                result.body.close()
            result.set_header("Content-Encoding", "gzip")
            result.set_header("Content-Length", str(len(body)))
            del result.headers["Accept-Ranges"]
            result.body = b"" if request.method == "HEAD" else body
        return result

    def __call__(self, environ, start_response):
        if environ["PATH_INFO"].startswith("/static/"):
            return self.assets(environ, start_response)
        # A skip POST is followed by a GET that belongs to the previous step.
        # Keep only that confirmation reachable while the next step starts.
        if (
            environ["PATH_INFO"] == "/skip-success"
            and environ["REQUEST_METHOD"] == "GET"
        ):
            skipped = self.skipped
            if skipped and monotonic() < skipped[1]:
                environ["quasarr.setup"] = True
                return skipped[0](environ, start_response)
        routes = self.routes
        if routes and routes[2] and environ["REQUEST_METHOD"] == "POST":
            # A second form submission must not save over the first while it
            # verifies credentials. The Sites editor runs concurrent previews.
            if not routes[0].config.get("quasarr.parallel_previews"):
                with self.setup_submission:
                    return self._dispatch(routes, environ, start_response)
        return self._dispatch(routes, environ, start_response)

    def _dispatch(self, routes, environ, start_response):
        if routes is None or routes is not self.routes or routes[1].is_set():
            start_response(
                "503 Service Unavailable",
                [("Retry-After", "1"), ("Cache-Control", "no-store")],
            )
            return [b""]
        app, done, setup = routes
        environ["quasarr.setup"] = setup
        environ["quasarr.step"] = done
        result = app(environ, start_response)
        if environ.get("quasarr.complete") and self.routes is routes:
            if environ["PATH_INFO"].endswith("/skip"):
                self.skipped = (app, monotonic() + 30)
            done.set()
        return result

    def _run(self):
        try:
            while self.channels and not self.stopping.is_set():
                wasyncore.loop(timeout=0.25, map=self.channels, count=1)
        finally:
            self.stopping.set()
            if self.routes is not None:
                self.routes[1].set()

    def serve(self, app, *, setup):
        from quasarr.providers import shared_state

        done = Event()
        self.routes = (app, done, setup)
        if self.thread is None:
            # Bottle already reads the forwarding headers supplied by existing
            # reverse proxies. Preserve the same WSGI environment as before.
            self.listener = create_server(
                self,
                host="0.0.0.0",
                port=shared_state.values["port"],
                # Search and verification can occupy workers for an entire
                # upstream timeout. Leave room for queue polls and the UI.
                threads=32,
                map=self.channels,
                clear_untrusted_proxy_headers=False,
            )
            self.thread = Thread(target=self._run, name="quasarr-web", daemon=True)
            self.thread.start()
        if not self.stopping.is_set():
            done.wait()
        self.routes = None
        if self.stopping.is_set():
            raise RuntimeError("Web listener stopped unexpectedly")
        return setup

    def close(self):
        if self.thread is not None:
            self.stopping.set()
            self.thread.join()
            self.listener.task_dispatcher.shutdown()
            wasyncore.close_all(self.channels)
