import platform
import sys
from pathlib import Path

import pytest

from mirror_mcsmcdr.config import MirrorConfig
from mirror_mcsmcdr.server import ProcessTracker, build_backends


@pytest.mark.parametrize(("build", "system", "proxy_type", "names", "reasons"), [
    ("linux", "Linux", "windows", [], ["windows_only"]),
    ("darwin", "Darwin", "windows", [], ["windows_only"]),
    ("win32", "Windows", "windows", ["windows"], []),
    ("win32", "Windows", None, ["windows"], []),
    # The build decides, not the reported name.
    ("win32", "", "windows", ["windows"], []),
    ("win32", "", None, ["windows"], []),
    ("linux", "Linux", "subprocess", ["subprocess"], []),
])
def test_windows_proxy_needs_a_windows_python(tmp_path: Path, monkeypatch, build, system, proxy_type, names, reasons) -> None:
    monkeypatch.setattr(sys, "platform", build)
    monkeypatch.setattr(platform, "system", lambda: system)
    config = MirrorConfig.deserialize({
        "root_path": str(tmp_path),
        "terminal": {"enable": True, "proxy_type": proxy_type, "port": 19401},
    })
    tracker = ProcessTracker(tmp_path / "process.json", lambda key, **kwargs: None)

    backends, errors = build_backends(config, tracker)

    assert [error.reason for error in errors] == reasons
    assert [backend.name for backend in backends] == names
