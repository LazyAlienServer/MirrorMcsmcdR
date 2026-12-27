import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import psutil
import pytest

from mirror_mcsmcdr.server.system_utils.port_utils import PortListener


@pytest.fixture
def wait_until() -> Callable:
    def wait(condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not condition():
            if time.monotonic() >= deadline:
                pytest.fail(f"Timed out waiting for {condition}")
            time.sleep(0.02)

    return wait


@pytest.fixture
def spawn(tmp_path: Path, request: pytest.FixtureRequest, wait_until: Callable) -> Callable:
    def start(*args: str, cwd: Path = tmp_path, executable: str = sys.executable) -> subprocess.Popen:
        child = subprocess.Popen(
            [executable, *args], stdin=subprocess.PIPE, cwd=cwd,
            env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"},
        )

        def cleanup() -> None:
            child.stdin.close()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)

        request.addfinalizer(cleanup)
        # On Linux, Popen returns shortly before the arguments of the new program can be read.
        wait_until(lambda: bool(psutil.Process(child.pid).cmdline()))
        return child

    return start


@pytest.fixture
def mcdr(tmp_path: Path, spawn: Callable) -> Callable:
    # The local module shadows the installed MCDR only in the child interpreter.
    (tmp_path / "mcdreforged.py").write_text("import sys; sys.stdin.readline()", encoding="utf8")

    def launch(*args: str, cwd: Path = tmp_path) -> subprocess.Popen:
        return spawn("-m", "mcdreforged", *args, cwd=cwd)

    return launch


@pytest.fixture
def listening_child(tmp_path: Path, spawn: Callable, wait_until: Callable) -> tuple[subprocess.Popen, PortListener]:
    child = spawn("-c", """
import socket, sys
from pathlib import Path
sock = socket.socket()
sock.bind(('127.0.0.1', 0))
sock.listen()
Path('port.tmp').write_text(str(sock.getsockname()[1]))
Path('port.tmp').rename('port')
sys.stdin.readline()
""")
    port = tmp_path / "port"
    wait_until(port.exists)
    return child, PortListener(int(port.read_text()))


@pytest.fixture
def server_tree(tmp_path: Path, spawn: Callable, wait_until: Callable) -> Callable:
    # The parent gates startup. Closing the fixture's pipe releases the server and lets its parent reap it.
    (tmp_path / "MCDReforged.py").write_text("""
import subprocess, sys
if sys.stdin.readline():
    subprocess.run([sys.executable, 'server.py'], cwd='world', check=True)
""", encoding="utf8")
    directory = tmp_path / "world"
    directory.mkdir()
    (directory / "server.py").write_text("""
import os, sys
from pathlib import Path
Path('pid.tmp').write_text(str(os.getpid()))
Path('pid.tmp').rename('pid')
sys.stdin.readline()
""", encoding="utf8")

    def launch(*args: str) -> tuple[subprocess.Popen, Callable[[], int]]:
        root = spawn("MCDReforged.py", *args)

        def start_server() -> int:
            root.stdin.write(b"start\n")
            root.stdin.flush()
            pid_file = directory / "pid"
            wait_until(pid_file.exists)
            return int(pid_file.read_text())

        return root, start_server

    return launch
