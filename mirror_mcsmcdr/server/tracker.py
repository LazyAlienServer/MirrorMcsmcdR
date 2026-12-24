import json
import os
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Collection, Optional

import psutil

from mirror_mcsmcdr.server.system_utils import process_utils
from mirror_mcsmcdr.server.system_utils.port_utils import PortListener


class Role(Enum):
    MCDR = "mcdr"
    SERVER = "server"
    CHILD = "child"
    WRAPPER = "wrapper"
    OTHER = "other"


@dataclass(frozen=True)
class Member:
    pid: int
    token: str
    role: Role
    listened: bool = False


@dataclass(frozen=True)
class Adoption:
    """
    How to reach a mirror that the plugin found running instead of launching it.

    Unless :attr:`owned`, its console belongs to whoever started it: the plugin types into it, but never closes it
    or ends the processes above the root.
    """

    # "windows", "screen", or None if there is no usable console.
    console: Optional[str]
    session_pid: Optional[int] = None
    session_name: Optional[str] = None
    window: Optional[str] = None
    # The whole terminal was adopted with the mirror: its outermost process is the root, and it is closed like a launch.
    owned: bool = False
    # Start token of the session's pid; None in records of earlier versions, whose session is trusted by pid alone.
    session_token: Optional[str] = None

    def to_json(self) -> dict[str, Any]:
        return {
            "console": self.console, "session_pid": self.session_pid, "session_name": self.session_name, "window": self.window, "owned": self.owned,
            "session_token": self.session_token,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Adoption":
        """
        Parse an adoption written by :meth:`to_json`.

        :raises KeyError, TypeError, ValueError: ``data`` is not an adoption.
        """
        def optional(value: Any, kind: type) -> Any:
            return None if value is None else kind(value)

        return cls(
            optional(data["console"], str), optional(data["session_pid"], int), optional(data["session_name"], str), optional(data["window"], str),
            # Records of earlier versions could only adopt the mirror without its terminal.
            bool(data.get("owned", False)),
            optional(data.get("session_token"), str),
        )


@dataclass(frozen=True)
class ProcessRecord:
    """
    The last launch or adoption of the plugin, kept across plugin reloads.

    The launch settings are those used for that launch, so a changed config only applies from the next launch.
    The root is the process the plugin spawned; on Linux and Windows it also owns the console that controls the mirror.
    For an adopted mirror, the root is its MCDR (the Java process of a plain server), or the terminal it runs in if the
    whole terminal was adopted, and :attr:`adoption` describes its console.
    """

    generation: int
    backend: str
    launch_path: str
    launch_command: str
    terminal_name: str
    root: Member
    # Parents before their children.
    members: tuple[Member, ...]
    active: bool
    adoption: Optional[Adoption] = None

    def to_json(self) -> dict[str, Any]:
        def member(m: Member) -> dict[str, Any]:
            return {"pid": m.pid, "token": m.token, "role": m.role.value, "listened": m.listened}

        return {
            "generation": self.generation,
            "backend": self.backend,
            "launch_path": self.launch_path,
            "launch_command": self.launch_command,
            "terminal_name": self.terminal_name,
            "root": member(self.root),
            "members": [member(m) for m in self.members],
            "state": "active" if self.active else "exited",
            "adoption": self.adoption.to_json() if self.adoption is not None else None,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "ProcessRecord":
        """
        Parse a record written by :meth:`to_json`.

        :raises KeyError, TypeError, ValueError: ``data`` is not a record.
        """
        def member(m: dict[str, Any]) -> Member:
            # Records of earlier versions have no "listened".
            return Member(int(m["pid"]), str(m["token"]), Role(m["role"]), bool(m.get("listened", False)))

        return cls(
            int(data["generation"]),
            str(data["backend"]),
            str(data["launch_path"]),
            str(data["launch_command"]),
            str(data["terminal_name"]),
            member(data["root"]),
            tuple(member(m) for m in data["members"]),
            {"active": True, "exited": False}[data["state"]],
            # Records of earlier versions, which could only launch, have no "adoption".
            Adoption.from_json(data["adoption"]) if data.get("adoption") is not None else None,
        )


@dataclass(frozen=True)
class LiveMember:
    member: Member
    # psutil refuses to act on a later process that reuses the pid.
    process: psutil.Process


@dataclass(frozen=True)
class TreeView:
    """The tracked processes and the listeners of the configured port, observed at one moment."""

    record: Optional[ProcessRecord]
    # Parents before their children.
    members: tuple[LiveMember, ...]
    # None stands for a listener whose pid cannot be read.
    listeners: frozenset[Optional[int]]
    # Checked before the members; None if not checked.
    console: Optional[bool] = None

    def member_pids(self) -> set[int]:
        return {live.member.pid for live in self.members}

    def alive(self, *roles: Role) -> bool:
        return any(live.member.role in roles for live in self.members)

    @property
    def root_alive(self) -> bool:
        # Compared by pid and token: the member may have changed since, e.g. listened.
        root = self.record.root if self.record is not None else None
        return root is not None and any((live.member.pid, live.member.token) == (root.pid, root.token) for live in self.members)

    def foreign_listeners(self) -> list[Optional[int]]:
        members = self.member_pids()
        return [pid for pid in self.listeners if pid not in members]


class ProcessTracker:
    """
    Tracks the processes of one mirror launch in a record that survives plugin and config reloads.

    Only the processes in the record count as the mirror; nothing else is searched for.
    Every method may be called from any thread.
    """

    def __init__(self, path: Path, warn: Callable[..., None]) -> None:
        """
        :param path: The JSON file the record is kept in.
        :param warn: Reports a problem on the console, given a translation key under ``process_record`` and its arguments.
        """
        self.path = path
        self._warn = warn
        self._lock = Lock()
        self._record = self._load()

    def register(self, backend: str, launch_path: str, launch_command: str, terminal_name: str, pid: int) -> None:
        """Record a launch whose root process was just spawned, replacing the previous record."""
        with self._lock:
            try:
                process = psutil.Process(pid)
                root = Member(pid, process_utils.start_token(process), self._role_of_root(process))
            except psutil.Error:
                # The launch failed; nothing to track.
                return
            generation = (self._record.generation if self._record is not None else 0) + 1
            self._record = ProcessRecord(generation, backend, launch_path, launch_command, terminal_name, root, (root,), True)
            self._save()

    def adopt(self, backend: str, launch_path: str, process: psutil.Process, adoption: Adoption) -> None:
        """
        Record a mirror the plugin did not launch, with ``process`` as its root, replacing the previous record.

        Its descendants join at the next observation, as for a launch.

        :raises psutil.Error: The process is gone or cannot be read.
        """
        with self._lock:
            root = Member(process.pid, process_utils.start_token(process), self._role_of_root(process))
            command = " ".join(process.cmdline())
            generation = (self._record.generation if self._record is not None else 0) + 1
            self._record = ProcessRecord(generation, backend, launch_path, command, adoption.session_name or "", root, (root,), True, adoption)
            self._save()

    def observe(self, listener: PortListener, console: Optional[Callable[[ProcessRecord], Optional[bool]]] = None) -> TreeView:
        """
        Recheck the members, add their new descendants and look at the port; the record is updated to match.

        :param console: Tells whether the console of an active record still exists; None skips that check.
            It is called before the members are checked. A console closes only after the processes in it,
            so a console found gone while a member is found alive was really lost, not closed in between.
        """
        with self._lock:
            # Read first, so a listener appearing meanwhile is found among the members, not taken for a stranger.
            listeners = frozenset(listener.owners())
            record = self._record
            members: list[LiveMember] = []
            console_found: Optional[bool] = None
            if record is not None and record.active:
                if console is not None:
                    console_found = console(record)
                known = {member.pid for member in record.members}
                live_members = self._revalidate(record.members)
                # A shell that exec'd into MCDR while it was being classified may have been taken for OTHER.
                recheck = not any(live.member.role is Role.MCDR for live in live_members)
                # Before the descendants are classified: a shell's children are classified from its role.
                revalidated = [self._after_exec(live, recheck) for live in live_members]
                promoted = {
                    after.member.pid for before, after in zip(live_members, revalidated)
                    if before.member.role is not Role.MCDR and after.member.role is Role.MCDR
                }
                members = self._take_in_descendants(revalidated, record.root.pid)
                members = self._tell_server_apart(members, {live.member.pid for live in members} - known, listeners, promoted)
                members = [
                    LiveMember(replace(live.member, listened=True), live.process) if live.member.pid in listeners and not live.member.listened else live
                    for live in members
                ]
                updated = replace(record, members=tuple(live.member for live in members), active=bool(members))
                if updated != record:
                    self._record = record = updated
                    self._save()
            # A listener that has exited since was a member now gone, or nothing: not a stranger.
            member_pids = {live.member.pid for live in members}
            listeners = frozenset(pid for pid in listeners if pid is None or pid in member_pids or psutil.pid_exists(pid))
            return TreeView(record, tuple(members), listeners, console_found)

    def live_processes(self) -> tuple[list[psutil.Process], bool]:
        """
        Return the recorded processes that are still alive, checked against their identities.

        Nothing else is looked at, and the record is not written.

        :return: The live processes, and whether every process the record held at the last observation is among them.
        """
        with self._lock:
            record = self._record
            if record is None or not record.active:
                return [], True
            live = self._revalidate(record.members)
            return [member.process for member in live], len(live) == len(record.members)

    @staticmethod
    def _revalidate(members: tuple[Member, ...]) -> list[LiveMember]:
        live = []
        for member in members:
            try:
                process = psutil.Process(member.pid)
                if process_utils.start_token(process) == member.token and process_utils.is_alive(process):
                    live.append(LiveMember(member, process))
            except psutil.Error:
                pass
        return live

    @classmethod
    def _take_in_descendants(cls, members: list[LiveMember], root_pid: int) -> list[LiveMember]:
        known = {live.member.pid for live in members}
        # Breadth first, so that a child's role is decided from its parent's.
        index = 0
        while index < len(members):
            parent = members[index]
            index += 1
            try:
                children = parent.process.children()
            except psutil.Error:
                continue
            for child in children:
                if child.pid in known:
                    continue
                try:
                    member = Member(child.pid, process_utils.start_token(child), cls._role_of_child(child, parent.member, root_pid))
                except psutil.Error:
                    continue
                if process_utils.is_alive(child):
                    known.add(child.pid)
                    members.append(LiveMember(member, child))
        return members

    @staticmethod
    def _tell_server_apart(
        members: list[LiveMember], new: set[int], listeners: frozenset[Optional[int]], promoted: Collection[int] = (),
    ) -> list[LiveMember]:
        """
        Mark which process launched by an MCDR is the server, and the others as OTHER.

        The one the port listener descends from is certainly the server. Failing that, the one already known as the server;
        failing that, a new one that the MCDR config describes as the server.

        :param promoted: MCDRs recognized only now; their processes were recorded before, as OTHER. They are judged
            as new ones, and become CHILD, as if taken in under that MCDR, if the server is not found.
        """
        by_pid = {live.member.pid: live for live in members}
        mcdr = {pid for pid, live in by_pid.items() if live.member.role is Role.MCDR}
        # Maps each process to the child of an MCDR it descends from; parents come first.
        branch: dict[int, int] = {}
        parents: dict[int, int] = {}
        for live in members:
            # The console host of an MCDR is neither the server nor another of its processes.
            if live.member.role in (Role.MCDR, Role.WRAPPER):
                continue
            try:
                parent = parents[live.member.pid] = live.process.ppid()
            except psutil.Error:
                continue
            if parent in mcdr:
                branch[live.member.pid] = live.member.pid
            elif parent in branch:
                branch[live.member.pid] = branch[parent]
        heads = set(branch.values())
        regrouped = {head for head in heads if parents[head] in promoted}
        server = next((branch[pid] for pid in listeners if pid in branch), None)
        if server is None:
            server = next((pid for pid in heads if by_pid[pid].member.role is Role.SERVER), None)
        if server is None:
            server = next((
                pid for pid in heads & (new | regrouped) if process_utils.is_server_of(by_pid[pid].process, by_pid[parents[pid]].process)
            ), None)
        if server is None and not regrouped:
            return members
        told_apart = []
        for live in members:
            head = branch.get(live.member.pid)
            if head is None:
                role = live.member.role
            elif server is None:
                role = Role.CHILD if head in regrouped else live.member.role
            else:
                role = Role.SERVER if head == server else Role.OTHER
            told_apart.append(live if role is live.member.role else LiveMember(replace(live.member, role=role), live.process))
        return told_apart

    @classmethod
    def _after_exec(cls, live: LiveMember, recheck_other: bool) -> LiveMember:
        """
        Update the role of a shell that replaced itself with the command it runs, keeping its pid and start time.

        ``bash -c`` does this with its last command, often only after the shell was recorded. The console host of an
        MCDR is a wrapper but no shell, so it keeps its role.

        :param recheck_other: Also look again whether an OTHER member is MCDR. During exec, the name and the
            arguments of the process change one after the other, so a shell read in between is neither.
        """
        try:
            if live.member.role is Role.OTHER:
                role = Role.MCDR if recheck_other and process_utils.is_mcdr(live.process) else Role.OTHER
            elif live.member.role is Role.WRAPPER and not process_utils.is_console_host(live.process):
                role = cls._role_of_root(live.process)
            else:
                return live
        except psutil.Error:
            return live
        return live if role is live.member.role else LiveMember(replace(live.member, role=role), live.process)

    @staticmethod
    def _role_of_root(process: psutil.Process) -> Role:
        if process_utils.is_mcdr(process):
            return Role.MCDR
        return Role.WRAPPER if process_utils.is_shell(process) else Role.OTHER

    @staticmethod
    def _role_of_child(process: psutil.Process, parent: Member, root_pid: int) -> Role:
        if process_utils.is_mcdr(process):
            return Role.MCDR
        # The console host of an MCDR that has its own console, as when MCDR is started by hand on Windows.
        if parent.role is Role.MCDR and process_utils.is_console_host(process):
            return Role.WRAPPER
        if parent.role is Role.MCDR:
            return Role.CHILD
        if parent.role in (Role.SERVER, Role.CHILD):
            return parent.role
        # Only the shell a terminal opens and the console host of the root; a script the command runs is not a wrapper.
        if parent.pid == root_pid and parent.role is Role.WRAPPER and process_utils.is_shell(process):
            return Role.WRAPPER
        return Role.OTHER

    def _load(self) -> Optional[ProcessRecord]:
        try:
            with open(self.path, encoding="utf8") as file:
                return ProcessRecord.from_json(json.load(file))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as e:
            self._warn("unreadable", path=self.path, error=e)
            return None

    def _save(self) -> None:
        """Write the record; if that fails, the record stays in memory only and is lost on the next plugin reload."""
        assert self._record is not None
        temp_path = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(temp_path, "w", encoding="utf8") as file:
                json.dump(self._record.to_json(), file, indent=2)
            os.replace(temp_path, self.path)
        except OSError as e:
            self._warn("unwritable", path=self.path, error=e)
