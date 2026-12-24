from dataclasses import dataclass, replace
from enum import Enum
from typing import ClassVar

from mirror_mcsmcdr.server.status import Anomaly, ServerState, StatusSnapshot


class Action(Enum):
    START = "start"
    STOP = "stop"
    KILL = "kill"
    FORCEKILL = "forcekill"


TERMINATIONS = frozenset({Action.KILL, Action.FORCEKILL})


@dataclass(frozen=True)
class Intent:
    """A start or stop the plugin has issued and that has not settled yet."""

    action: Action
    expires_at: float


@dataclass(frozen=True)
class ActionResult:
    """
    Whether an action goes ahead, first as the verdict of :meth:`check` and then as what the backend made of it.

    The snapshot is the one the verdict was based on, so a rejection can be explained without observing again.
    """

    class Outcome(Enum):
        ACCEPTED = "accepted"
        WRONG_STATE = "wrong_state"
        ANOMALY = "anomaly"
        UNSUPPORTED = "unsupported"
        PATH_NOT_FOUND = "path_not_found"
        FORCE_REQUIRED = "force_required"
        NO_TARGET = "no_target"
        UNREADABLE_LISTENER = "unreadable_listener"
        TARGETS_CHANGED = "targets_changed"
        FOREIGN_LISTENER = "foreign_listener"
        CONSOLE_INPUT_FAILED = "console_input_failed"
        ALREADY_STOPPING = "already_stopping"

    action: Action
    snapshot: StatusSnapshot
    outcome: Outcome = Outcome.ACCEPTED

    ALLOWED_STATES: ClassVar[dict[Action, frozenset[ServerState]]] = {
        # In MCDR_ONLY, the start goes through the console of the MCDR that is still running.
        Action.START: frozenset({ServerState.STOPPED, ServerState.MCDR_ONLY}),
        Action.STOP: frozenset({ServerState.RUNNING, ServerState.MCDR_ONLY}),
        Action.KILL: frozenset({ServerState.STARTING, ServerState.RUNNING, ServerState.STOPPING, ServerState.MCDR_ONLY}),
        # The way out of a status that cannot be determined.
        Action.FORCEKILL: frozenset({
            ServerState.STARTING, ServerState.RUNNING, ServerState.STOPPING, ServerState.MCDR_ONLY, ServerState.UNKNOWN,
        }),
    }

    @classmethod
    def check(cls, action: Action, snapshot: StatusSnapshot) -> "ActionResult":
        """Decide whether ``action`` may go ahead in the status ``snapshot``."""
        result = cls(action, snapshot)
        if snapshot.anomalies:
            # An anomaly can only be cleaned up, whatever the state is. Without a console, only a forced kill can do it.
            allowed = {Action.FORCEKILL} if Anomaly.ORPHAN_PROCESS in snapshot.anomalies else TERMINATIONS
            return result if action in allowed else result.reject(cls.Outcome.ANOMALY)
        if snapshot.state in cls.ALLOWED_STATES[action]:
            return result
        return result.reject(cls.Outcome.WRONG_STATE)

    def reject(self, outcome: Outcome) -> "ActionResult":
        """Return a copy of this result with ``outcome`` instead."""
        return replace(self, outcome=outcome)

    @property
    def accepted(self) -> bool:
        return self.outcome is self.Outcome.ACCEPTED
