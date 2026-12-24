import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Pattern

from mirror_mcsmcdr.config import MirrorConfig
from mirror_mcsmcdr.mcdr_config import CONFIG_FILE, MCDRConfigError, read_mcdr_config
from mirror_mcsmcdr.sync.history import SyncHistory
from mirror_mcsmcdr.server import ProcessTracker, ProxySettingException, ServerController, SubprocessProxy, build_backends
from mirror_mcsmcdr.sync.synchronizer import ClassicWorldSynchronizer
from mirror_mcsmcdr.sync.backup import MirrorBackup


def sync_targets(config: MirrorConfig) -> list[str]:
    """
    The directories a sync copies into.

    These are the configured targets, or else the server directory under ``root_path``.
    For an MCDR that is its ``working_directory``, read on every call because the mirror's MCDR config may change.

    :raises MCDRConfigError: The mirror's MCDR config has to be read and cannot be.
    """
    target = config.sync.target
    targets = [path for path in ([target] if isinstance(target, str) else target) if path]
    if targets:
        return targets
    if not config.is_mcdr:
        return [config.root_path]
    config_path = Path(config.root_path) / CONFIG_FILE
    working_directory = read_mcdr_config(config_path).get("working_directory", "server")
    if not isinstance(working_directory, str):
        raise MCDRConfigError(config_path, None, option="working_directory")
    return [os.path.join(config.root_path, working_directory)]


def sync_source(config: MirrorConfig, working_directory: str) -> str:
    """
    The directory a sync copies from: the configured source, or else ``working_directory``.

    :param working_directory: The working directory of the MCDR running this plugin. Pass it anew for every sync,
        because that MCDR may reload its config and start its server elsewhere.
    """
    return config.sync.source or working_directory


def advanced_console_config(config: MirrorConfig) -> Optional[Path]:
    """
    The path of the mirror's MCDR config if it enables the advanced console, which MCDR does by default.

    Over a pipe, that console writes its prompt and blank lines after every line on Linux,
    and fails with an error in the mirror's log on Windows.

    :return: None if the advanced console is off, the mirror is no MCDR, or the config cannot be read.
    """
    if not config.is_mcdr:
        return None
    config_path = Path(config.root_path) / CONFIG_FILE
    try:
        enabled = read_mcdr_config(config_path).get("advanced_console", True)
    except MCDRConfigError:
        return None
    return config_path if enabled is True else None


@dataclass(frozen=True)
class MirrorRuntime:
    """
    Everything a mirror manager derives from one config.

    Built in one step and swapped as a whole on reload,
    so a config that fails to build never leaves the manager with a mix of old and new objects.
    """

    config: MirrorConfig
    controller: ServerController
    world_sync: ClassicWorldSynchronizer
    history: SyncHistory
    save_world_regex: Pattern[str]
    proxy_errors: tuple[ProxySettingException, ...]
    backup: Optional[MirrorBackup]

    @classmethod
    def build(cls, config: MirrorConfig, data_path: Path, tracker: ProcessTracker) -> "MirrorRuntime":
        """
        Build everything derived from ``config``.

        :param data_path: The directory for this manager's data, such as the sync history.
        :raises ValueError: A required path, sync setting, polling interval or history limit is invalid.
        """
        if not config.root_path:
            raise ValueError("root_path must not be empty")
        sync = config.sync
        action = config.command.action
        if action.check_status_interval <= 0:
            raise ValueError("command.action.check_status_interval must be positive")
        world_sync = ClassicWorldSynchronizer(
            sync.world,
            sync.extra_patterns,
            sync.missing,
            sync.concurrency,
            sync.ignore_patterns,
            sync.retain_patterns,
        )
        save_world_regex = re.compile(action.sync.save_world.saved_world_regex)
        history = SyncHistory(data_path / "history.json", action.history.max_history_count)

        backends, proxy_errors = build_backends(config, tracker)
        controller = ServerController(backends, action.start.timeout, action.stop.timeout)
        return cls(config, controller, world_sync, history, save_world_regex, tuple(proxy_errors), cls._build_backup(config))

    @staticmethod
    def _build_backup(config: MirrorConfig) -> Optional[MirrorBackup]:
        backup = config.sync.backup
        if not backup.enable:
            return None
        # A plain server has no MCDR, hence no PrimeBackup.
        mcdr_path = config.root_path if config.is_mcdr else None
        return MirrorBackup(mcdr_path, config.sync.ignore_patterns, config.sync.retain_patterns, backup.timeout)

    @property
    def subprocess_terminal(self) -> Optional[SubprocessProxy]:
        """The proxy that runs the mirror as a subprocess of this MCDR; None if there is none."""
        return next((backend for backend in self.controller.backends if isinstance(backend, SubprocessProxy)), None)
