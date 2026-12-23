"""Run Quasarr and its embedded runtime under dumb-init."""

import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Thread
from urllib.parse import quote
from uuid import uuid4

from quasarr_local_ipc import request
from requests import RequestException

from quasarr.providers.log import configure_error_log, get_logger

_BROWSER_LOG_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} (TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|CRIT(?:ICAL)?) +(.*)$"
)
_PROC = Path("/proc")
_RUN_ID = "QUASARR_RUN_ID"


def relay_browser_logs(stream, default_level):
    log = get_logger("browser")
    levels = {
        "TRACE": log.trace,
        "DEBUG": log.debug,
        "INFO": log.info,
        "WARN": log.warn,
        "WARNING": log.warn,
        "ERROR": log.error,
        "CRIT": log.crit,
        "CRITICAL": log.crit,
    }
    level = default_level
    with stream:
        for line in stream:
            message = line.rstrip("\r\n")
            match = _BROWSER_LOG_LINE.fullmatch(message)
            if match:
                level, message = match.groups()
            elif message.startswith("Traceback (most recent call last):"):
                level = "ERROR"
            elif message and not message[0].isspace() and level != "ERROR":
                level = default_level
            if message.startswith("Browser ready:"):
                details = message.removeprefix("Browser ready:").split(" on ", 1)[0]
                version = details.strip()
                message = (
                    f"Browser Running: {version}" if version else "Browser Running"
                )
            levels[level]("{}", message)


def stop_process(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def kill_leftovers(run_id):
    """Kill everything a supervised process started and did not take down with it.

    Chromium runs in its own session and belongs to dumb-init, so neither the process
    group nor the parent leads back to the run. The inherited environment does.
    """
    marker = f"{_RUN_ID}={run_id}".encode()
    for _ in range(10):
        found = False
        for entry in _PROC.glob("[0-9]*"):
            try:
                if marker in (entry / "environ").read_bytes().split(b"\0"):
                    found = True
                    os.kill(int(entry.name), signal.SIGKILL)
            except OSError:
                continue
        if not found:
            return
        time.sleep(0.1)


class Child:
    def __init__(self, command, *, quiet=False, relay_logs=False):
        self.command = command
        self.quiet = quiet
        self.relay_logs = relay_logs
        self.process = None
        self.run_id = None
        self.started = 0
        self.retry_at = 0
        self.delay = 1

    def ensure(self, env):
        now = time.monotonic()
        if self.process:
            if self.process.poll() is None:
                return
            self.process = None
            kill_leftovers(self.run_id)
            if now - self.started >= 60:
                self.delay = 1
            self.defer(now)
        if now < self.retry_at:
            return

        output = subprocess.DEVNULL if self.quiet else None
        self.run_id = uuid4().hex
        try:
            self.process = subprocess.Popen(
                self.command,
                env={**env, _RUN_ID: self.run_id},
                stdout=subprocess.PIPE if self.relay_logs else output,
                stderr=subprocess.PIPE if self.relay_logs else output,
                text=self.relay_logs,
                errors="replace" if self.relay_logs else None,
            )
            if self.relay_logs:
                for stream, level in (
                    (self.process.stdout, "INFO"),
                    (self.process.stderr, "ERROR"),
                ):
                    Thread(
                        target=relay_browser_logs, args=(stream, level), daemon=True
                    ).start()
            self.started = now
        except OSError:
            self.defer(now)

    def defer(self, now):
        self.retry_at = now + self.delay
        self.delay = min(60, self.delay * 2)

    def reset(self):
        stop_process(self.process)
        if self.process:
            kill_leftovers(self.run_id)
        self.process = None
        self.retry_at = 0
        self.delay = 1


def main(app_command=("quasarr",), **app_options):
    configure_error_log("/config")
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    with tempfile.TemporaryDirectory(prefix="quasarr-", dir="/run") as directory:
        browser_socket = directory + "/browser.sock"
        helper_socket = directory + "/helper.sock"
        helper_url = "unix+json://" + quote(helper_socket, safe="")
        env = dict(
            os.environ,
            QUASARR_BROWSER_SOCKET=browser_socket,
            QUASARR_HELPER_SOCKET=helper_socket,
        )
        # The protected runtime derives its key from the build-time executable path.
        runtime = ".venv/bin/python3"
        browser = Child(
            [runtime, "-m", "rix.flaresolverr.flaresolverr"], relay_logs=True
        )
        worker = Child([runtime, "-m", "rix.service"], quiet=True)
        app = None
        revision = None
        worker_env = None
        check_at = 0
        try:
            while not stopping:
                browser.ensure(env)
                if app is None:
                    app = subprocess.Popen(app_command, env=env, **app_options)
                elif app.poll() is not None:
                    if app.returncode:
                        return app.returncode
                    worker.reset()
                    worker_env = None
                    revision = None
                    app = None
                    time.sleep(2)
                    continue
                if time.monotonic() >= check_at:
                    check_at = time.monotonic() + 2
                    try:
                        reply = request(
                            "get",
                            helper_url + "/sponsors_helper/api/runtime/",
                            timeout=1,
                        )
                        reply.raise_for_status()
                        settings = reply.json()
                        current = (
                            settings["revision"] if settings["github_token"] else None
                        )
                    except (RequestException, ValueError, KeyError):
                        current = None
                    if current != revision:
                        worker.reset()
                        revision = current
                        worker_env = None
                        if current:
                            worker_env = dict(
                                env,
                                QUASARR_URL=helper_url,
                                QUASARR_API_KEY="local",
                                QUASARR_HELPER_REVISION=revision,
                                APIKEY_2CAPTCHA=settings["twocaptcha"],
                                DEATHBYCAPTCHA_TOKEN=settings["deathbycaptcha"],
                            )
                if worker_env:
                    worker.ensure(worker_env)
                time.sleep(0.25)
            return 0
        finally:
            worker.reset()
            stop_process(app)
            browser.reset()


if __name__ == "__main__":
    raise SystemExit(main())
