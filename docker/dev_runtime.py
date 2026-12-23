"""Run the checkout on this machine with the browser runtime in Docker.

    uv run docker/dev_runtime.py

Quasarr reaches the runtime through two private Unix sockets in production. A container
cannot share those with macOS, so both are carried over its stdin and stdout. The
container publishes no port and ends together with this script.
"""

import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import types
from pathlib import Path

DOCKER = Path(__file__).resolve().parent
ROOT = DOCKER.parent
REQUEST, REPLY = b"Q", b"R"
LOG_SETTINGS = ("TZ", "QUASARR_LANGUAGE", "LOG", "LOG_COLOR", "LOG_MAX_WIDTH")
HEADER = struct.Struct("!cII")


def runtime_image():
    """The runtime the released image is built on, unless a local one is chosen."""
    dockerfile = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
    pinned = re.search(r"^ARG RUNTIME_IMAGE=(\S+)$", dockerfile, re.MULTILINE)[1]
    return os.environ.get("QUASARR_RUNTIME_IMAGE") or pinned


def read_message(stream):
    """One length-prefixed message as quasarr_local_ipc sends it, prefix included."""
    prefix = stream.read(4)
    if len(prefix) < 4:
        return b""
    (size,) = struct.unpack("!I", prefix)
    body = stream.read(size)
    return prefix + body if len(body) == size else b""


class Tunnel:
    """Offer the other side's socket at listen_path and answer it from connect_path."""

    def __init__(self, reader, writer, listen_path, connect_path):
        self.reader = reader
        self.writer = writer
        self.listen_path = listen_path
        self.connect_path = connect_path
        self.lock = threading.Lock()
        self.waiting = {}
        self.last_id = 0
        self.ended = False

    def send(self, kind, number, message):
        packet = HEADER.pack(kind, number, len(message)) + message
        with self.lock:
            try:
                self.writer.write(packet)
                self.writer.flush()
            except ValueError as error:
                # Shutdown closed the writer on this side: same as a broken pipe.
                raise BrokenPipeError("tunnel is closed") from error

    def forward(self, connection):
        """Carry a local request to the other side and its reply back."""
        with connection, connection.makefile("rb") as stream:
            message = read_message(stream)
            if not message:
                return
            with self.lock:
                if self.ended:
                    return  # nobody is left to deliver a reply
                self.last_id += 1
                number = self.last_id
                self.waiting[number] = connection.dup()
        try:
            self.send(REQUEST, number, message)
        except OSError:
            self.deliver(number, b"")

    def deliver(self, number, message):
        with self.lock:
            connection = self.waiting.pop(number, None)
        if connection:
            with connection:
                try:
                    connection.sendall(message)
                except OSError:
                    pass  # the caller stopped waiting

    def answer(self, number, message):
        """Ask the local socket on behalf of the other side."""
        reply = b""
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.connect(self.connect_path)
                connection.sendall(message)
                with connection.makefile("rb") as stream:
                    reply = read_message(stream)
        except OSError:
            pass  # an empty reply closes the caller's connection, like a dead socket
        try:
            self.send(REPLY, number, reply)
        except OSError:
            pass

    def accept(self, listener):
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return  # run() has ended and closed the listener
            threading.Thread(
                target=self.forward, args=(connection,), daemon=True
            ).start()

    def end(self):
        """Close every caller whose reply can no longer arrive."""
        with self.lock:
            self.ended = True
            pending = list(self.waiting)
        for number in pending:
            self.deliver(number, b"")

    def run(self):
        """Serve until the other side is gone."""
        try:
            self.serve()
        finally:
            self.end()

    def serve(self):
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(self.listen_path)
            os.chmod(self.listen_path, 0o600)
            listener.listen(16)
            threading.Thread(target=self.accept, args=(listener,), daemon=True).start()
            while len(header := self.reader.read(HEADER.size)) == HEADER.size:
                kind, number, size = HEADER.unpack(header)
                message = self.reader.read(size)
                if len(message) < size:
                    break
                target = self.answer if kind == REQUEST else self.deliver
                threading.Thread(
                    target=target, args=(number, message), daemon=True
                ).start()


def run_container():
    """Run the production supervisor with the tunnel in place of Quasarr."""
    # Only the package path: importing Quasarr itself needs its full dependencies.
    package = types.ModuleType("quasarr")
    package.__path__ = [str(ROOT / "quasarr")]
    sys.modules["quasarr"] = package
    sys.path.insert(0, str(DOCKER))
    import supervisor

    # The tunnel owns stdout. Everything else logs to stderr.
    tunnel = os.dup(1)
    os.dup2(2, 1)
    command = (sys.executable, __file__, "--tunnel", str(tunnel))
    return supervisor.main(command, pass_fds=(tunnel,))


def run_container_tunnel(descriptor):
    with open(descriptor, "wb") as writer:
        Tunnel(
            sys.stdin.buffer,
            writer,
            os.environ["QUASARR_HELPER_SOCKET"],
            os.environ["QUASARR_BROWSER_SOCKET"],
        ).run()
    return 1  # nonzero stops the supervisor and with it the container


def run_host():
    if not hasattr(socket, "AF_UNIX"):
        return "This needs Unix sockets. On Windows, run it inside WSL."
    docker = shutil.which("docker")
    if not docker:
        return "This needs Docker for the browser runtime."
    image = runtime_image()
    with tempfile.TemporaryDirectory(prefix="quasarr-", dir="/tmp") as directory:
        # The image ships the transport it speaks, so both sides always match.
        transport = subprocess.run(
            [docker, "run", "--rm", "--entrypoint", "cat", image]
            + ["/quasarr_local_ipc.py"],
            stdout=subprocess.PIPE,
        )
        if transport.returncode:
            return transport.returncode
        Path(directory, "quasarr_local_ipc.py").write_bytes(transport.stdout)
        browser_socket = directory + "/browser.sock"
        helper_socket = directory + "/helper.sock"

        container = subprocess.Popen(
            [docker, "run", "--rm", "--interactive"]
            + [f"--env={name}" for name in LOG_SETTINGS]
            + ["--volume", f"{DOCKER}:/workspace/docker:ro"]
            + ["--volume", f"{ROOT / 'quasarr'}:/workspace/quasarr:ro"]
            + ["--entrypoint", "/usr/bin/dumb-init", image, "--"]
            + ["/.venv/bin/python3", "/workspace/docker/dev_runtime.py", "--container"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # Ctrl+C is for Quasarr; the container ends when its stdin closes.
            start_new_session=True,
        )
        tunnel = Tunnel(
            container.stdout, container.stdin, browser_socket, helper_socket
        )
        threading.Thread(target=tunnel.run, daemon=True).start()

        os.environ["QUASARR_BROWSER_SOCKET"] = browser_socket
        os.environ["QUASARR_HELPER_SOCKET"] = helper_socket
        os.environ["PYTHONPATH"] = os.pathsep.join(
            filter(None, (directory, os.environ.get("PYTHONPATH")))
        )
        app = subprocess.Popen([sys.executable, str(ROOT / "Quasarr.py")], cwd=ROOT)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, lambda *_: app.terminate())
        try:
            return app.wait()
        finally:
            container.stdin.close()
            container.wait()


def main(arguments):
    if arguments[:1] == ["--container"]:
        return run_container()
    if arguments[:1] == ["--tunnel"]:
        return run_container_tunnel(int(arguments[1]))
    return run_host()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
