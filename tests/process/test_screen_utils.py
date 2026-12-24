import shlex
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mirror_mcsmcdr.server.system_utils.screen_utils import Screen, ScreenError, ScreenMissing


def test_missing_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ScreenMissing):
        Screen.require()


@pytest.mark.parametrize("name", ["", "session\nname", "界" * 22])
def test_invalid_session_name(tmp_path: Path, name: str) -> None:
    with pytest.raises(ScreenError):
        Screen(name, str(tmp_path))


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Screen]:
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setenv("SCREENRC", "/dev/null")
    monkeypatch.delenv("STY", raising=False)
    name = f"mirror-test-{uuid.uuid4().hex}"
    screen = Screen(name, str(tmp_path))
    try:
        yield screen
    finally:
        # Also close a session that started but failed discovery before create assigned a pid.
        subprocess.run(["screen", "-S", name, "-X", "quit"], capture_output=True, timeout=5)


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("screen"), reason="Requires GNU screen on Linux")
def test_detached_session_receives_literal_command(tmp_path: Path, session: Screen, wait_until: Callable) -> None:
    (tmp_path / "console.py").write_text("""
from pathlib import Path
Path('ready').touch()
Path('reply.tmp').write_text(input())
Path('reply.tmp').rename('reply')
input()
""", encoding="utf8")
    session.create(f"{shlex.quote(sys.executable)} console.py")
    wait_until((tmp_path / "ready").exists)
    assert session.exists()
    assert Screen(session.name, session.path, session.pid).exists()
    assert not Screen(session.name, session.path, session.pid, token="wrong").exists()
    command = r"say $HOME ^A \path"
    session.send(command)
    reply = tmp_path / "reply"
    wait_until(reply.exists)
    assert reply.read_text() == command
    session.quit()
    wait_until(lambda: not session.exists())
    with pytest.raises(ScreenError):
        session.send("stop")
