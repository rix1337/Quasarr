"""The development tunnel carries both private sockets over one pair of pipes."""

import importlib.util
import os
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "docker" / "dev_runtime.py"


def load():
    spec = importlib.util.spec_from_file_location("quasarr_dev_runtime", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def message(body):
    return struct.pack("!I", len(body)) + body


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "needs Unix sockets")
class TunnelTests(unittest.TestCase):
    def setUp(self):
        self.runtime = load()
        self.directory = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        near_read, far_write = os.pipe()
        far_read, near_write = os.pipe()
        self.near = [os.fdopen(near_read, "rb"), os.fdopen(near_write, "wb")]
        self.far = [os.fdopen(far_read, "rb"), os.fdopen(far_write, "wb")]
        self.threads = []
        self.tunnels = []
        self.addCleanup(self.stop)
        # Each side offers the socket that really lives on the other one.
        self.start(self.near, "near-browser", "near-helper")
        self.start(self.far, "far-helper", "far-browser")

    def path(self, name):
        return f"{self.directory}/{name}"

    def start(self, streams, listen, connect):
        tunnel = self.runtime.Tunnel(*streams, self.path(listen), self.path(connect))
        thread = threading.Thread(target=tunnel.run, daemon=True)
        thread.start()
        self.threads.append(thread)
        self.tunnels.append(tunnel)

    def stop(self):
        for streams in (self.near, self.far):
            streams[1].close()
        for thread in self.threads:
            thread.join(5)
        for streams in (self.near, self.far):
            streams[0].close()

    def serve(self, name, answer):
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(self.path(name))
        listener.listen()
        self.addCleanup(listener.close)

        def handle(connection):
            with connection, connection.makefile("rb") as stream:
                body = self.runtime.read_message(stream)[4:]
                connection.sendall(message(answer(body)))

        def accept():
            while True:
                try:
                    connection, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=handle, args=(connection,), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()

    def ask(self, name, body):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(5)
            for _ in range(500):
                try:
                    connection.connect(self.path(name))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    threading.Event().wait(0.01)
            connection.sendall(message(body))
            with connection.makefile("rb") as stream:
                return self.runtime.read_message(stream)[4:]

    def test_both_directions_reach_the_other_side(self):
        self.serve("far-browser", lambda body: b"browser " + body)
        self.serve("near-helper", lambda body: b"helper " + body)
        self.assertEqual(b"browser x", self.ask("near-browser", b"x"))
        self.assertEqual(b"helper y", self.ask("far-helper", b"y"))

    def test_a_slow_request_does_not_hold_up_or_swap_with_a_fast_one(self):
        release = threading.Event()

        def answer(body):
            if body == b"slow":
                release.wait(5)
            return body

        self.serve("far-browser", answer)
        replies = []
        slow = threading.Thread(
            target=lambda: replies.append(self.ask("near-browser", b"slow"))
        )
        slow.start()
        self.assertEqual(b"fast", self.ask("near-browser", b"fast"))
        self.assertEqual([], replies)
        release.set()
        slow.join(5)
        self.assertEqual([b"slow"], replies)

    def test_a_missing_service_closes_the_connection(self):
        self.assertEqual(b"", self.ask("near-browser", b"x"))

    def test_a_request_after_shutdown_closes_the_connection(self):
        self.near[1].close()
        tunnel = self.runtime.Tunnel(*self.near, self.path("a"), self.path("b"))
        caller, connection = socket.socketpair(socket.AF_UNIX)
        with caller:
            caller.settimeout(5)
            caller.sendall(message(b"x"))
            tunnel.forward(connection)
            self.assertEqual(b"", caller.recv(1))
        self.assertEqual({}, tunnel.waiting)

    def test_the_other_side_ending_closes_pending_and_later_requests(self):
        reached, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def answer(body):
            reached.set()
            release.wait(10)
            return body

        self.serve("far-browser", answer)
        replies = []
        pending = threading.Thread(
            target=lambda: replies.append(self.ask("near-browser", b"x")), daemon=True
        )
        pending.start()
        self.assertTrue(reached.wait(5))
        self.far[1].close()
        pending.join(3)
        self.assertEqual([b""], replies)

        # A request accepted just before the end must not start waiting after it.
        near = self.tunnels[0]
        caller, connection = socket.socketpair(socket.AF_UNIX)
        with caller:
            caller.settimeout(5)
            caller.sendall(message(b"y"))
            near.forward(connection)
            self.assertEqual(b"", caller.recv(1))
        self.assertEqual({}, near.waiting)

    def test_a_reply_after_shutdown_is_dropped(self):
        self.serve("late-helper", lambda body: self.near[1].close() or body)
        tunnel = self.runtime.Tunnel(
            *self.near, self.path("a"), self.path("late-helper")
        )
        tunnel.answer(1, message(b"x"))
        self.assertTrue(self.near[1].closed)


if __name__ == "__main__":
    unittest.main()
