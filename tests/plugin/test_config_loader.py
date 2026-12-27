import os
import re
from pathlib import Path
from typing import Any

import pytest
from mcdreforged.api.all import RText
from ruamel.yaml import YAML

import mirror_mcsmcdr
from mirror_mcsmcdr.config import ConfigFileError, MirrorConfig, MultiConfigLoader

REPO_ROOT = Path(mirror_mcsmcdr.__file__).resolve().parent.parent
HEADER = {
    "en_us": "# Configuration file for MirrorMcsmcdR",
    "zh_cn": "# MirrorMcsmcdR 配置文件",
}
# A field comment from each template, to tell kept annotations from a bare dump.
FIELD_COMMENT = {
    "en_us": "# Whether the mirror server is run by MCDReforged",
    "zh_cn": "# 镜像服是否由 MCDReforged 运行",
}
# docs/zh/configuration.md "未知项": config.yml.<time>-<content hash>.bak; plan F1: 6 hex digits.
BACKUP_NAME = re.compile(r"config\.yml\.\d{8}-\d{6}-[0-9a-f]{6}\.bak")
OLD_MTIME_NS = 1_000_000_000 * 10**9


class FakeText(RText):
    def __init__(self, key: str, kwargs: dict[str, Any]) -> None:
        super().__init__(key)
        self.key = key
        self.kwargs = kwargs


class FakeLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, Any]] = []

    def info(self, msg: Any) -> None:
        self.records.append(("info", msg))

    def warning(self, msg: Any) -> None:
        self.records.append(("warning", msg))


class FakeServer:
    """Only what MultiConfigLoader calls on a PluginServerInterface."""

    def __init__(self, data_folder: Path, language: str) -> None:
        self.data_folder = data_folder
        self.language = language
        self.logger = FakeLogger()
        self.broadcasts: list[Any] = []

    def get_data_folder(self) -> str:
        return str(self.data_folder)

    def get_mcdr_language(self) -> str:
        return self.language

    def open_bundled_file(self, name: str):
        return (REPO_ROOT / name).open("rb")

    def rtr(self, key: str, **kwargs: Any) -> FakeText:
        return FakeText(key, kwargs)

    def broadcast(self, text: Any) -> None:
        self.broadcasts.append(text)

    def logged(self, short_key: str) -> list[FakeText]:
        key = f"mirror_mcsmcdr.config_loader.{short_key}"
        return [msg for _, msg in self.logger.records if isinstance(msg, FakeText) and msg.key == key]


def make_loader(tmp_path: Path, language: str = "en_us") -> tuple[MultiConfigLoader, FakeServer]:
    server = FakeServer(tmp_path, language)
    return MultiConfigLoader(server), server  # type: ignore[arg-type]


def write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf8")
    os.utime(path, ns=(OLD_MTIME_NS, OLD_MTIME_NS))
    return path


def read_yaml(path: Path) -> Any:
    return YAML(typ="safe").load(path.read_text(encoding="utf8"))


def backups(tmp_path: Path) -> list[Path]:
    return [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]


@pytest.mark.parametrize(("language", "template"), [("en_us", "en_us"), ("zh_cn", "zh_cn"), ("fr_fr", "en_us")])
def test_first_load_writes_template_of_mcdr_language(tmp_path: Path, language: str, template: str) -> None:
    loader, server = make_loader(tmp_path, language)
    loader.load()

    text = (tmp_path / "config.yml").read_text(encoding="utf8")
    assert text.startswith(HEADER[template])
    assert FIELD_COMMENT[template] in text
    assert read_yaml(tmp_path / "config.yml") == {"!!mirror": MirrorConfig().serialize()}
    assert server.logged("created")
    assert loader.get_all_prefix() == ["!!mirror"]
    assert backups(tmp_path) == []


def test_partial_user_config_keeps_values_and_gains_template_comments(tmp_path: Path) -> None:
    write_config(tmp_path, '"!!mirror":\n  root_path: ./Other\n  is_mcdr: false\n  sync:\n    world: [a, b]\n')
    loader, server = make_loader(tmp_path, "zh_cn")
    loader.load()

    text = (tmp_path / "config.yml").read_text(encoding="utf8")
    assert text.startswith(HEADER["zh_cn"])
    assert FIELD_COMMENT["zh_cn"] in text
    entry = read_yaml(tmp_path / "config.yml")["!!mirror"]
    assert (entry["root_path"], entry["is_mcdr"], entry["sync"]["world"]) == ("./Other", False, ["a", "b"])
    # Missing keys are filled with defaults.
    assert entry["command"]["permission"]["stop"] == 2
    assert server.logged("merged")
    assert backups(tmp_path) == []
    config = loader.get_mirror_config("!!mirror")
    assert (config.root_path, config.is_mcdr, config.sync.world) == ("./Other", False, ["a", "b"])


def test_unknown_keys_are_reported_backed_up_and_removed(tmp_path: Path) -> None:
    original = (
        '"!!mirror":\n'
        '  rcon:\n    enable: true\n'
        '  terminal:\n    launch_path: ./Old\n    enable: true\n'
        '"!!mirror2":\n'
        '  display:\n    server_name: Second\n    colour: red\n'
        '  display.typo: 1\n'
    )
    path = write_config(tmp_path, original)
    loader, server = make_loader(tmp_path)
    loader.load()

    reported = {(t.kwargs["prefix"], t.kwargs["path"]) for t in server.logged("unknown_key")}
    assert reported == {
        ("!!mirror", "rcon"),
        ("!!mirror", "terminal.launch_path"),
        ("!!mirror2", "display.colour"),
        ("!!mirror2", "display.typo"),
    }
    # One in-game line pointing to the console (plan F1).
    assert len(server.broadcasts) == 1
    assert "mirror_mcsmcdr.config_loader.unknown_removed" in server.broadcasts[0].to_plain_text()

    [backup] = backups(tmp_path)
    assert BACKUP_NAME.fullmatch(backup.name)
    assert backup.read_text(encoding="utf8") == original
    assert server.logged("backup")

    saved = read_yaml(path)
    assert "rcon" not in saved["!!mirror"]
    assert "launch_path" not in saved["!!mirror"]["terminal"]
    assert saved["!!mirror"]["terminal"]["enable"] is True
    # Later prefixes are cleaned in the file too, and stay sparse.
    assert saved["!!mirror2"] == {"display": {"server_name": "Second"}}
    assert loader.get_mirror_config("!!mirror2").display.server_name == "Second"


def test_complete_config_is_not_rewritten(tmp_path: Path) -> None:
    make_loader(tmp_path)[0].load()
    path = tmp_path / "config.yml"
    text = path.read_text(encoding="utf8").replace("root_path: ./Mirror", "root_path: ./Edited", 1)
    text += "# my own note\n"
    write_config(tmp_path, text)

    loader, server = make_loader(tmp_path)
    loader.load()

    assert path.stat().st_mtime_ns == OLD_MTIME_NS
    assert path.read_text(encoding="utf8") == text
    assert backups(tmp_path) == []
    assert not server.logged("merged") and not server.logged("created")
    assert loader.get_mirror_config("!!mirror").root_path == "./Edited"


def test_later_prefixes_inherit_from_the_first(tmp_path: Path) -> None:
    write_config(tmp_path, (
        '"!!mirror":\n'
        '  root_path: ./A\n'
        '  mcsm:\n    uuid: first-uuid\n'
        '  terminal:\n    terminal_name: Main\n'
        '"!!mirror2":\n'
        '  root_path: ./B\n'
        '  display.server_name: Second\n'
        '"!!mirror3":\n'
        '  terminal:\n    port: 30002\n'
    ))
    loader, _ = make_loader(tmp_path)
    loader.load()

    assert loader.get_all_prefix() == ["!!mirror", "!!mirror2", "!!mirror3"]
    second = loader.get_mirror_config("!!mirror2")
    assert (second.root_path, second.display.server_name, second.mcsm.uuid) == ("./B", "Second", "first-uuid")
    third = loader.get_mirror_config("!!mirror3")
    assert (third.root_path, third.terminal.port, third.terminal.terminal_name) == ("./A", 30002, "Main")
    assert loader.get_mirror_config("!!mirror").display.server_name == "Mirror"
    with pytest.raises(KeyError):
        loader.get_mirror_config("!!missing")
    # The file keeps later entries as written; defaults there would override the first entry.
    saved = read_yaml(tmp_path / "config.yml")
    assert saved["!!mirror2"] == {"root_path": "./B", "display.server_name": "Second"}
    assert saved["!!mirror3"] == {"terminal": {"port": 30002}}


@pytest.mark.parametrize(("content", "position"), [
    (b"- a\n- b\n", ""),
    (b'"!!mirror":\n  terminal: {enable: true\n  sync: [\n', "line 3"),
    (b'"!!mirror":\n\troot_path: ./A\n', "line 2"),
    (b'"!!mirror":\n  is_mcdr: true\n  is_mcdr: false\n', "line 3"),
    ('"!!mirror":\n  display:\n    server_name: 镜像服\n'.encode("gbk"), ""),
], ids=["not_a_mapping", "unclosed_bracket", "tab", "duplicate_key", "not_utf8"])
def test_malformed_config_is_reported_and_left_alone(tmp_path: Path, content: bytes, position: str) -> None:
    write_config(tmp_path, '"!!mirror":\n  root_path: ./Previous\n')
    loader, _ = make_loader(tmp_path)
    loader.load()
    path = tmp_path / "config.yml"
    path.write_bytes(content)

    with pytest.raises(ConfigFileError) as caught:
        loader.load()

    assert caught.value.path == path
    assert position in caught.value.detail
    # The console gets one line, without the path the message already names.
    assert "\n" not in caught.value.detail and "config.yml" not in caught.value.detail
    assert path.read_bytes() == content
    assert backups(tmp_path) == []
    # A failed reload keeps the config in use.
    assert loader.get_mirror_config("!!mirror").root_path == "./Previous"
