import os
import time
from dataclasses import dataclass, replace
from enum import Enum
from threading import Lock
from typing import Callable, Optional, Sequence

import psutil

from mirror_mcsmcdr.server.action import TERMINATIONS, Action, ActionResult, Intent
from mirror_mcsmcdr.server.backend.base import KillTargets, ProcessIdentity, ServerBackend, TerminalProxy
from mirror_mcsmcdr.server.resolver import StatusResolver
from mirror_mcsmcdr.server.status import Evidence, Origin, ProcessInfo, ServerState, StatusSnapshot
from mirror_mcsmcdr.server.system_utils import process_utils


class WaitEnd(Enum):
    REACHED = "reached"
    GAVE_UP = "gave_up"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class WaitResult:
    end: WaitEnd
    snapshot: StatusSnapshot
    error: Optional[Exception] = None


class RecoverOutcome(Enum):
    ADOPTED = "adopted"
    UNSUPPORTED = "unsupported"
    TRACKED = "tracked"
    NONE_FOUND = "none_found"
    AMBIGUOUS = "ambiguous"
    NOT_FOUND = "not_found"
    FOREIGN_LISTENER = "foreign_listener"
    GONE = "gone"
    NO_TERMINAL = "no_terminal"
    CHANGED = "changed"
    HOST_INSIDE = "host_inside"


@dataclass(frozen=True)
class Reviewed:
    """What the operator was shown before confirming an adoption."""

    identity: ProcessIdentity
    # For a whole terminal, every process in it, and its outermost process; empty and None otherwise.
    tree: frozenset[ProcessIdentity] = frozenset()
    root: Optional[ProcessIdentity] = None


@dataclass(frozen=True)
class RecoverResult:
    outcome: RecoverOutcome
    found: tuple[ProcessInfo, ...] = ()
    picked: Optional[ProcessInfo] = None
    console: bool = False
    reviewed: Optional[Reviewed] = None
    # For a whole terminal, every process in it, the root first.
    terminal: tuple[ProcessInfo, ...] = ()
    # Raised while taking in the descendants of an adopted mirror; the adoption itself stands.
    observe_error: Optional[Exception] = None

    @property
    def ok(self) -> bool:
        return self.outcome is RecoverOutcome.ADOPTED


class ServerController:
    """Observes and controls one server through its backends."""

    _PENDING_STATES = {Action.START: ServerState.STARTING, Action.STOP: ServerState.STOPPING}

    def __init__(self, backends: Sequence[ServerBackend], start_timeout: float, stop_timeout: float) -> None:
        """
        :param backends: In order of preference; an action goes to the first backend that supports it.
        :param start_timeout: Seconds a start may take before the status is decided by evidence alone again.
        :param stop_timeout: The same for a stop.
        """
        self.backends = tuple(backends)
        self._timeouts = {Action.START: start_timeout, Action.STOP: stop_timeout}
        self._intent: Optional[Intent] = None
        self._lock = Lock()
        # Serializes actions, so an older one cannot overwrite the intent of a newer one.
        self._action_lock = Lock()

    def _set_intent(self, intent: Optional[Intent]) -> None:
        with self._lock:
            self._intent = intent

    def _settle(self, intent: Intent) -> None:
        with self._lock:
            # A newer intent may have been set since this one was read.
            if self._intent is intent:
                self._intent = None

    def status(self, scan: bool = False, ignore_stop: bool = False) -> StatusSnapshot:
        """
        Observe the server and decide its status.

        :param scan: While nothing tracked is alive, also look among all processes for a mirror running outside the record.
            This reads every process on the machine, so use it for decisions only, never while waiting.
        :param ignore_stop: Leave out a pending stop issued through this controller, so the status shows what the
            processes are doing. The pending stop itself is kept.
        """
        # Read before observing, so that evidence is never combined with an intent issued after it.
        intent = self._intent
        if ignore_stop and intent is not None and intent.action is Action.STOP:
            intent = None
        if intent is not None and time.monotonic() >= intent.expires_at:
            self._settle(intent)
            intent = None

        evidence = self._observe()
        if scan and evidence.panel_state is None and evidence.port_listening is not None and not evidence.mirror_alive:
            terminal = self._terminal()
            if terminal is not None:
                untracked, launched = terminal.find_untracked()
                if launched:
                    # A recorded shell started the mirror again after the observation above.
                    evidence = self._observe()
                    tracked = {process.pid for process in terminal.tracker.live_processes()[0]}
                    # One that left the shell before the observation could take it in runs outside the record.
                    untracked += [process for process in launched if process.pid not in tracked and process_utils.is_alive(process)]
                evidence = replace(evidence, untracked=tuple(process_utils.describe(process, Origin.UNTRACKED) for process in untracked))
        snapshot = StatusResolver.resolve(evidence, intent.action if intent is not None else None)
        if intent is not None and snapshot.state is not self._PENDING_STATES[intent.action]:
            self._settle(intent)
        return snapshot

    def _observe(self) -> Evidence:
        evidence = Evidence()
        for backend in self.backends:
            evidence = evidence.merge(backend.observe())
            # The panel decides alone; later backends need not be reachable.
            if evidence.panel_state is not None:
                break
        return evidence

    def check(self, action: Action, retry: bool = False) -> ActionResult:
        """Return what :meth:`execute` would decide now, without carrying the action out; the status may change before it runs."""
        result, _ = self._judge(action, retry)
        return result

    def _judge(self, action: Action, retry: bool) -> tuple[ActionResult, Optional[ServerBackend]]:
        """Return the verdict on ``action`` for the current status, and the backend that would carry it out."""
        # A start scans for an untracked mirror, since a launch would run beside it.
        result = ActionResult.check(action, self.status(scan=action is Action.START, ignore_stop=retry))
        if retry and result.outcome is ActionResult.Outcome.WRONG_STATE and result.snapshot.state is ServerState.STOPPING:
            # Without the pending stop the processes are still exiting by themselves, so another stop has nothing to do.
            result = result.reject(ActionResult.Outcome.ALREADY_STOPPING)
        backend = next((backend for backend in self.backends if action in backend.supports), None)
        if backend is None:
            return result.reject(ActionResult.Outcome.UNSUPPORTED), None
        return result, backend

    def execute(self, action: Action, listed: Optional[frozenset[ProcessIdentity]] = None, retry: bool = False) -> ActionResult:
        """
        Carry out ``action`` if the current status allows it.

        :param listed: For a forced kill, the processes shown to the operator beforehand; only these are ended.
            None places no such limit.
        :param retry: For a stop, send it again although an earlier stop is still pending; the status is then judged
            on the evidence alone. If accepted, the stop is pending again for the whole stop timeout.
        """
        with self._action_lock:
            result, backend = self._judge(action, retry)
            if backend is None or not result.accepted:
                return result
            result = backend.perform(result, listed)
            if result.outcome is ActionResult.Outcome.CONSOLE_INPUT_FAILED:
                again = ActionResult.check(action, self.status(ignore_stop=retry))
                if (again.snapshot.state, again.snapshot.anomalies) == (result.snapshot.state, result.snapshot.anomalies):
                    # Nothing changed since the check, so the input itself failed.
                    result = again.reject(ActionResult.Outcome.CONSOLE_INPUT_FAILED)
                else:
                    # The new status explains the failure; an action it allows would be carried out differently.
                    result = again if not again.accepted else again.reject(ActionResult.Outcome.WRONG_STATE)
            if result.accepted:
                if action in TERMINATIONS:
                    # A kill ends whatever start or stop was pending.
                    self._set_intent(None)
                else:
                    self._set_intent(Intent(action, time.monotonic() + self._timeouts[action]))
            return result

    def forcekill_targets(self) -> Optional[KillTargets]:
        """Return what a forced kill would end; None if no backend can tell."""
        terminal = self._terminal()
        return terminal.forcekill_targets() if terminal is not None else None

    def close_terminal(self) -> list[Exception]:
        """
        Close a terminal adopted whole if nothing but the terminal is left of the mirror.

        :return: The errors; nothing to close is no error.
        """
        with self._action_lock:
            terminal = self._terminal()
            return terminal.close_terminal() if terminal is not None else []

    def recover(self, pid: Optional[int], dry_run: bool = False, shown: Optional[Reviewed] = None, full: bool = False) -> RecoverResult:
        """
        Adopt the mirror's MCDR (a plain server's Java process) that runs outside the record, such as one started by hand.

        From then on it is tracked as if the plugin had launched it.

        :param pid: Which of the found processes to adopt; None requires exactly one to be found.
        :param dry_run: Only tell whether it would be adopted, reported as ADOPTED if so.
        :param shown: What a dry run returned and the operator confirmed. Only that process is adopted; the outcome is
            GONE if it is no longer found as it was, and CHANGED if a process not shown has joined the terminal.
            Overrides ``pid``; None for no confirmation.
        :param full: Adopt the terminal the MCDR runs in as well, with everything in it, so that the plugin closes it
            as it closes a terminal it launched. A mirror adopted without its terminal can be adopted again this way.
        """
        with self._action_lock:
            terminal = self._terminal()
            if terminal is None:
                return RecoverResult(RecoverOutcome.UNSUPPORTED)
            tracked: Optional[psutil.Process] = None
            if self.status().evidence.members_alive:
                tracked = terminal.adopted_root() if full else None
                if tracked is None:
                    # A confirmed upgrade whose adopted MCDR has exited since, while its children still run.
                    return RecoverResult(RecoverOutcome.GONE if shown is not None and not _alive(shown.identity) else RecoverOutcome.TRACKED)
            processes = [tracked] if tracked is not None else terminal.find_untracked()[0]
            found = tuple(process_utils.describe(process, Origin.UNTRACKED if tracked is None else Origin.ADOPTED) for process in processes)
            if shown is not None:
                # A confirmed process no longer found has exited or been adopted meanwhile.
                process = next((process for process in processes if process.pid == shown.identity[0]), None)
                try:
                    if process is None or process_utils.start_token(process) != shown.identity[1]:
                        return RecoverResult(RecoverOutcome.GONE, found)
                except psutil.Error:
                    return RecoverResult(RecoverOutcome.GONE, found)
            else:
                if not processes:
                    return RecoverResult(RecoverOutcome.NONE_FOUND)
                if pid is None and len(processes) > 1:
                    return RecoverResult(RecoverOutcome.AMBIGUOUS, found)
                process = next((process for process in processes if pid is None or process.pid == pid), None)
                if process is None:
                    return RecoverResult(RecoverOutcome.NOT_FOUND, found)
            picked = process_utils.describe(process, Origin.PICKED)
            try:
                root, adoption = process, None
                if full:
                    located = terminal.terminal_of(process)
                    if shown is not None and (located is None or _identity(located[0]) != shown.root):
                        # The terminal shown has closed, and the MCDR now runs in another one or in none.
                        return RecoverResult(RecoverOutcome.GONE, found, picked)
                    if located is None:
                        return RecoverResult(RecoverOutcome.NO_TERMINAL, found, picked)
                    root, adoption = located
                tree = [root, *root.children(recursive=True)]
                # Closing that terminal would end this MCDR too.
                if full and any(member.pid == os.getpid() for member in tree):
                    return RecoverResult(RecoverOutcome.HOST_INSIDE, found, picked)
                if not terminal.holds_port(tree):
                    return RecoverResult(RecoverOutcome.FOREIGN_LISTENER, found, picked)
                identities = _identities(tree) if full else frozenset()
                # Processes shown that have exited since are no reason to refuse, as for a forced kill.
                if shown is not None and not identities <= shown.tree:
                    return RecoverResult(RecoverOutcome.CHANGED, found, picked)
                if dry_run:
                    reviewed = Reviewed(_identity(process), identities, _identity(root) if full else None)
                    listed: tuple[ProcessInfo, ...] = ()
                    if full:
                        known = {member.pid for member in terminal.tracker.live_processes()[0]} if tracked is not None else set()
                        listed = tuple(process_utils.describe(
                            member, Origin.PICKED if member.pid == process.pid else Origin.ADOPTED if member.pid in known else Origin.UNTRACKED,
                        ) for member in tree)
                    return RecoverResult(RecoverOutcome.ADOPTED, found, picked, reviewed=reviewed, terminal=listed)
                adoption = terminal.adopt(root, adoption)
            except psutil.Error:
                return RecoverResult(RecoverOutcome.GONE, found, picked)
            # A start or stop issued before does not describe the adopted mirror.
            self._set_intent(None)
            observe_error: Optional[Exception] = None
            try:
                # Take in the descendants now; one that a parent leaves before the next status would be lost to the record.
                terminal.observe()
            except Exception as error:
                observe_error = error
            # The descendants may not be in the record; list only what is sure to be.
            recorded = tree if observe_error is None else [root]
            adopted = tuple(process_utils.describe(member, Origin.ADOPTED) for member in recorded) if full else ()
            return RecoverResult(
                RecoverOutcome.ADOPTED, found, replace(picked, origin=Origin.ADOPTED), adoption.console is not None, terminal=adopted,
                observe_error=observe_error,
            )

    def _terminal(self) -> Optional[TerminalProxy]:
        """Return the backend that runs the forced kill, which is the one that tracks the processes."""
        backend = next((backend for backend in self.backends if Action.FORCEKILL in backend.supports), None)
        return backend if isinstance(backend, TerminalProxy) else None

    def wait_until(
        self,
        until: Callable[[StatusSnapshot], bool],
        timeout: float,
        interval: float,
        give_up: Callable[[StatusSnapshot], bool] = lambda _: False,
        cancelled: Callable[[], bool] = lambda: False,
        tolerate: Callable[[Exception], bool] = lambda _: False,
    ) -> WaitResult:
        """
        Wait until the status satisfies ``until``.

        Every decision is made on a full status. Between two statuses, a backend watches for a change that is cheap
        to see, for ``interval`` seconds at most, so that the next status is taken as soon as something happens.

        :param timeout: Seconds to wait in total.
        :param give_up: Tells whether waiting longer would not change a status.
        :param cancelled: Asked before each status after the first; True means nobody waits for the result any more.
        :param tolerate: Tells whether a failed check may succeed next time. If so, the wait goes on with the status
            unknown; otherwise the error is raised.
        """
        # Only the terminal backend can watch processes exit; a panel's watch just sleeps.
        watcher = next((backend for backend in self.backends if isinstance(backend, TerminalProxy)), self.backends[0])
        deadline = time.monotonic() + timeout
        while True:
            error: Optional[Exception] = None
            try:
                snapshot = self.status()
            except Exception as e:
                if not tolerate(e):
                    raise
                snapshot, error = StatusSnapshot(ServerState.UNKNOWN, frozenset(), Evidence()), e
            if error is None and until(snapshot):
                return WaitResult(WaitEnd.REACHED, snapshot)
            if error is None and give_up(snapshot):
                return WaitResult(WaitEnd.GAVE_UP, snapshot)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return WaitResult(WaitEnd.TIMEOUT, snapshot, error)
            watcher.watch(min(interval, remaining))
            if cancelled():
                return WaitResult(WaitEnd.CANCELLED, snapshot, error)

    def settling(self) -> Optional[ServerState]:
        """
        Return STARTING or STOPPING while a start or stop is still settling; None if none is.

        That is a start or stop issued through this controller, or one the panel reports carrying out, whoever asked for it.
        """
        intent = self._intent
        try:
            snapshot = self.status()
        except Exception:
            # An unreachable backend must not block reloading the config that would fix it.
            return None
        if snapshot.evidence.panel_state is not None:
            # A panel may still report the mirror running right after a stop, which settles the intent before the panel catches up.
            return snapshot.state if snapshot.state in self._PENDING_STATES.values() else None
        if intent is None:
            return None
        pending = self._PENDING_STATES[intent.action]
        return pending if snapshot.state is pending else None


def _identity(process: psutil.Process) -> ProcessIdentity:
    """:raises psutil.Error: The process is gone or cannot be read."""
    return process.pid, process_utils.start_token(process)


def _alive(identity: ProcessIdentity) -> bool:
    """Whether the process is still there and has not exited, as the tracker judges its members."""
    try:
        process = psutil.Process(identity[0])
        return _identity(process) == identity and process_utils.is_alive(process)
    except psutil.Error:
        return False


def _identities(processes: list[psutil.Process]) -> frozenset[ProcessIdentity]:
    """Return the identities of ``processes``, leaving out those that have exited or cannot be read."""
    found = set()
    for process in processes:
        try:
            found.add(_identity(process))
        except psutil.Error:
            pass
    return frozenset(found)
