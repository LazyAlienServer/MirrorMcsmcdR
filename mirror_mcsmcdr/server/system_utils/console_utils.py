import subprocess
import sys
from typing import Optional

# The helper runs in its own process because a process is attached to one console at a time;
# detaching MCDR from its own console to borrow another would break MCDR's console input.
_TYPE_INTO_CONSOLE = r"""
import ctypes, os, sys
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.restype = wintypes.HANDLE
GENERIC_READ_WRITE, FILE_SHARE_READ_WRITE, OPEN_EXISTING = 0xC0000000, 0x3, 3
KEY_EVENT, VK_RETURN = 1, 0x0D


class KeyEvent(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", wintypes.BOOL),
        ("wRepeatCount", wintypes.WORD),
        ("wVirtualKeyCode", wintypes.WORD),
        ("wVirtualScanCode", wintypes.WORD),
        ("UnicodeChar", wintypes.WCHAR),
        ("dwControlKeyState", wintypes.DWORD),
    ]


class InputRecord(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("Event", KeyEvent)]


pid, mode = int(sys.argv[1]), sys.argv[2]
kernel32.FreeConsole()
if not kernel32.AttachConsole(pid):
    sys.exit(1)
if mode == "list":
    size = 64
    while True:
        pids = (wintypes.DWORD * size)()
        count = kernel32.GetConsoleProcessList(pids, size)
        if count == 0:
            sys.exit(1)
        if count <= size:
            break
        size = count
    print(" ".join(str(attached) for attached in pids[:count] if attached != os.getpid()))
    sys.exit(0)
console_input = kernel32.CreateFileW("CONIN$", GENERIC_READ_WRITE, FILE_SHARE_READ_WRITE, None, OPEN_EXISTING, 0, None)
if console_input == wintypes.HANDLE(-1).value:
    sys.exit(1)
if mode == "check":
    sys.exit(0)
text = sys.argv[3] + "\r"
records = (InputRecord * (len(text) * 2))()
for index, char in enumerate(text):
    for offset, key_down in enumerate((True, False)):
        record = records[index * 2 + offset]
        record.EventType = KEY_EVENT
        record.Event = KeyEvent(key_down, 1, VK_RETURN if char == "\r" else 0, 0, char, 0)
written = wintypes.DWORD()
ok = kernel32.WriteConsoleInputW(console_input, records, len(records), ctypes.byref(written))
sys.exit(0 if ok and written.value == len(records) else 1)
"""


def send_console_command(pid: int, command: str) -> bool:
    """
    Type a command, followed by Enter, into the console window the given process runs in. Windows only.

    Whatever reads that console receives the command: the given process itself,
    or the process that launched it and shares its console.

    :return: Whether the command was typed; False if the process is gone or has no console.
    """
    return _succeeded(_run_helper(str(pid), "type", command))


def has_console(pid: int) -> bool:
    """Whether the given process runs in a console that input can be typed into. Windows only."""
    return _succeeded(_run_helper(str(pid), "check"))


def console_processes(pid: int) -> Optional[set[int]]:
    """
    Return the processes attached to the console the given process runs in, the given one included. Windows only.

    :return: None if the process is gone or has no console.
    """
    completed = _run_helper(str(pid), "list")
    if completed is None or completed.returncode != 0:
        return None
    return {int(attached) for attached in completed.stdout.split()}


def _run_helper(*args: str) -> "Optional[subprocess.CompletedProcess[str]]":
    """Run the console helper script with ``args``; None if it does not exit within 10 seconds."""
    if sys.platform != "win32":
        raise RuntimeError("The console helper runs only on Windows")
    try:
        return subprocess.run(
            [sys.executable, "-c", _TYPE_INTO_CONSOLE, *args],
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return None


def _succeeded(completed: "Optional[subprocess.CompletedProcess[str]]") -> bool:
    return completed is not None and completed.returncode == 0
