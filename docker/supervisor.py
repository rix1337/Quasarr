"""Run Quasarr and its embedded runtime under dumb-init."""

import os
import signal
import subprocess
import tempfile
import time
from urllib.parse import quote

from quasarr_local_ipc import request
from requests import RequestException


def stop_process(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class Child:
    def __init__(self, command, *, quiet=False):
        self.command = command
        self.quiet = quiet
        self.process = None
        self.started = 0
        self.retry_at = 0
        self.delay = 1

    def ensure(self, env):
        now = time.monotonic()
        if self.process:
            if self.process.poll() is None:
                return
            self.process = None
            if now - self.started >= 60:
                self.delay = 1
            self.defer(now)
        if now < self.retry_at:
            return

        output = subprocess.DEVNULL if self.quiet else None
        try:
            self.process = subprocess.Popen(
                self.command, env=env, stdout=output, stderr=output
            )
            self.started = now
        except OSError:
            self.defer(now)

    def defer(self, now):
        self.retry_at = now + self.delay
        self.delay = min(60, self.delay * 2)

    def reset(self):
        stop_process(self.process)
        self.process = None
        self.retry_at = 0
        self.delay = 1


def main():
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
        browser = Child([runtime, "-m", "rix.flaresolverr.flaresolverr"])
        worker = Child([runtime, "-m", "rix.service"], quiet=True)
        app = None
        revision = None
        worker_env = None
        check_at = 0
        try:
            while not stopping:
                browser.ensure(env)
                if app is None:
                    app = subprocess.Popen(["quasarr"], env=env)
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
