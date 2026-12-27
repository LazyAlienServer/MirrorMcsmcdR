import platform
import re
import sys
from typing import Callable, Optional, Sequence

from mcdreforged.api.all import Serializable

from mirror_mcsmcdr.config import MirrorConfig
from mirror_mcsmcdr.server.backend.base import ServerBackend, TerminalProxy
from mirror_mcsmcdr.server.backend.child_process import SubprocessProxy
from mirror_mcsmcdr.server.backend.linux import LinuxProxy
from mirror_mcsmcdr.server.backend.mcsm import MCSManagerProxy
from mirror_mcsmcdr.server.backend.windows import WindowsProxy
from mirror_mcsmcdr.server.system_utils.screen_utils import ScreenError, ScreenMissing
from mirror_mcsmcdr.server.tracker import ProcessTracker


class ProxySettingException(Exception):
    """A proxy has missing or wrong config keys, or cannot be used for another reason."""

    def __init__(self, proxy: str, missing_keys: list[str], reason: Optional[str] = None) -> None:
        """
        :param proxy: The proxy name, such as ``terminal``.
        :param missing_keys: The config keys that are missing or wrong.
        :param reason: Why the proxy cannot be used although its keys are right, as a translation key suffix;
            None if the keys are the problem.
        """
        super().__init__("Proxy '{}' {}".format(proxy, reason or "has the incorrect key(s) '{}'".format("', '".join(missing_keys))))
        self.proxy = proxy
        self.missing_keys = missing_keys
        self.reason = reason


def _require(proxy: str, config: Serializable, keys: Sequence[str]) -> None:
    """Raise ProxySettingException if any of ``keys`` is empty in ``config``."""
    missing_keys = [key for key in keys if not getattr(config, key)]
    if missing_keys:
        raise ProxySettingException(proxy, missing_keys)


def _build_terminal(config: MirrorConfig, tracker: ProcessTracker) -> TerminalProxy:
    terminal_types: dict[str, Callable[[MirrorConfig, ProcessTracker], TerminalProxy]] = {"linux": LinuxProxy, "windows": WindowsProxy, "subprocess": SubprocessProxy}
    # The windows proxy needs a Windows build of Python, whatever name the system reports.
    system = "windows" if sys.platform == "win32" else platform.system().lower()
    proxy_type = config.terminal.proxy_type or system
    terminal_type = terminal_types.get(proxy_type)
    if terminal_type is None:
        raise ProxySettingException("terminal", ["proxy_type"])
    if proxy_type == "windows" and system != "windows":
        raise ProxySettingException("terminal", [], reason="windows_only")
    _require("terminal", config.terminal, ["launch_command", "port"])
    try:
        return terminal_type(config, tracker)
    except ScreenMissing as e:
        raise ProxySettingException("terminal", [], reason="screen_missing") from e
    except ScreenError as e:
        # Besides ScreenMissing, Screen only rejects the session name up front.
        raise ProxySettingException("terminal", ["terminal_name"]) from e
    except re.error as e:
        raise ProxySettingException("terminal", ["java_name"]) from e


def build_backends(config: MirrorConfig, tracker: ProcessTracker) -> tuple[list[ServerBackend], list[ProxySettingException]]:
    """
    Build the backends the config enables, in the order they are preferred for an action.

    :param tracker: Where the terminal records its launches; it outlives the backends.
    :return: The backends, and an error for each enabled one that could not be set up.
    """
    def build_mcsm() -> ServerBackend:
        _require("mcsm", config.mcsm, ["url", "uuid", "remote_uuid", "apikey"])
        return MCSManagerProxy(config.mcsm)

    # The panel may run the mirror on another host; a local terminal could force-kill or adopt unrelated local processes.
    builders: tuple[tuple[bool, Callable[[], ServerBackend]], ...] = (
        (config.mcsm.enable, build_mcsm),
        (config.terminal.enable and not config.mcsm.enable, lambda: _build_terminal(config, tracker)),
    )
    backends: list[ServerBackend] = []
    errors: list[ProxySettingException] = []
    for enabled, build in builders:
        if not enabled:
            continue
        try:
            backends.append(build())
        except ProxySettingException as e:
            errors.append(e)
    return backends, errors
