import re
import shutil
import subprocess
import time
from threading import Lock
from typing import Optional, Sequence

import psutil

from mirror_mcsmcdr.server.system_utils import process_utils


class ScreenError(RuntimeError):
    """A screen command failed, or its result cannot be determined."""


class ScreenMissing(ScreenError):
    """No screen executable is in the PATH of this process: it is not installed, or MCDR was started with a PATH that lacks it."""


class Screen:
    """
    A detached GNU screen session whose shell launches the server, addressed by the session pid.

    The pid is set by :meth:`create`, or passed in by a caller that kept it from an earlier launch. The session is
    identified by its pid and, if known, the start token of that pid; its name may change while it runs.
    Every method may be called from any thread.
    """

    # screen accepts 80 bytes after -S, and the "<pid>." prefix takes up to 8 of them.
    _MAX_NAME_BYTES = 64
    # screen rebuilds a command received through -X in a 768 byte buffer and silently cuts off the rest.
    _MAX_STUFF_BYTES = 740
    _COMMAND_TIMEOUT = 5.0
    _DISCOVERY_TIMEOUT = 2.0
    _LIVE_STATES = ("attached", "detached")

    # Shared: a new session is found by diffing two listings, which a same-named session from another mirror would break.
    # Acquire before the instance lock.
    _create_lock = Lock()

    @staticmethod
    def require() -> None:
        """
        Check that screen can be run.

        :raises ScreenMissing: No screen executable is found in PATH.
        """
        if shutil.which("screen") is None:
            raise ScreenMissing("screen is not found in PATH")

    def __init__(self, name: str, path: str, pid: Optional[int] = None, window: str = "0", token: Optional[str] = None) -> None:
        """
        :param name: The session name to start a session with; an existing session is addressed by its current name.
        :param path: The working directory the session starts in.
        :param pid: The pid of an existing session; None until :meth:`create` starts one.
        :param window: The window commands are typed into; a session the plugin creates has only window 0.
        :param token: The start token of the session's pid, so that a later session reusing the pid is not taken
            for it; None to trust the pid alone.
        :raises ScreenError: screen cannot address a session with this name.
        """
        if not name or len(name.encode()) > self._MAX_NAME_BYTES or any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
            raise ScreenError(f"Invalid screen name {name!r}: 1 to {self._MAX_NAME_BYTES} bytes without control characters are required")
        self.name = name
        self.path = path
        self.pid = pid
        self.window = window
        self.token = token
        self._lock = Lock()
        self._parses_remote_commands: Optional[bool] = None

    def exists(self) -> bool:
        """
        Whether the session is alive.

        :raises ScreenError: The sessions could not be listed.
        """
        with self._lock:
            return self._session_name() is not None

    def create(self, command: str) -> None:
        """
        Start a session in ``path`` and type ``command`` into its shell.

        The session closes itself when the command succeeds, and stays open for inspection when it fails.

        :raises ScreenError: The session could not be started, or could not be told apart from the others.
            In the second case a session that nothing refers to may be left behind.
            :attr:`pid` stays set if a started session may still be running the command.
        """
        with self._create_lock, self._lock:
            text = self._stuff_text(command + "&&exit")
            known = self._sessions()
            started = self._run(["-dmS", self.name], cwd=self.path)
            if started.returncode != 0:
                raise ScreenError(f"Cannot start screen {self.name}: {self._output(started)}")
            self.pid = self._discover(known)
            try:
                self._send_to(self.pid, self.name, ["-p", "0", "-X", "stuff", text])
            except ScreenError as error:
                raise ScreenError(f"Cannot launch in screen {self.name}: {error}{self._discard(self.pid)}") from error

    def send(self, command: str) -> None:
        """
        Type a command into the session.

        Returning means that screen accepted the command, not that the program in the session acted on it.

        :raises ScreenError: There is no session, or screen did not accept the command.
        """
        with self._lock:
            text = self._stuff_text(command)
            name = self._session_name()
            if self.pid is None or name is None:
                raise ScreenError(f"Screen {self.name} does not exist")
            self._send_to(self.pid, name, ["-p", self.window, "-X", "stuff", text])

    def quit(self) -> None:
        """
        Close the session, which hangs up on every process in it; does nothing if there is no session.

        The session may take a moment to disappear after this returns.

        :raises ScreenError: The session is still there and screen did not accept the command.
        """
        with self._lock:
            name = self._session_name()
            if self.pid is None or name is None:
                return
            try:
                self._send_to(self.pid, name, ["-X", "quit"])
            except ScreenError:
                # The session may have ended by itself in the meantime, which is just as good.
                if self._session_name() is not None:
                    raise

    def _session_name(self) -> Optional[str]:
        """Return the current name of the session if it is alive; None otherwise."""
        if self.pid is None:
            return None
        name = next((name for pid, name in self._sessions() if pid == self.pid), None)
        if name is None or self.token is None:
            return name
        try:
            return name if process_utils.start_token(psutil.Process(self.pid)) == self.token else None
        except psutil.Error:
            return None

    def _sessions(self) -> set[tuple[int, str]]:
        """
        Return the live sessions of this user as (pid, name) pairs. A dead socket waiting for ``screen -wipe`` is not live.

        :raises ScreenError: The listing is not recognized; returning no sessions would make callers forget their session.
        """
        listing = self._run(["-ls"])
        output = self._output(listing)
        sessions = set()
        recognized = "No Sockets found" in output
        for line in listing.stdout.splitlines():
            # Lines look like "\t<pid>.<name>\t(<date>)\t(<state>)"; the date is present only since screen 4.1.
            fields = line.strip().split("\t")
            pid, _, name = fields[0].partition(".")
            if len(fields) < 2 or not pid.isdigit() or not name:
                continue
            recognized = True
            if fields[-1].strip("()").lower().endswith(self._LIVE_STATES):
                sessions.add((int(pid), name))
        if not recognized:
            raise ScreenError(f"Cannot list screens: {output}")
        return sessions

    def _discover(self, known: set[tuple[int, str]]) -> int:
        """Wait for the session just started to appear, which happens a moment after screen returns, and return its pid."""
        deadline = time.monotonic() + self._DISCOVERY_TIMEOUT
        while True:
            new = [pid for pid, name in self._sessions() - known if name == self.name]
            if len(new) == 1:
                return new[0]
            if len(new) > 1:
                raise ScreenError(f"Several screens named {self.name} appeared at once ({new}), none of them is used")
            if time.monotonic() >= deadline:
                raise ScreenError(f"Screen {self.name} was started but did not show up")
            time.sleep(0.1)

    def _discard(self, pid: int) -> str:
        """
        Close a session that could not be used.

        :return: An empty string if the session is gone. Otherwise a note for the error message,
            and :attr:`pid` stays set, since the launch may have gone through after all.
        """
        try:
            self._send_to(pid, self.name, ["-X", "quit"])
        except ScreenError:
            try:
                gone = (pid, self.name) not in self._sessions()
            except ScreenError:
                gone = False
            if not gone:
                return f"; screen {pid}.{self.name} could not be closed and may still be running"
        self.pid = None
        return ""

    def _send_to(self, pid: int, name: str, args: Sequence[str]) -> None:
        # Always address by pid: the name alone is ambiguous when two mirrors share it.
        sent = self._run(["-S", f"{pid}.{name}", *args])
        if sent.returncode != 0:
            raise ScreenError(f"Screen {self.name} rejected `{' '.join(args[:3])}`: {self._output(sent)}")

    def _run(self, args: Sequence[str], cwd: Optional[str] = None) -> "subprocess.CompletedProcess[str]":
        try:
            return subprocess.run(["screen", *args], cwd=cwd, capture_output=True, text=True, errors="replace", timeout=self._COMMAND_TIMEOUT)
        except FileNotFoundError as error:
            # Also raised when the working directory is gone.
            missing = ScreenMissing if shutil.which("screen") is None else ScreenError
            raise missing(f"Cannot run screen: {error}") from error
        except OSError as error:
            raise ScreenError(f"Cannot run screen: {error}") from error
        except subprocess.TimeoutExpired:
            raise ScreenError(f"`screen {' '.join(args[:3])}` did not return in time; it may have taken effect all the same") from None

    @staticmethod
    def _output(completed: "subprocess.CompletedProcess[str]") -> str:
        return (completed.stdout + completed.stderr).strip()

    def _stuff_text(self, line: str) -> str:
        """
        Encode one line of input plus Enter so that the installed screen's ``stuff`` command types it literally.

        :raises ScreenError: The line is longer than screen accepts.
        """
        if self._parses_remote_commands is None:
            # The output looks like "Screen version 4.09.01 (GNU) 20-Aug-23"; an unreadable version is taken as current.
            version = re.search(r"Screen version (\d+)\.(\d+)", self._output(self._run(["-v"])))
            self._parses_remote_commands = version is None or (int(version.group(1)), int(version.group(2))) >= (4, 1)
        if not self._parses_remote_commands:
            # Up to 4.0, the text is typed exactly as given.
            return line + "\n"
        # Since 4.1, a command received through -X is parsed like a screenrc line, even without a shell in between:
        # ^x is a control character, \ an escape and $ a variable.
        text = line.replace("\\", "\\\\").replace("^", "\\^").replace("$", "\\$") + "\n"
        # A double quote costs one more byte when screen rebuilds the command.
        size = len(text.encode()) + text.count('"')
        if size > self._MAX_STUFF_BYTES:
            raise ScreenError(f"The command is too long for screen ({size} bytes, at most {self._MAX_STUFF_BYTES}): put it into a script and run that instead")
        return text
