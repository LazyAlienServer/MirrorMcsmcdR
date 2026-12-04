import os
from dataclasses import replace
from typing import Optional

import psutil

from mirror_mcsmcdr.config.mirror_config import MirrorConfig
from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.backend.base import KillTargets, TerminalProxy
from mirror_mcsmcdr.server.status import Capability
from mirror_mcsmcdr.server.system_utils import process_utils
from mirror_mcsmcdr.server.system_utils.screen_utils import Screen, ScreenError
from mirror_mcsmcdr.server.tracker import Adoption, ProcessRecord, ProcessTracker, TreeView


class LinuxProxy(TerminalProxy):
    """Run the mirror in a screen session."""

    name = "linux"
    supports = frozenset(Action)

    def __init__(self, config: MirrorConfig, tracker: ProcessTracker) -> None:
        """
        :raises ScreenMissing: The screen command is not available.
        :raises ScreenError: The terminal name cannot be used as a screen session name.
        :raises re.error: The ``java_name`` setting is not a valid regular expression.
        """
        super().__init__(config, tracker)
        Screen.require()
        # Validates the session name before anything is launched.
        Screen(self.terminal_name, self.path)

    def _screen(self, record: Optional[ProcessRecord]) -> Screen:
        """
        The screen of the recorded launch, or the screen window an adopted mirror runs in, by session pid and start token.

        :raises ScreenError: There is no record, or it is neither a launch by this backend nor an adopted mirror in a screen.
        """
        if record is None or record.backend != self.name:
            raise ScreenError("No screen was launched by this plugin")
        adoption = record.adoption
        if adoption is None:
            return Screen(record.terminal_name, record.launch_path, record.root.pid, token=record.root.token)
        if adoption.console != "screen" or adoption.session_name is None:
            raise ScreenError("The adopted mirror runs in no screen")
        return Screen(adoption.session_name, record.launch_path, adoption.session_pid, adoption.window or "0", adoption.session_token)

    def _console_exists(self, record: ProcessRecord) -> Optional[bool]:
        if record.backend != self.name or (record.adoption is not None and record.adoption.console != "screen"):
            return False
        return self._screen(record).exists()

    def _console_of(self, process: psutil.Process) -> Adoption:
        # Screen sets STY and WINDOW for what it starts. Skip launchers that clear them, such as sudo; stop at screen itself.
        try:
            lineage = [process, *process.parents()]
        except psutil.Error:
            return Adoption(None)
        for current in lineage:
            try:
                if current.name().lower() == "screen":
                    break
                environ = current.environ()
            except psutil.Error:
                continue
            session, window = environ.get("STY"), environ.get("WINDOW")
            if not session or window is None:
                continue
            pid, _, name = session.partition(".")
            try:
                # STY outlives the session in a process that left it, and the pid may now be another session's.
                screen = next((ancestor for ancestor in lineage if pid.isdigit() and ancestor.pid == int(pid)), None)
                if screen is None:
                    break
                token = process_utils.start_token(screen)
                # is_running() compares with the creation time sampled with the ancestor, so the token read before it is that process's.
                if not screen.is_running():
                    break
                if Screen(name, self.path, int(pid), window, token).exists():
                    return Adoption("screen", int(pid), name, window, session_token=token)
            except (ScreenError, psutil.Error):
                pass
            break
        return Adoption(None)

    def terminal_of(self, process: psutil.Process) -> Optional[tuple[psutil.Process, Adoption]]:
        adoption = self._console_of(process)
        if adoption.session_pid is None:
            return None
        # Not found if the mirror has left the session, e.g. through setsid: closing the session would not end it.
        session = next((parent for parent in process.parents() if parent.pid == adoption.session_pid), None)
        return (session, replace(adoption, owned=True)) if session is not None else None

    def _endpoint_alive(self, view: TreeView) -> bool:
        return view.root_alive and bool(view.console)

    def _launch(self, result: ActionResult) -> ActionResult:
        if not os.path.exists(self.path):
            return result.reject(ActionResult.Outcome.PATH_NOT_FOUND)
        screen = Screen(self.terminal_name, self.path)
        try:
            screen.create(self.command)
        finally:
            # Even if create() failed: a session that could not be closed may still run the command.
            if screen.pid is not None:
                self.tracker.register(self.name, self.path, self.command, self.terminal_name, screen.pid)
        return result

    def _type(self, view: TreeView, command: str) -> bool:
        self._screen(view.record).send(command)
        return True

    def _kill(self, result: ActionResult) -> ActionResult:
        if not self.is_mcdr:
            return self._kill_recorded(result)
        if not result.snapshot.evidence.endpoint_alive:
            return result.reject(ActionResult.Outcome.FORCE_REQUIRED)
        if result.snapshot.evidence.port_listening and Capability.CONSOLE_INPUT in result.snapshot.capabilities():
            return self._send_console(result, "!!MCDR server kill")
        view = self.tracker.observe(self.listener)
        if view.record is not None and view.record.adoption is not None and not view.record.adoption.owned:
            # A session adopted without the mirror's terminal is not the plugin's to close.
            errors = self._kill_all(live.process for live in view.members)
            if errors:
                raise errors[0]
            return result
        self._screen(view.record).quit()
        return result

    def _close(self, view: TreeView) -> list[Exception]:
        try:
            self._screen(view.record).quit()
        except ScreenError as error:
            return [error]
        return []

    def _end(self, targets: KillTargets) -> list[Exception]:
        record = targets.record
        # Close the plugin's own session through screen, which also removes its socket; leave one that is not the plugin's alone.
        owned = record is not None and record.backend == self.name and (record.adoption is None or record.adoption.owned)
        session = record.root.pid if record is not None and owned else None
        errors = self._kill_all(process for _, process in targets.processes if process.pid != session)
        if session is None:
            return errors
        try:
            self._screen(record).quit()
        except ScreenError as error:
            errors.append(error)
            errors += self._kill_all(process for _, process in targets.processes if process.pid == session)
        return errors
