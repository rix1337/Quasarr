"""A restarted runtime does not inherit the processes of the run before it."""

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

SUPERVISOR = Path(__file__).resolve().parents[1] / "docker" / "supervisor.py"
# Like Chromium: a process in its own session that outlives the one that started it.
LEAVE_ONE_BEHIND = """
import pathlib, subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
)
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
"""


def load_supervisor():
    stub = types.ModuleType("quasarr_local_ipc")
    stub.request = lambda *args, **kwargs: None
    with patch.dict(sys.modules, {"quasarr_local_ipc": stub}):
        spec = importlib.util.spec_from_file_location("quasarr_supervisor", SUPERVISOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def is_running(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state != "Z"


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

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "needs /proc")
    def test_restart_kills_what_the_dead_process_left_behind(self):
        supervisor = load_supervisor()
        env = dict(os.environ)
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            child = supervisor.Child(
                [sys.executable, "-c", LEAVE_ONE_BEHIND, str(pid_file)]
            )
            child.ensure(env)
            child.process.wait(timeout=10)
            leftover = int(pid_file.read_text())
        first_run = child.run_id
        self.assertTrue(is_running(leftover))

        child.ensure(env)
        self.assertFalse(is_running(leftover))

        child.command = [sys.executable, "-c", "import time; time.sleep(60)"]
        child.retry_at = 0
        child.ensure(env)
        self.addCleanup(child.reset)
        self.assertNotEqual(first_run, child.run_id)
        self.assertIsNone(child.process.poll())


if __name__ == "__main__":
    unittest.main()
