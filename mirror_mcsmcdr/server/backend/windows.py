import os
import subprocess
from typing import Optional

import psutil

from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.backend.base import TerminalProxy
from mirror_mcsmcdr.server.system_utils.console_utils import console_processes, has_console, send_console_command
from mirror_mcsmcdr.server.tracker import Adoption, TreeView


class WindowsProxy(TerminalProxy):
    """Run the mirror in a new console window."""

    name = "windows"
    supports = frozenset(Action)

    def _endpoint_alive(self, view: TreeView) -> bool:
        # A launched console lives as long as its cmd.exe; an adopted mirror's console as long as its root.
        adoption = view.record.adoption if view.record is not None else None
        return view.root_alive and (adoption is None or adoption.console == "windows")

    def _console_of(self, process: psutil.Process) -> Adoption:
        return Adoption("windows" if has_console(process.pid) else None)

    def terminal_of(self, process: psutil.Process) -> Optional[tuple[psutil.Process, Adoption]]:
        # The window's host (conhost, Windows Terminal, an editor) is never attached to the console, so it is never the root.
        attached = console_processes(process.pid)
        if attached is None:
            return None
        root = process
        for parent in process.parents():
            if parent.pid not in attached:
                break
            root = parent
        # A mirror alone in its console needs no terminal of its own: the plain adoption already ends everything in it.
        return (root, Adoption("windows", owned=True)) if root.pid != process.pid else None

    def _launch(self, result: ActionResult) -> ActionResult:
        if not os.path.exists(self.path):
            return result.reject(ActionResult.Outcome.PATH_NOT_FOUND)
        # One string: with a list, the launch command's quotes would be escaped and cmd.exe would pass the escapes on.
        # /S makes cmd.exe strip only the outer pair of quotes.
        process = subprocess.Popen(f'cmd.exe /S /C "title {self.terminal_name}&&{self.command}"', cwd=self.path, creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.tracker.register(self.name, self.path, self.command, self.terminal_name, process.pid)
        return result

    def _type(self, view: TreeView, command: str) -> bool:
        readers = self._console_readers
        # The readers share one console, so one accepted send is enough.
        return any(send_console_command(live.member.pid, command) for live in view.members if live.member.role in readers)

    def _kill(self, result: ActionResult) -> ActionResult:
        view = self.tracker.observe(self.listener)
        owners = [live.process for live in view.members if live.member.pid in view.listeners]
        # The launcher exits once the port owners die. Before the port opens, kill everything launched.
        errors = self._kill_all(owners or [live.process for live in view.members])
        if errors:
            raise errors[0]
        return result
