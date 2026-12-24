import os
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar, Collection, Iterable, Optional

import psutil

from mirror_mcsmcdr.config.mirror_config import MirrorConfig
from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.status import Evidence, Origin, ProcessInfo, ServerState
from mirror_mcsmcdr.server.system_utils import process_utils
from mirror_mcsmcdr.server.system_utils.port_utils import PortListener
from mirror_mcsmcdr.server.system_utils.process_utils import ProcessIdentity
from mirror_mcsmcdr.server.tracker import Adoption, ProcessRecord, ProcessTracker, Role, TreeView


class ServerBackend(ABC):
    """One way to control the server: it reports what it observes and performs the actions it supports."""

    supports: ClassVar[frozenset[Action]]

    @abstractmethod
    def observe(self) -> Evidence:
        """Report what this backend currently sees of the server."""

    def watch(self, timeout: float) -> None:
        """
        Block until the observed state may have changed, or until ``timeout`` seconds have passed.

        An early return is only a hint; the caller observes again either way.
        By default this only sleeps for ``timeout``.
        """
        time.sleep(timeout)

    def perform(self, result: ActionResult, listed: Optional[frozenset[ProcessIdentity]] = None) -> ActionResult:
        """
        Perform ``result.action``.

        The action must be in :attr:`supports` and must have passed :meth:`ActionResult.check`.

        :param result: The pending result of the action.
        :param listed: For a forced kill, the processes shown to the operator beforehand;
            the kill is refused if it would end any other process. None skips this check.
        :return: ``result``, or its rejection if the action could not be performed.
        """
        match result.action:
            case Action.START:
                return self._start(result)
            case Action.STOP:
                return self._stop(result)
            case Action.KILL:
                return self._kill(result)
            case Action.FORCEKILL:
                return self._forcekill(result, listed)

    def _start(self, result: ActionResult) -> ActionResult:
        raise self._unsupported(result)

    def _stop(self, result: ActionResult) -> ActionResult:
        raise self._unsupported(result)

    def _kill(self, result: ActionResult) -> ActionResult:
        raise self._unsupported(result)

    def _forcekill(self, result: ActionResult, listed: Optional[frozenset[ProcessIdentity]] = None) -> ActionResult:
        raise self._unsupported(result)

    def _unsupported(self, result: ActionResult) -> NotImplementedError:
        return NotImplementedError(f"{type(self).__name__} does not support {result.action}")


@dataclass(frozen=True)
class KillTargets:
    """What a forced kill would end."""

    record: Optional[ProcessRecord]
    # Parents before children, then the port listeners the plugin did not launch.
    processes: tuple[tuple[ProcessInfo, psutil.Process], ...]
    # A port holder whose process cannot be read; a forced kill cannot free the port.
    unreadable: bool

    def identities(self) -> frozenset[ProcessIdentity]:
        """Return the identities of the targets; processes that have exited or cannot be read are left out."""
        return process_utils.identities(process for _, process in self.processes)


class TerminalProxy(ServerBackend, ABC):
    """A backend that launches the server on this machine from a command line and tracks the processes it launched."""

    name: ClassVar[str]

    def __init__(self, config: MirrorConfig, tracker: ProcessTracker) -> None:
        """:raises re.error: The ``java_name`` setting is not a valid regular expression."""
        terminal = config.terminal
        self.terminal_name = terminal.terminal_name or "Mirror"
        self.path = config.root_path
        self.command = terminal.launch_command
        self.is_mcdr = config.is_mcdr
        self.java_name = re.compile(terminal.java_name, re.IGNORECASE)
        assert terminal.port is not None
        self.listener = PortListener(terminal.port)
        self.tracker = tracker

    _WATCH_SLICE = 1.0

    @property
    def stop_command(self) -> str:
        return "!!MCDR server stop_exit" if self.is_mcdr else "stop"

    def watch(self, timeout: float) -> None:
        # New processes are not watched: on Windows, children() snapshots every process on the machine.
        # Not psutil.wait_procs: it reaps children of this process, such as the subprocess proxy's shell.
        processes, unchanged = self.tracker.live_processes()
        if not unchanged:
            return
        listening = self.listener.listened_by(processes)
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            time.sleep(min(self._WATCH_SLICE, remaining))
            if not all(process_utils.is_alive(process) for process in processes):
                return
            if self.listener.listened_by(processes) != listening:
                return

    @property
    def _console_readers(self) -> frozenset[Role]:
        """Roles of the processes that read what is typed into the console."""
        return frozenset({Role.MCDR}) if self.is_mcdr else frozenset({Role.MCDR, Role.SERVER, Role.CHILD, Role.OTHER})

    def _start(self, result: ActionResult) -> ActionResult:
        if result.snapshot.state is ServerState.MCDR_ONLY:
            return self._send_console(result, "!!MCDR server start")
        # Left open when the mirror was stopped from its own console, it would stay beside the new launch.
        errors = self.close_terminal()
        if errors:
            raise errors[0]
        if not os.path.isdir(self.path):
            return result.reject(ActionResult.Outcome.PATH_NOT_FOUND)
        return self._launch(result)

    def _stop(self, result: ActionResult) -> ActionResult:
        # stop_exit fails when the server is already stopped.
        command = "!!MCDR server exit" if result.snapshot.state is ServerState.MCDR_ONLY else self.stop_command
        return self._send_console(result, command)

    def _send_console(self, result: ActionResult, command: str) -> ActionResult:
        """
        Type a command built by the plugin into the console of the recorded launch.

        The console and the process that reads it are checked again right before typing.
        Otherwise another process left in the console, such as the shell of a failed launch, would run the command.
        A short race between the check and the input remains.

        :return: ``result``, or its rejection with CONSOLE_INPUT_FAILED.
            The caller tells from a new status whether the state changed or the input itself failed.
        """
        view = self.tracker.observe(self.listener, self._console_exists)
        record = view.record
        if (
            record is None or record.backend != self.name or not self._endpoint_alive(view, record)
            or not view.alive(*self._console_readers) or not self._type(view, command)
        ):
            return result.reject(ActionResult.Outcome.CONSOLE_INPUT_FAILED)
        return result

    def observe(self) -> Evidence:
        view = self.tracker.observe(self.listener, self._console_exists)
        port_owned = any(live.member.pid in view.listeners for live in view.members)
        if self.is_mcdr:
            mcdr_alive: Optional[bool] = view.alive(Role.MCDR)
            server_alive = view.alive(Role.SERVER, Role.CHILD) or port_owned
            others_alive = view.alive(Role.OTHER)
            server_roles = {Role.SERVER}
            # With MCDR gone, a server outside MCDR may still hold the port.
            listener_roles = {Role.SERVER, Role.OTHER}
        else:
            mcdr_alive, others_alive = None, False
            server_alive = view.alive(Role.MCDR, Role.SERVER, Role.CHILD, Role.OTHER)
            server_roles = listener_roles = {Role.MCDR, Role.SERVER, Role.CHILD, Role.OTHER}
        # Without a port listener, take the deepest server process, past any shell that started it.
        server = next((live for live in view.members if live.member.pid in view.listeners and live.member.role in listener_roles), None)
        if server is None:
            server = next((live for live in reversed(view.members) if live.member.role in server_roles), None)
        mcdr = next((live for live in view.members if live.member.role is Role.MCDR), None) if self.is_mcdr else None
        origin = self._member_origin(view)
        return Evidence(
            port_listening=bool(view.listeners),
            foreign_listeners=tuple(self._describe_listener(pid) for pid in view.foreign_listeners()),
            mcdr_alive=mcdr_alive,
            server_alive=server_alive,
            server_listened=any(live.member.listened for live in view.members),
            others_alive=others_alive,
            wrapper_alive=view.alive(Role.WRAPPER),
            endpoint_alive=view.record is not None and view.record.backend == self.name and self._endpoint_alive(view, view.record),
            terminal_adopted=self._terminal_adopted(view.record),
            port=self.listener.port,
            mcdr_process=process_utils.describe(mcdr.process, origin) if mcdr is not None else None,
            server_process=process_utils.describe(server.process, origin) if server is not None else None,
            child_processes=tuple(process_utils.describe(live.process, origin) for live in view.members if live.member.role is Role.CHILD),
            others_count=sum(live.member.role is Role.OTHER and live is not server for live in view.members) if self.is_mcdr else 0,
        )

    def _terminal_adopted(self, record: Optional[ProcessRecord]) -> bool:
        return record is not None and record.backend == self.name and record.adoption is not None and record.adoption.owned

    def close_terminal(self) -> list[Exception]:
        """
        Close a terminal adopted whole once nothing but its shells is left of the mirror; do nothing otherwise.

        :return: The errors; a terminal that is already gone is no error.
        """
        view = self.tracker.observe(self.listener, self._console_exists)
        if not self._terminal_adopted(view.record) or not view.members or view.alive(Role.MCDR, Role.SERVER, Role.CHILD, Role.OTHER):
            return []
        return self._close(view)

    def _close(self, view: TreeView) -> list[Exception]:
        """Close the terminal of ``view.record``, which was adopted whole, and return the errors."""
        return self._kill_all(live.process for live in view.members)

    def _console_exists(self, record: ProcessRecord) -> Optional[bool]:
        """
        Whether the console of an active record still exists, for a backend whose processes do not show it.

        :return: Whether the console exists; None if the processes show it, which is the default.
        """
        return None

    @abstractmethod
    def _endpoint_alive(self, view: TreeView, record: ProcessRecord) -> bool:
        """Whether the console of this backend's recorded launch still exists."""

    @abstractmethod
    def _launch(self, result: ActionResult) -> ActionResult:
        """Launch a new process tree with the launch command."""

    @abstractmethod
    def _type(self, view: TreeView, command: str) -> bool:
        """
        Send one line to the console of the launch in ``view.record``.

        This backend made that launch, and a live process reads its console.

        :return: Whether the console accepted the line.
        """

    def find_untracked(self) -> tuple[list[psutil.Process], list[psutil.Process]]:
        """
        Find mirror processes on this machine that are not in the record, such as one started by hand.

        These are the mirror's MCDR processes, or its Java processes when the mirror does not run MCDR.
        This scans every process on the machine, so use it for a one-off decision, not for polling.

        :return: The processes outside the recorded trees, and those that a recorded process has started but the
            record has not taken in yet; a new observation takes these in.
        """
        tracked, _ = self.tracker.live_processes()
        tracked_pids = {process.pid for process in tracked}
        # Exclude this MCDR and its launcher (e.g. mcdreforged.exe), which a launch path at this MCDR's folder would match.
        exclude = tracked_pids | process_utils.own_lineage()
        if self.is_mcdr:
            found = process_utils.find_mcdr_in(self.path, exclude)
        else:
            found = process_utils.find_java_in(self.path, exclude, self.java_name)
        launched = [process for process in found if self._descends_from(process, tracked_pids)]
        return [process for process in found if process not in launched], launched

    @staticmethod
    def _descends_from(process: psutil.Process, pids: set[int]) -> bool:
        try:
            return any(parent.pid in pids for parent in process.parents())
        except psutil.Error:
            return False

    def holds_port(self, tree: Collection[psutil.Process]) -> bool:
        """
        Whether the port is free or held only by processes in ``tree``.

        If so, adopting the root of ``tree`` with its descendants takes in the whole mirror.
        """
        listeners = self.listener.owners()
        if None in listeners:
            return False
        return listeners <= {process.pid for process in tree}

    def adopted_root(self) -> Optional[psutil.Process]:
        """Return the live root of the tracked mirror if it was adopted without its terminal; None otherwise."""
        view = self.tracker.observe(self.listener)
        record = view.record
        if record is None or record.backend != self.name or record.adoption is None or record.adoption.owned or not view.root_alive:
            return None
        return next(live.process for live in view.members if live.member.pid == record.root.pid)

    def terminal_of(self, process: psutil.Process) -> Optional[tuple[psutil.Process, Adoption]]:
        """
        Find the terminal that ``process``, a mirror MCDR (Java process of a plain server), runs in.

        :return: The outermost process of the terminal, which is an ancestor of ``process``, and the adoption
            that gives the terminal to the plugin; None if there is no such terminal.
        :raises psutil.Error: The processes cannot be read.
        """
        return None

    def adopt(self, process: psutil.Process, adoption: Optional[Adoption] = None) -> Adoption:
        """
        Record ``process`` as the root of the mirror, replacing the record.

        :param adoption: For a whole terminal, what :meth:`terminal_of` returned with ``process``;
            None to adopt a mirror MCDR that runs outside the record, with the console found for it.
        :return: The adoption recorded.
        :raises psutil.Error: The process is gone or cannot be read.
        """
        if adoption is None:
            adoption = self._console_of(process)
        self.tracker.adopt(self.name, self.path, process, adoption)
        return adoption

    def _console_of(self, process: psutil.Process) -> Adoption:
        """The console of a process this backend did not launch; Adoption(None) if the backend cannot type into it."""
        return Adoption(None)

    def forcekill_targets(self) -> KillTargets:
        """List what a forced kill would end now: the recorded processes, then the port listeners outside the record."""
        view = self.tracker.observe(self.listener)
        origin = self._member_origin(view)
        targets = [(process_utils.describe(live.process, origin), live.process) for live in view.members]
        unreadable = False
        for pid in view.foreign_listeners():
            try:
                process = psutil.Process(pid) if pid is not None else None
            except psutil.NoSuchProcess:
                continue
            except psutil.Error:
                process = None
            if process is None:
                unreadable = True
                continue
            targets.append((process_utils.describe(process, Origin.UNTRACKED), process))
        return KillTargets(view.record, tuple(targets), unreadable)

    def _forcekill(self, result: ActionResult, listed: Optional[frozenset[ProcessIdentity]] = None) -> ActionResult:
        return self._end_targets(result, self.forcekill_targets(), listed)

    def _end_targets(self, result: ActionResult, targets: KillTargets, listed: Optional[frozenset[ProcessIdentity]] = None) -> ActionResult:
        if targets.unreadable:
            return result.reject(ActionResult.Outcome.UNREADABLE_LISTENER)
        if not targets.processes:
            return result.reject(ActionResult.Outcome.NO_TARGET)
        # An unlisted target would be killed without the operator seeing it; exited listed ones are fine.
        if listed is not None and not targets.identities() <= listed:
            return result.reject(ActionResult.Outcome.TARGETS_CHANGED)
        errors = self._end(targets)
        if errors:
            raise errors[0] from (errors[1] if len(errors) > 1 else None)
        return result

    def _end(self, targets: KillTargets) -> list[Exception]:
        """Kill the targets of a forced kill and return the errors; a subclass adds the cleanup its console needs."""
        return self._kill_all(process for _, process in targets.processes)

    def _try_kill(self, result: ActionResult) -> Optional[ActionResult]:
        """Return None when the backend must end MCDR without console input."""
        if not self.is_mcdr:
            return self._kill_recorded(result)
        if not result.snapshot.evidence.endpoint_alive:
            return result.reject(ActionResult.Outcome.FORCE_REQUIRED)
        if result.snapshot.evidence.port_listening and result.snapshot.can_send_input():
            return self._send_console(result, "!!MCDR server kill")
        return None

    def _kill_recorded(self, result: ActionResult) -> ActionResult:
        """
        End the recorded processes of a plain server, for an ordinary kill.

        A port held by a process outside the record is left to ``kill -f``, which lists it before ending it.
        """
        targets = self.forcekill_targets()
        # kill -f refuses an unreadable listener too, so suggesting it would not help.
        if not targets.unreadable and any(info.origin is Origin.UNTRACKED for info, _ in targets.processes):
            return result.reject(ActionResult.Outcome.FOREIGN_LISTENER)
        return self._end_targets(result, targets)

    @staticmethod
    def _kill_all(processes: Iterable[psutil.Process]) -> list[Exception]:
        """
        Kill each process in order and return the errors; processes already gone are skipped.

        Pass parents first, so nothing is left to restart a process that was just killed.
        """
        errors: list[Exception] = []
        for process in processes:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as error:
                errors.append(error)
        return errors

    @staticmethod
    def _member_origin(view: TreeView) -> Origin:
        return Origin.ADOPTED if view.record is not None and view.record.adoption is not None else Origin.LAUNCHED

    @staticmethod
    def _describe_listener(pid: Optional[int]) -> ProcessInfo:
        if pid is None:
            return ProcessInfo(None, "", "", Origin.UNTRACKED)
        try:
            return process_utils.describe(psutil.Process(pid), Origin.UNTRACKED)
        except psutil.Error:
            return ProcessInfo(pid, "", "", Origin.UNTRACKED)
