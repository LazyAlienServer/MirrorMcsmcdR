import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import psutil
import pytest

from mirror_mcsmcdr.server.system_utils.port_utils import PortListener
from mirror_mcsmcdr.server.tracker import Adoption, Member, ProcessRecord, ProcessTracker, Role


@pytest.fixture
def load_tracker(tmp_path: Path) -> Callable:
    def warn(key: str, **kwargs: object) -> None:
        pytest.fail(f"Unexpected process record warning: {key} {kwargs}")

    def load() -> ProcessTracker:
        return ProcessTracker(tmp_path / "records" / "mirror.json", warn)

    return load


def test_record_round_trip() -> None:
    adoption = Adoption("screen", 42, "mirror", "3", owned=True, session_token="boot:123")
    root = Member(42, "boot:123", Role.WRAPPER)
    members = (root, Member(43, "boot:124", Role.SERVER, listened=True))
    record = ProcessRecord(2, "screen", "/mirror", "run", "mirror", root, members, True, adoption)
    assert ProcessRecord.from_json(json.loads(json.dumps(record.to_json()))) == record


def test_old_launch_and_adoption_records() -> None:
    member = {"pid": 22, "token": "123", "role": "mcdr"}
    data = {
        "generation": 1, "backend": "screen", "launch_path": "/mirror", "launch_command": "run",
        "terminal_name": "mirror", "root": member, "members": [member], "state": "active",
    }
    launch = ProcessRecord.from_json(data)
    assert launch.adoption is None
    assert launch.members == (Member(22, "123", Role.MCDR, listened=False),)
    data["adoption"] = {"console": "screen", "session_pid": 21, "session_name": "mirror", "window": "0"}
    assert ProcessRecord.from_json(data).adoption == Adoption("screen", 21, "mirror", "0", owned=False, session_token=None)


def test_registered_launch_survives_reload_and_exit(tmp_path: Path, load_tracker: Callable, mcdr: Callable) -> None:
    child = mcdr()
    listener = PortListener(0)
    load_tracker().register("subprocess", str(tmp_path), "python -m mcdreforged", "mirror", child.pid)
    tracker = load_tracker()
    live = tracker.observe(listener)
    assert live.root_alive and live.alive(Role.MCDR)
    assert live.member_pids() == {child.pid}
    assert live.record.launch_command == "python -m mcdreforged"
    assert tracker.live_processes() == ([psutil.Process(child.pid)], True)

    child.stdin.close()
    child.wait(timeout=5)
    assert tracker.live_processes() == ([], False)
    gone = tracker.observe(listener)
    assert not gone.root_alive and not gone.members
    assert not gone.record.active
    assert load_tracker().live_processes() == ([], True)


def test_adoption_replaces_launch_and_excludes_foreign_listener(
    tmp_path: Path, load_tracker: Callable, mcdr: Callable, listening_child: tuple,
) -> None:
    child, listener = listening_child
    tracker = load_tracker()
    tracker.register("subprocess", str(tmp_path), "run", "mirror", child.pid)
    launch = tracker.observe(listener)
    assert launch.root_alive and launch.alive(Role.OTHER)
    assert launch.members[0].member.listened
    assert child.pid not in launch.foreign_listeners()

    mirror = psutil.Process(mcdr().pid)
    tracker.adopt("subprocess", str(tmp_path), mirror, Adoption(None))
    adopted = load_tracker().observe(listener)
    assert adopted.record.generation > launch.record.generation
    assert adopted.record.adoption == Adoption(None)
    assert adopted.member_pids() == {mirror.pid}
    assert child.pid in adopted.foreign_listeners()


def test_observation_adds_descendant_in_parent_order(tmp_path: Path, load_tracker: Callable, server_tree: Callable) -> None:
    config = {"start_command": [sys.executable, "server.py"], "working_directory": "world"}
    (tmp_path / "config.yml").write_text(json.dumps(config), encoding="utf8")
    root, start_server = server_tree()
    tracker = load_tracker()
    tracker.register("subprocess", str(tmp_path), "MCDReforged.py", "mirror", root.pid)
    server_pid = start_server()
    assert tracker.live_processes() == ([psutil.Process(root.pid)], True)
    view = tracker.observe(PortListener(0))
    assert [(m.member.pid, m.member.role) for m in view.members] == [(root.pid, Role.MCDR), (server_pid, Role.SERVER)]
    assert load_tracker().live_processes() == ([psutil.Process(root.pid), psutil.Process(server_pid)], True)


@pytest.mark.skipif(os.name != "posix", reason="Shell exec preserves process identity on POSIX")
def test_shell_exec_promotes_root_to_mcdr(
    tmp_path: Path, load_tracker: Callable, spawn: Callable, wait_until: Callable,
) -> None:
    (tmp_path / "MCDReforged.py").write_text(
        "import sys; from pathlib import Path; Path('ready').touch(); sys.stdin.readline()", encoding="utf8",
    )
    shell = spawn("-c", 'read line; exec "$1" MCDReforged.py', "sh", sys.executable, executable="/bin/sh")
    tracker = load_tracker()
    tracker.register("subprocess", str(tmp_path), "launch", "mirror", shell.pid)
    listener = PortListener(0)
    assert tracker.observe(listener).alive(Role.WRAPPER)
    shell.stdin.write(b"go\n")
    shell.stdin.flush()
    wait_until((tmp_path / "ready").exists)
    view = tracker.observe(listener)
    assert view.root_alive and view.alive(Role.MCDR)
    assert not view.alive(Role.WRAPPER)
