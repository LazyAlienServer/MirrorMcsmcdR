from dataclasses import dataclass, fields
from enum import Enum
from typing import Optional


class ServerState(Enum):
    """Where the server is in its lifecycle; anything odd about it is reported as an :class:`Anomaly` instead."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    MCDR_ONLY = "mcdr_only"
    UNKNOWN = "unknown"


class Anomaly(Enum):
    # The terminal or shell the mirror was launched from is still there, but nothing it launched is.
    ORPHAN_SCREEN = "orphan_screen"
    ORPHAN_PROCESS = "orphan_process"
    MCDR_MISSING = "mcdr_missing"


class Capability(Enum):
    TERMINAL_LAUNCH = "terminal_launch"
    CONSOLE_INPUT = "console_input"
    TREE_KILL = "tree_kill"


class Detail(Enum):
    """Why the status is what it is; every status except a plain running or stopped one has a detail."""

    PANEL = "panel"
    FOREIGN_LISTENER = "foreign_listener"
    UNTRACKED = "untracked"
    START_PENDING = "start_pending"
    PORT_CLOSED = "port_closed"
    PORT_RELEASED = "port_released"
    STOP_PENDING = "stop_pending"
    CONSOLE_CLOSING = "console_closing"
    MCDR_ONLY = "mcdr_only"
    ORPHAN_SCREEN = "orphan_screen"
    ORPHAN_PROCESS = "orphan_process"
    MCDR_MISSING = "mcdr_missing"


class Origin(Enum):
    """How a process relates to the record."""

    LAUNCHED = "launched"
    ADOPTED = "adopted"
    PICKED = "picked"
    UNTRACKED = "untracked"


@dataclass(frozen=True)
class ProcessInfo:
    """A process as it is reported; the command line is only shown on the console."""

    # None if the pid cannot be read, as for a listener owned by another user.
    pid: Optional[int]
    name: str
    cmdline: str
    origin: Origin


@dataclass(frozen=True)
class Evidence:
    """What the backends observed; a field is None when no backend can observe it."""

    port_listening: Optional[bool] = None
    foreign_listeners: Optional[tuple[ProcessInfo, ...]] = None
    # mcdr_alive is None when the mirror is not run by MCDR.
    mcdr_alive: Optional[bool] = None
    server_alive: Optional[bool] = None
    server_listened: Optional[bool] = None
    others_alive: Optional[bool] = None
    wrapper_alive: Optional[bool] = None
    # Whether the console controlling the tracked processes still exists.
    endpoint_alive: Optional[bool] = None
    # Whether that console is a terminal adopted whole, which the plugin closes once the mirror has ended.
    terminal_adopted: Optional[bool] = None
    panel_state: Optional[ServerState] = None
    port: Optional[int] = None
    mcdr_process: Optional[ProcessInfo] = None
    server_process: Optional[ProcessInfo] = None
    child_processes: Optional[tuple[ProcessInfo, ...]] = None
    others_count: Optional[int] = None
    untracked: Optional[tuple[ProcessInfo, ...]] = None

    def merge(self, other: "Evidence") -> "Evidence":
        """Fill the fields this evidence lacks with those of ``other``."""
        return Evidence(**{
            field.name: mine if (mine := getattr(self, field.name)) is not None else getattr(other, field.name)
            for field in fields(self)
        })

    @property
    def empty(self) -> bool:
        return self == Evidence()

    @property
    def members_alive(self) -> bool:
        return self.mirror_alive or bool(self.wrapper_alive)

    @property
    def mirror_alive(self) -> bool:
        """Whether a recorded process other than a wrapper, such as the shell around the launch command, is alive."""
        return any((self.mcdr_alive, self.server_alive, self.others_alive))


@dataclass(frozen=True)
class StatusSnapshot:
    state: ServerState
    anomalies: frozenset[Anomaly]
    evidence: Evidence
    detail: Optional[Detail] = None

    def is_exactly(self, state: ServerState) -> bool:
        """Whether the server is in ``state`` with no anomaly."""
        return self.state is state and not self.anomalies

    def safe_to_modify(self) -> bool:
        """Whether the files of the mirror may be changed, because nothing of it is running."""
        return self.is_exactly(ServerState.STOPPED)

    def capabilities(self) -> frozenset[Capability]:
        """What the plugin can do with the processes it launched, as far as the terminal backend observed them."""
        evidence = self.evidence
        if evidence.port_listening is None:
            # No backend looked at the processes the plugin launched.
            return frozenset()
        capabilities = set()
        if self.is_exactly(ServerState.STOPPED):
            capabilities.add(Capability.TERMINAL_LAUNCH)
        console_reader = evidence.mcdr_alive if evidence.mcdr_alive is not None else evidence.server_alive
        if evidence.endpoint_alive and console_reader:
            capabilities.add(Capability.CONSOLE_INPUT)
        if evidence.members_alive:
            capabilities.add(Capability.TREE_KILL)
        return frozenset(capabilities)

    @property
    def label(self) -> str:
        """The name of what matters most about this status: the first anomaly if there is one, otherwise the state."""
        for anomaly in Anomaly:
            if anomaly in self.anomalies:
                return anomaly.value
        return self.state.value
