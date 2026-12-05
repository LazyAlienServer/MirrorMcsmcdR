from typing import Iterable, Optional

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
            found = [(connection, connection.pid) for connection in psutil.net_connections(kind="tcp")]
        except psutil.AccessDenied:
            # On macOS only root sees the sockets of the whole system; the sockets of this user's processes remain readable.
            found = []
            for process in process_utils.all_processes():
                try:
                    # psutil before 6 names this method connections().
                    list_connections = getattr(process, "net_connections", None) or process.connections
                    found += [(connection, process.pid) for connection in list_connections(kind="tcp")]
                except psutil.Error:
                    pass
        return {pid for connection, pid in found if connection.status == psutil.CONN_LISTEN and connection.laddr and connection.laddr.port == self.port}

    def listened_by(self, processes: Iterable[psutil.Process]) -> bool:
        """
        Whether one of ``processes`` listens on the port, judged from their own sockets only.

        Much cheaper than :meth:`owners` on Linux, which maps every socket on the machine to its process.
        A process whose sockets cannot be read counts as not listening.
        """
        for process in processes:
            try:
                # psutil before 6 names this method connections().
                list_connections = getattr(process, "net_connections", None) or process.connections
                if any(
                    connection.status == psutil.CONN_LISTEN and connection.laddr and connection.laddr.port == self.port
                    for connection in list_connections(kind="tcp")
                ):
                    return True
            except psutil.Error:
                pass
        return False
