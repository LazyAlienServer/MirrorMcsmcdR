import os
import signal
import subprocess
import sys
from threading import Event, Thread
from typing import Optional

from mcdreforged.api.all import RText, ServerInterface

from mirror_mcsmcdr.config.mirror_config import MirrorConfig
from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.backend.base import KillTargets, TerminalProxy
from mirror_mcsmcdr.server.status import Capability
from mirror_mcsmcdr.server.tracker import ProcessTracker, TreeView


class SubprocessProxy(TerminalProxy):
    """Run the mirror server as a child process with piped console I/O."""

    name = "subprocess"
    supports = frozenset(Action)

    def __init__(self, config: MirrorConfig, tracker: ProcessTracker) -> None:
        super().__init__(config, tracker)
        self.process: Optional[subprocess.Popen] = None
        self.console_log_enabled = config.terminal.console_log
        self.console_log_limit: Optional[int] = None
        self._output_count = 0
        # The previous line was the mirror MCDR's advanced console prompt.
        self._after_prompt = False
        self._output_thread: Optional[Thread] = None
        self._stop_event = Event()

    @property
    def alive(self) -> bool:
        """Whether the child process this proxy launched is still running."""
        return self.process is not None and self.process.poll() is None

    def _endpoint_alive(self, view: TreeView) -> bool:
        # Only the proxy that launched the child holds its pipes.
        process = self.process
        return view.root_alive and process is not None and view.record is not None and process.pid == view.record.root.pid

    def _launch(self, result: ActionResult) -> ActionResult:
        if self.alive:
            return result.reject(ActionResult.Outcome.WRONG_STATE)

        if self._output_thread is not None:
            self._output_thread.join(timeout=3)
        self._stop_event.clear()
        self._output_count = 0
        self._after_prompt = False

        if not os.path.isdir(self.path):
            return result.reject(ActionResult.Outcome.PATH_NOT_FOUND)

        self.process = subprocess.Popen(
            self.command,
            cwd=self.path,
            shell=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            # The pipes are read and written as UTF-8; without this, the mirror's MCDR uses the locale's encoding.
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            # Own process group, so killpg also reaches the server the shell launched.
            start_new_session=sys.platform != "win32",
        )
        self._output_thread = Thread(
            target=self._read_output_loop,
            name=self.terminal_name,
            daemon=True,
        )
        self._output_thread.start()
        self.tracker.register(self.name, self.path, self.command, self.terminal_name, self.process.pid)
        return result

    def _type(self, view: TreeView, command: str) -> bool:
        if self.send_command(command):
            return True
        self.reset_log_limit()
        return False

    def _kill(self, result: ActionResult) -> ActionResult:
        if not self.is_mcdr:
            return self._kill_recorded(result)
        if not result.snapshot.evidence.endpoint_alive:
            return result.reject(ActionResult.Outcome.FORCE_REQUIRED)
        if result.snapshot.evidence.port_listening and Capability.CONSOLE_INPUT in result.snapshot.capabilities():
            return self._send_console(result, "!!MCDR server kill")
        # Before the port opens, MCDR may not read its console yet.
        self._reap()
        return result

    def forcekill(self) -> None:
        """
        Kill what this proxy launched and wait until the child process has exited.

        For a plugin reload or unload, after which nothing could reach the child's pipes.
        A mirror this proxy did not launch, including an adopted one, keeps running.
        """
        process = self.process
        if process is None:
            return
        view = self.tracker.observe(self.listener)
        record = view.record
        if record is not None and record.backend == self.name and record.adoption is None and record.root.pid == process.pid:
            self._kill_all(live.process for live in view.members)
        self._reap()

    def _end(self, targets: KillTargets) -> list[Exception]:
        errors = super()._end(targets)
        self._reap()
        return errors

    def _reap(self) -> None:
        """Kill the child's process tree, wait for the child to exit and clear its state."""
        process = self.process
        if process is None:
            return
        self._signal_tree(process, force=True)
        process.wait()
        self._cleanup_process()

    @staticmethod
    def _signal_tree(process: subprocess.Popen, force: bool) -> None:
        """
        Signal the launching shell and everything below it; the server is a child of that shell.

        :param force: Send SIGKILL instead of SIGTERM.
        """
        if sys.platform == "win32":
            # Windows has no graceful tree signal; taskkill always forces.
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
            return
        try:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass

    def _read_output_loop(self) -> None:
        process = self.process
        server = ServerInterface.si()
        if process is None or process.stdout is None:
            return

        try:
            while not self._stop_event.is_set():
                line = process.stdout.readline()
                if not line:
                    break
                line = self._without_prompt(line.rstrip("\r\n"))
                if line is None:
                    continue
                if server is not None and self.console_log_enabled or self.console_log_limit is not None:
                    if self.console_log_limit is None or self._output_count < self.console_log_limit:
                        self._output_count += 1
                        server.logger.info(self._format_log_line(line))
                        if self.console_log_limit is not None and self._output_count == self.console_log_limit:
                            server.logger.info(
                                server.rtr("mirror_mcsmcdr.command.log.output_end", count=self.console_log_limit)
                            )
        finally:
            limit = self.console_log_limit
            self.reset_log_limit()
            if limit is not None and server is not None:
                server.logger.info(server.rtr("mirror_mcsmcdr.command.log.reset_on_stop"))

    def _without_prompt(self, line: str) -> Optional[str]:
        """
        Strip what the advanced console of a mirror MCDR adds on a pipe from ``line``.

        After each line, that console writes its prompt ``>`` on a line of its own,
        one blank line for each row it keeps below the prompt, and spaces that end up before the next line.

        :return: The remaining text; None if nothing is left.
        """
        if self._after_prompt:
            if not line:
                return None
            line = line.lstrip(" ")
            self._after_prompt = False
        if line == ">":
            self._after_prompt = True
            return None
        return line

    @staticmethod
    def _format_log_line(line: str) -> RText:
        return RText(f"§7{line}")

    def send_command(self, cmd: str) -> bool:
        """
        Write ``cmd`` as one line to the child's stdin.

        :return: Whether it was written; False if the child is not running or its stdin is closed.
        """
        process = self.process
        if process is None or process.poll() is not None or process.stdin is None:
            return False
        try:
            process.stdin.write(cmd + "\n")
            process.stdin.flush()
        except (BrokenPipeError, ValueError):
            return False
        return True

    def set_console_log(self, enabled: bool) -> None:
        self.console_log_enabled = enabled

    def set_console_log_limit(self, limit: int) -> None:
        """Show at most the next ``limit`` console lines, whether or not console logging is on."""
        self.console_log_limit = limit
        self._output_count = 0

    @property
    def remaining_log_lines(self) -> Optional[int]:
        """How many lines a ``log <count>`` still shows; None when no count is active or it has been used up."""
        if self.console_log_limit is None or self._output_count >= self.console_log_limit:
            return None
        return self.console_log_limit - self._output_count

    def reset_log_limit(self) -> None:
        self.console_log_limit = None
        self._output_count = 0

    def _cleanup_process(self) -> None:
        self.reset_log_limit()
        self._stop_event.set()
        if self._output_thread is not None:
            self._output_thread.join(timeout=3)
        self.process = None
        self._output_thread = None
