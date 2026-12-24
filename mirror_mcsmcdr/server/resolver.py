from typing import Optional

from mirror_mcsmcdr.server.action import Action
from mirror_mcsmcdr.server.status import Anomaly, Detail, Evidence, ServerState, StatusSnapshot


class StatusResolver:
    """Turns what the backends observed, plus what the plugin last asked for, into a status."""

    @staticmethod
    def resolve(evidence: Evidence, intent: Optional[Action]) -> StatusSnapshot:
        """
        Decide the status from ``evidence``.

        :param intent: :attr:`Action.START` or :attr:`Action.STOP` while that action is still settling; None if none is.
            It only decides between states that the evidence cannot tell apart.
        """
        if evidence.panel_state is not None:
            plain = evidence.panel_state in (ServerState.RUNNING, ServerState.STOPPED)
            return StatusSnapshot(evidence.panel_state, frozenset(), evidence, None if plain else Detail.PANEL)

        stopping = intent is Action.STOP
        pending = {Action.START: ServerState.STARTING, Action.STOP: ServerState.STOPPING}.get(intent) if intent else None
        pending_detail = {Action.START: Detail.START_PENDING, Action.STOP: Detail.STOP_PENDING}.get(intent) if intent else None
        anomaly: Optional[Anomaly] = None
        detail: Optional[Detail] = None

        if evidence.port_listening is None:
            state = ServerState.UNKNOWN
        elif evidence.untracked and not evidence.mirror_alive:
            # The mirror runs outside the plugin's control, whether or not the port is open yet; a wrapper left in the
            # record, such as the shell of a terminal adopted whole, does not run it.
            state, detail = ServerState.UNKNOWN, Detail.UNTRACKED
        elif evidence.foreign_listeners:
            state, detail = ServerState.UNKNOWN, Detail.FOREIGN_LISTENER
        elif not evidence.members_alive:
            state = ServerState.STOPPED
        elif not (evidence.mcdr_alive or evidence.server_alive or evidence.others_alive):
            # Only the terminal is there: it has not run the command yet, or it is closing after the command ended.
            if evidence.terminal_adopted and evidence.endpoint_alive:
                # A terminal adopted whole stays open when the mirror ends and runs nothing more; the plugin closes it
                # after a stop and before a start, so a pending stop is over.
                state = ServerState.STOPPED
            elif pending is not None:
                state, detail = pending, pending_detail
            elif evidence.endpoint_alive:
                # Left behind by a command that failed.
                state, anomaly = ServerState.STOPPED, Anomaly.ORPHAN_SCREEN
            else:
                state, detail = ServerState.STOPPING, Detail.CONSOLE_CLOSING
        elif not evidence.endpoint_alive:
            state, anomaly = ServerState.RUNNING, Anomaly.ORPHAN_PROCESS
        elif evidence.server_alive or (evidence.others_alive and evidence.mcdr_alive is False):
            if not evidence.port_listening:
                if evidence.server_listened and (pending is None or stopping):
                    # The server closes the port while exiting, for example when stopped from its own console.
                    state, detail = ServerState.STOPPING, Detail.PORT_RELEASED
                elif pending is not None:
                    state, detail = pending, pending_detail
                else:
                    # The port opens only a while after the process appears, and never for a wrong process.
                    # A server never seen listening may also be exiting, e.g. adopted after closing the port.
                    state, detail = ServerState.STARTING, Detail.PORT_CLOSED
            elif stopping:
                state, detail = ServerState.STOPPING, Detail.STOP_PENDING
            else:
                state = ServerState.RUNNING
            # While a start settles, a process not identified yet, such as one the shell's AutoRun starts, is no sign
            # of a missing MCDR.
            launching = intent is Action.START and not evidence.server_alive and not evidence.port_listening
            if evidence.mcdr_alive is False and not launching:
                anomaly = Anomaly.MCDR_MISSING
        else:
            # MCDR without a server: it is loading or unloading, or it was told to stop only the server.
            state, detail = pending or ServerState.MCDR_ONLY, pending_detail or Detail.MCDR_ONLY

        if anomaly is not None:
            detail = Detail(anomaly.value)
        return StatusSnapshot(state, frozenset() if anomaly is None else frozenset({anomaly}), evidence, detail)
