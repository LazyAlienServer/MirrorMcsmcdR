from typing import Any, Iterable, Optional

import psutil

from mirror_mcsmcdr.server.system_utils import process_utils


class PortListener:
    """Finds what listens on a local TCP port."""

    def __init__(self, port: int) -> None:
        self.port = port

    def owners(self) -> set[Optional[int]]:
        """
        Return the pids of the processes listening on the port; None stands for one whose pid cannot be read.

        A listener owned by another user usually has an unreadable pid, so the port is free only if this is empty.
        """
        try:
            connections = psutil.net_connections(kind="tcp")
        except psutil.AccessDenied:
            # On macOS only root sees the sockets of the whole system; the sockets of this user's processes remain readable.
            return {process.pid for process in process_utils.all_processes() if self._listens(process)}
        return {connection.pid for connection in connections if self._matches(connection)}

    def listened_by(self, processes: Iterable[psutil.Process]) -> bool:
        """
        Whether one of ``processes`` listens on the port, judged from their own sockets only.

        Much cheaper than :meth:`owners` on Linux, which maps every socket on the machine to its process.
        A process whose sockets cannot be read counts as not listening.
        """
        return any(self._listens(process) for process in processes)

    def _listens(self, process: psutil.Process) -> bool:
        try:
            # psutil before 6 names this method connections().
            connections = getattr(process, "net_connections", None) or process.connections
            return any(self._matches(connection) for connection in connections(kind="tcp"))
        except psutil.Error:
            return False

    def _matches(self, connection: Any) -> bool:
        return connection.status == psutil.CONN_LISTEN and bool(connection.laddr) and connection.laddr.port == self.port
