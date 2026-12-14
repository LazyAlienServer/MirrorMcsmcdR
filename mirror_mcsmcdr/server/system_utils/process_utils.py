import os
import re
import sys
from pathlib import Path
from typing import Callable, Collection, Iterable, Iterator, Optional

import psutil

from mirror_mcsmcdr.mcdr_config import CONFIG_FILE, MCDRConfigError, read_mcdr_config
from mirror_mcsmcdr.server.status import Origin, ProcessInfo

# python, python3, python3.12, pythonw, pypy3 and their .exe forms.
_PYTHON = re.compile(r"^(python|pythonw|pypy)(\d+(\.\d+)*)?(\.exe)?$")
_MCDR_SCRIPTS = frozenset({"mcdreforged.py", "mcdreforged", "mcdreforged.exe"})
_OPTIONS_WITH_VALUE = frozenset({"-X", "-W", "--check-hash-based-pycs"})
# What a launch command runs in: the terminal, its shell and, on Windows, the console host.
_SHELLS = frozenset({"screen", "sh", "bash", "dash", "zsh", "ksh", "ash", "fish", "cmd.exe", "conhost.exe", "powershell.exe", "pwsh", "pwsh.exe"})

_boot_id: Optional[str] = None

ProcessIdentity = tuple[int, str]


def start_token(process: psutil.Process) -> str:
    """
    Return a value that tells this process apart from a later one with the same pid.

    On Linux it is the boot id plus the start time in clock ticks since boot, which a change of the system clock does not affect.
    Elsewhere it is the creation time.

    :raises psutil.Error: The process is gone or cannot be read.
    """
    if sys.platform.startswith("linux"):
        global _boot_id
        if _boot_id is None:
            with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as file:
                _boot_id = file.read().strip()
        try:
            with open(f"/proc/{process.pid}/stat", encoding="utf8", errors="replace") as file:
                stat = file.read()
        except FileNotFoundError:
            raise psutil.NoSuchProcess(process.pid) from None
        # The name in parentheses may contain spaces; the start time is the 20th field after it.
        return f"{_boot_id}:{stat[stat.rindex(')') + 2:].split()[19]}"
    return repr(process.create_time())


def identity(process: psutil.Process) -> ProcessIdentity:
    return process.pid, start_token(process)


def identities(processes: Iterable[psutil.Process]) -> frozenset[ProcessIdentity]:
    """Skip processes that exited or cannot be read."""
    found = set()
    for process in processes:
        try:
            found.add(identity(process))
        except psutil.Error:
            pass
    return frozenset(found)


def is_alive(process: psutil.Process) -> bool:
    """Whether the process is running and not a zombie; False if it cannot be read."""
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def is_mcdr(process: psutil.Process) -> bool:
    """
    Whether the process is an MCDR instance, judged from its arguments as the Python interpreter parses them.

    A shell whose command line merely contains an MCDR command, such as ``cmd /C python -m mcdreforged``, is not.

    :raises psutil.Error: The arguments cannot be read.
    """
    cmdline = process.cmdline()
    if not cmdline:
        return False
    executable = os.path.basename(cmdline[0]).lower()
    if executable in ("mcdreforged", "mcdreforged.exe"):
        return True
    if not _PYTHON.match(executable):
        return False
    args = cmdline[1:]
    index = 0
    while index < len(args):
        arg = args[index]
        if arg.startswith("-m"):
            module = arg[2:] or (args[index + 1] if index + 1 < len(args) else "")
            return module == "mcdreforged"
        if arg.startswith("-c") or arg == "-":
            return False
        if arg.startswith("-"):
            index += 2 if arg in _OPTIONS_WITH_VALUE else 1
            continue
        return os.path.basename(arg).lower() in _MCDR_SCRIPTS
    return False


def is_shell(process: psutil.Process) -> bool:
    """
    Whether the process is a terminal, shell or console host that a launch command runs in.

    :raises psutil.Error: The name cannot be read.
    """
    return process.name().lower() in _SHELLS


def is_console_host(process: psutil.Process) -> bool:
    """
    Whether the process hosts the console window of its parent on Windows.

    :raises psutil.Error: The name cannot be read.
    """
    return process.name().lower() == "conhost.exe"


def is_server_of(process: psutil.Process, mcdr: psutil.Process) -> bool:
    """
    Whether ``process``, a child of ``mcdr``, is the server as the current config of that MCDR describes it.

    MCDR runs a ``start_command`` string through the shell and a list directly, in ``working_directory``.
    False whenever something cannot be read, or the config was changed after the server started.
    """
    try:
        mcdr_cwd = Path(mcdr.cwd())
        config = read_mcdr_config(mcdr_cwd / _config_argument(mcdr.cmdline()))
        cmdline = process.cmdline()
    except (psutil.Error, MCDRConfigError):
        return False
    command = config.get("start_command")
    if isinstance(command, str):
        matches = _shell_runs(cmdline, command)
    elif isinstance(command, list) and all(isinstance(arg, str) for arg in command):
        matches = cmdline == command
    else:
        matches = False
    working_directory = config.get("working_directory", "server")
    if not matches or not isinstance(working_directory, str):
        return matches
    try:
        cwd = process.cwd()
    except psutil.Error:
        # The working directory cannot be read, so the matching command alone decides.
        return True
    return _same_path(cwd, str(mcdr_cwd / working_directory))


def _config_argument(mcdr_cmdline: list[str]) -> str:
    """Return the ``--config`` value MCDR was started with, relative to its working directory; the default file if none."""
    for index, arg in enumerate(mcdr_cmdline):
        if arg == "--config" and index + 1 < len(mcdr_cmdline):
            return mcdr_cmdline[index + 1]
        if arg.startswith("--config="):
            return arg[len("--config="):]
    return CONFIG_FILE


def _shell_runs(cmdline: list[str], command: str) -> bool:
    """Whether ``cmdline`` is the shell that ``subprocess`` starts for ``command`` with ``shell=True``."""
    if sys.platform == "win32":
        # The shell is "cmd.exe /c <command>"; psutil reads its arguments back split at spaces and without their quotes.
        return (
            len(cmdline) > 2 and os.path.basename(cmdline[0]).lower() == "cmd.exe" and cmdline[1].lower() == "/c"
            and " ".join(cmdline[2:]).replace('"', "").split() == command.replace('"', "").split()
        )
    return cmdline == ["/bin/sh", "-c", command]


def find_mcdr_in(path: str, exclude: Collection[int]) -> list[psutil.Process]:
    """
    Find the MCDR instances of this user whose working directory is ``path``, among all processes.

    Only the outermost process of a chain counts: an entry point launcher and the interpreter it starts are one instance.
    A process whose working directory, owner or arguments cannot be read is skipped.

    :param exclude: Pids to skip.
    """
    def named(name: str) -> bool:
        name = name.lower()
        return bool(_PYTHON.match(name)) or name in _MCDR_SCRIPTS

    return _find_in(path, exclude, named, is_mcdr)


def find_java_in(path: str, exclude: Collection[int], name: re.Pattern[str]) -> list[psutil.Process]:
    """
    Find the Java processes of this user whose working directory is ``path``, the way :func:`find_mcdr_in` finds MCDR.

    :param exclude: Pids to skip.
    :param name: Searched for in the process name, which is not lowercased.
    """
    return _find_in(path, exclude, lambda process_name: name.search(process_name) is not None, lambda _: True)


def _find_in(
    path: str, exclude: Collection[int], named: Callable[[str], bool], matches: Callable[[psutil.Process], bool],
) -> list[psutil.Process]:
    target = _normalized(path)
    owner = _owner(psutil.Process())
    found: dict[int, psutil.Process] = {}
    # The name is checked first: the working directory and the arguments are read from the process itself, which is slow on Windows.
    for process in all_processes():
        if process.pid in exclude:
            continue
        try:
            if named(process.name()) and _normalized(process.cwd()) == target and _owner(process) == owner and matches(process):
                found[process.pid] = process
        except psutil.Error:
            continue
    outermost = []
    for process in found.values():
        try:
            if process.ppid() in found:
                continue
        except psutil.Error:
            continue
        outermost.append(process)
    return outermost


def own_lineage() -> set[int]:
    """Return the pids of this process and of its ancestors."""
    process = psutil.Process()
    return {process.pid} | {parent.pid for parent in process.parents()}


def all_processes() -> Iterator[psutil.Process]:
    """
    Yield every process, each looked up afresh.

    This avoids ``psutil.process_iter``: since psutil 6 it returns cached objects from earlier calls and misses
    a pid that a new process took in between. Such an object keeps the old name on Windows and raises on Linux.
    """
    for pid in psutil.pids():
        try:
            yield psutil.Process(pid)
        except psutil.Error:
            continue


def _owner(process: psutil.Process) -> object:
    """
    Return the real uid on Linux, the user name elsewhere.

    :raises psutil.Error: The owner cannot be read.
    """
    return process.uids().real if sys.platform.startswith("linux") else process.username()


def _normalized(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _same_path(a: str, b: str) -> bool:
    return _normalized(a) == _normalized(b)


def describe(process: psutil.Process, origin: Origin) -> ProcessInfo:
    """Describe a process for reporting; fields that cannot be read are left empty."""
    try:
        name = process.name()
    except psutil.Error:
        name = ""
    try:
        cmdline = " ".join(process.cmdline())
    except psutil.Error:
        cmdline = ""
    return ProcessInfo(process.pid, name, cmdline, origin)
