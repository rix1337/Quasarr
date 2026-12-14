"""One listener for the ordered setup steps and the complete Bottle app."""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from bottle import Bottle, request, static_file
from waitress import create_server, wasyncore

_current = ContextVar("web_server")
_STATIC = Path(__file__).resolve().parents[1] / "web" / "static"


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
        return static_file(
            filename,
            root=str(_STATIC),
            headers={
                "Cache-Control": "public, max-age=0, must-revalidate",
                "X-Content-Type-Options": "nosniff",
            },
        )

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
