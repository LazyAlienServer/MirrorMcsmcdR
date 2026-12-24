from mcdreforged.api.all import Serializable
from typing import Literal, Union

class BackupConfig(Serializable):
    enable: bool = False
    timeout: int = 600
    confirm_on_warning: bool = True

class MissingConfig(Serializable):
    """What a sync does when something the config names does not exist; all of it is checked before the mirror is stopped."""
    source_world: Literal["refuse", "skip"] = "refuse"
    target: Literal["refuse", "skip", "create"] = "refuse"
    target_world: Literal["create", "refuse"] = "create"
    extra_pattern: Literal["skip", "refuse"] = "skip"

class SynchronizationConfig(Serializable):
    world: list[str] = ["world"]
    extra_patterns: list[str] = []
    source: str = ""
    target: Union[list[str], str] = []
    missing: MissingConfig = MissingConfig()
    concurrency: int = 4
    ignore_patterns: list[str] = ["session.lock"]
    retain_patterns: list[str] = []
    backup: BackupConfig = BackupConfig()