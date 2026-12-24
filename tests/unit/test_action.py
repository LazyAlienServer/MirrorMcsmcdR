import pytest

from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.status import Anomaly, Evidence, ServerState, StatusSnapshot

Outcome = ActionResult.Outcome
S = ServerState

# The confirmed design: in which states each action goes ahead when nothing is anomalous.
EXPECTED_ALLOWED = {
    Action.START: {S.STOPPED, S.MCDR_ONLY},
    Action.STOP: {S.RUNNING, S.MCDR_ONLY},
    Action.KILL: {S.STARTING, S.RUNNING, S.STOPPING, S.MCDR_ONLY},
    Action.FORCEKILL: {S.STARTING, S.RUNNING, S.STOPPING, S.MCDR_ONLY, S.UNKNOWN},
}


def snapshot(state, *anomalies):
    return StatusSnapshot(state, frozenset(anomalies), Evidence())


@pytest.mark.parametrize("state", ServerState)
@pytest.mark.parametrize("action", Action)
def test_check_by_state(action, state):
    result = ActionResult.check(action, snapshot(state))
    allowed = state in EXPECTED_ALLOWED[action]
    assert result.outcome is (Outcome.ACCEPTED if allowed else Outcome.WRONG_STATE)
    assert result.accepted is allowed


@pytest.mark.parametrize("state", ServerState)
@pytest.mark.parametrize(("anomalies", "allowed"), [
    # Without a console, only a forced kill can clean up an orphaned process.
    ((Anomaly.ORPHAN_PROCESS,), {Action.FORCEKILL}),
    ((Anomaly.ORPHAN_PROCESS, Anomaly.ORPHAN_SCREEN), {Action.FORCEKILL}),
    ((Anomaly.ORPHAN_SCREEN,), {Action.KILL, Action.FORCEKILL}),
    ((Anomaly.MCDR_MISSING,), {Action.KILL, Action.FORCEKILL}),
], ids=["orphan_process", "orphan_process_and_screen", "orphan_screen", "mcdr_missing"])
@pytest.mark.parametrize("action", Action)
def test_check_with_anomaly_ignores_state(action, anomalies, allowed, state):
    result = ActionResult.check(action, snapshot(state, *anomalies))
    assert result.outcome is (Outcome.ACCEPTED if action in allowed else Outcome.ANOMALY)
    assert result.accepted is (action in allowed)


def test_reject_keeps_action_and_snapshot():
    status = snapshot(ServerState.STOPPED)
    result = ActionResult.check(Action.START, status).reject(Outcome.FOREIGN_LISTENER)
    assert (result.action, result.snapshot, result.outcome) == (Action.START, status, Outcome.FOREIGN_LISTENER)
    assert not result.accepted
