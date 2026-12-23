"""A restarted runtime does not inherit the processes of the run before it."""

import importlib.util
import os
import signal
import socket
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

SUPERVISOR = Path(__file__).resolve().parents[1] / "docker" / "supervisor.py"
# Reports its PID and inherited run marker, then lives as long as the test's connection.
LEFTOVER = """
import os, socket, sys
with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=60) as test:
    test.sendall(f"{os.getpid()} {os.environ['QUASARR_RUN_ID']}\\n".encode())
    test.recv(1)
"""
# Like Chromium: a process in its own session that outlives the one that started it.
LEAVE_ONE_BEHIND = """
import subprocess, sys
subprocess.Popen([sys.executable, "-c", *sys.argv[1:]], start_new_session=True)
"""


def load_supervisor():
    stub = types.ModuleType("quasarr_local_ipc")
    stub.request = lambda *args, **kwargs: None
    with patch.dict(sys.modules, {"quasarr_local_ipc": stub}):
        spec = importlib.util.spec_from_file_location("quasarr_supervisor", SUPERVISOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def has_exited(connection, timeout):
    """Whether the process at the other end is gone; needs no PID that may be reused."""
    connection.settimeout(timeout)
    try:
        return connection.recv(1) == b""
    except TimeoutError:
        return False
    except ConnectionResetError:
        return True


class SupervisorLeftoverTests(unittest.TestCase):
    def test_only_processes_of_the_given_run_are_killed(self):
        supervisor = load_supervisor()
        killed = []
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, environ in {
                "11": b"A=1\0QUASARR_RUN_ID=old\0B=2\0",
                "12": b"QUASARR_RUN_ID=older\0",
                "13": b"QUASARR_RUN_ID=new\0",
                "14": b"NOTE=QUASARR_RUN_ID=old\0",
                "15": b"",
                "self": b"QUASARR_RUN_ID=old\0",
            }.items():
                (proc / pid).mkdir()
                (proc / pid / "environ").write_bytes(environ)

            def kill(pid, _signal):
                killed.append(pid)
                (proc / str(pid) / "environ").write_bytes(b"")

            with (
                patch.object(supervisor, "_PROC", proc),
                patch.object(supervisor.os, "kill", kill),
                patch.object(supervisor.signal, "SIGKILL", 9, create=True),
            ):
                supervisor.kill_leftovers("old")
        self.assertEqual([11], killed)

    def stand_in_for_proc(self, supervisor, pid, run_id, connection):
        """Give systems without /proc one that lists only the real leftover."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environ = Path(directory.name) / str(pid) / "environ"
        environ.parent.mkdir()
        environ.write_bytes(f"QUASARR_RUN_ID={run_id}\0".encode())

        def kill(target, sig):
            self.assertEqual(pid, target)
            os.kill(target, sig)
            if has_exited(connection, 5):
                environ.write_bytes(b"")

        # Windows has no SIGKILL; there SIGTERM ends a process just as abruptly.
        sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
        for name, value in {
            "_PROC": Path(directory.name),
            "os": types.SimpleNamespace(kill=kill),
            "signal": types.SimpleNamespace(SIGKILL=sigkill),
        }.items():
            patcher = patch.object(supervisor, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_restart_kills_what_the_dead_process_left_behind(self):
        supervisor = load_supervisor()
        env = dict(os.environ)
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        listener.settimeout(10)
        port = str(listener.getsockname()[1])

        child = supervisor.Child(
            [sys.executable, "-c", LEAVE_ONE_BEHIND, LEFTOVER, port]
        )
        child.ensure(env)
        child.process.wait(timeout=10)
        connection, _ = listener.accept()
        self.addCleanup(connection.close)
        connection.settimeout(10)
        with connection.makefile() as report:
            pid, inherited_run = report.readline().split()
        first_run = child.run_id
        self.assertEqual(first_run, inherited_run)
        self.assertFalse(has_exited(connection, 0.1))
        if not Path("/proc/self/environ").exists():
            self.stand_in_for_proc(supervisor, int(pid), inherited_run, connection)
        self.addCleanup(child.reset)

        child.ensure(env)
        self.assertTrue(has_exited(connection, 5))

        child.command = [sys.executable, "-c", "import time; time.sleep(60)"]
        child.retry_at = 0
        child.ensure(env)
        self.assertNotEqual(first_run, child.run_id)
        self.assertIsNone(child.process.poll())


if __name__ == "__main__":
    unittest.main()
