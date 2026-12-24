import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

import psutil
import pytest

from mirror_mcsmcdr.server.status import Origin, ProcessInfo
from mirror_mcsmcdr.server.system_utils import process_utils as processes


def test_identity_and_exit(mcdr: Callable) -> None:
    child = mcdr()
    process = psutil.Process(child.pid)
    assert processes.is_alive(process)
    assert processes.identity(process) == (child.pid, processes.start_token(psutil.Process(child.pid)))
    child.stdin.close()
    child.wait(timeout=5)
    assert not processes.is_alive(process)


@pytest.mark.skipif(os.name != "posix", reason="Only POSIX retains an unreaped zombie")
def test_zombie_is_not_alive(mcdr: Callable, wait_until: Callable) -> None:
    child = mcdr()
    process = psutil.Process(child.pid)
    child.stdin.close()
    wait_until(lambda: process.status() == psutil.STATUS_ZOMBIE)
    assert not processes.is_alive(process)


@pytest.mark.parametrize(("script", "expected"), [
    ("MCDReforged.py", True),
    ("mcdreforged", True),
    ("ordinary.py", False),
])
def test_script_role(tmp_path: Path, spawn: Callable, script: str, expected: bool) -> None:
    (tmp_path / script).write_text("import sys; sys.stdin.readline()", encoding="utf8")
    child = spawn("-X", "dev", script, "-m", "mcdreforged")
    process = psutil.Process(child.pid)
    assert processes.is_mcdr(process) is expected
    assert not processes.is_shell(process)
    assert not processes.is_console_host(process)


def test_command_bearing_shell_is_not_mcdr(spawn: Callable) -> None:
    if sys.platform == "win32":
        child = spawn("/D", "/C", "set /p line=python -m mcdreforged", executable="cmd.exe")
    else:
        child = spawn("-c", "read line # python -m mcdreforged", executable="/bin/sh")
    process = psutil.Process(child.pid)
    assert processes.is_shell(process)
    assert not processes.is_mcdr(process)


def test_discovery_by_cwd_name_and_exclusion(tmp_path: Path, mcdr: Callable, spawn: Callable) -> None:
    other = tmp_path / "other"
    other.mkdir()
    mirror = mcdr()
    mcdr(cwd=other)
    plain = spawn("-c", "import sys; sys.stdin.readline()", "-m", "mcdreforged")
    process = psutil.Process(mirror.pid)
    assert processes.is_mcdr(process)
    assert not processes.is_mcdr(psutil.Process(plain.pid))
    path = str(tmp_path)
    assert processes.find_mcdr_in(path, set()) == [process]
    assert processes.find_mcdr_in(path, {mirror.pid}) == []
    python = re.compile(re.escape(process.name()))
    assert {p.pid for p in processes.find_java_in(path, set(), python)} == {mirror.pid, plain.pid}
    assert processes.find_java_in(path, {plain.pid}, python) == [process]
    assert processes.find_java_in(path, set(), re.compile("^not-python$")) == []


def test_lineage_and_process_report(mcdr: Callable) -> None:
    child = mcdr()
    assert {os.getpid(), os.getppid()} <= processes.own_lineage()
    process = next(p for p in processes.all_processes() if p.pid == child.pid)
    assert processes.describe(process, Origin.UNTRACKED) == ProcessInfo(
        child.pid, process.name(), f"{sys.executable} -m mcdreforged", Origin.UNTRACKED,
    )


@pytest.mark.parametrize("config_args", [("--config", "custom.yml"), ("--config=custom.yml",)])
def test_server_needs_matching_command_and_directory(tmp_path: Path, server_tree: Callable, config_args: tuple) -> None:
    root, start_server = server_tree(*config_args)
    mirror = psutil.Process(root.pid)
    server = psutil.Process(start_server())
    command = [sys.executable, "server.py"]
    config = tmp_path / "custom.yml"
    for cwd, args, expected in [("world", command, True), (".", command, False), ("world", command + ["extra"], False)]:
        config.write_text(json.dumps({"start_command": args, "working_directory": cwd}), encoding="utf8")
        assert processes.is_server_of(server, mirror) is expected
    config.unlink()
    assert not processes.is_server_of(server, mirror)
