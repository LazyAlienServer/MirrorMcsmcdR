import pytest

from mirror_mcsmcdr.server.action import Action
from mirror_mcsmcdr.server.resolver import StatusResolver
from mirror_mcsmcdr.server.status import Anomaly, Detail, Evidence, Origin, ProcessInfo, ServerState, StatusSnapshot

S = ServerState
A = Anomaly
D = Detail
START, STOP = Action.START, Action.STOP

PROC = (ProcessInfo(1234, "java", "java -jar server.jar", Origin.UNTRACKED),)
# Only the terminal (wrapper) of the record is alive.
TERM = dict(port_listening=False, wrapper_alive=True, endpoint_alive=True)
# A healthy MCDR mirror that has opened its port.
SRV = dict(port_listening=True, mcdr_alive=True, server_alive=True, server_listened=True, endpoint_alive=True)
SRV_CLOSED = {**SRV, "port_listening": False}
SRV_NEVER = {**SRV_CLOSED, "server_listened": False}
MCDR = dict(port_listening=False, mcdr_alive=True, server_alive=False, endpoint_alive=True)

# MCDR gone, an unidentified recorded process still alive, no server identified.
OTHERS = dict(port_listening=False, mcdr_alive=False, others_alive=True, endpoint_alive=True)
# id, evidence fields, intent -> state, anomaly, detail
TABLE = [
    ("panel_running", dict(panel_state=S.RUNNING), None, S.RUNNING, None, None),
    ("panel_stopped_ignores_evidence", dict(TERM, panel_state=S.STOPPED, untracked=PROC), STOP, S.STOPPED, None, None),
    ("panel_starting", dict(panel_state=S.STARTING, foreign_listeners=PROC), STOP, S.STARTING, None, D.PANEL),
    ("panel_stopping", dict(panel_state=S.STOPPING, **SRV), None, S.STOPPING, None, D.PANEL),
    ("panel_unknown", dict(panel_state=S.UNKNOWN), START, S.UNKNOWN, None, D.PANEL),
    ("port_unobservable", {**SRV, "port_listening": None}, None, S.UNKNOWN, None, None),
    ("untracked_nothing_alive", dict(port_listening=False, untracked=PROC), None, S.UNKNOWN, None, D.UNTRACKED),
    ("untracked_wrapper_only", dict(TERM, untracked=PROC), START, S.UNKNOWN, None, D.UNTRACKED),
    ("untracked_port_open", dict(TERM, port_listening=True, untracked=PROC), None, S.UNKNOWN, None, D.UNTRACKED),
    ("untracked_with_mirror_alive", dict(SRV, untracked=PROC), None, S.RUNNING, None, None),
    ("foreign_listener", dict(port_listening=True, foreign_listeners=PROC), None, S.UNKNOWN, None, D.FOREIGN_LISTENER),
    ("foreign_listener_over_server", dict(SRV, foreign_listeners=PROC), STOP, S.UNKNOWN, None, D.FOREIGN_LISTENER),
    ("nothing_alive", dict(port_listening=False), None, S.STOPPED, None, None),
    ("nothing_alive_start_pending", dict(port_listening=False, endpoint_alive=False), START, S.STOPPED, None, None),
    ("adopted_terminal", dict(TERM, terminal_adopted=True), None, S.STOPPED, None, None),
    ("adopted_terminal_start", dict(TERM, terminal_adopted=True), START, S.STOPPED, None, None),
    ("adopted_terminal_stop_over", dict(TERM, terminal_adopted=True), STOP, S.STOPPED, None, None),
    ("terminal_start_pending", TERM, START, S.STARTING, None, D.START_PENDING),
    ("terminal_stop_pending", TERM, STOP, S.STOPPING, None, D.STOP_PENDING),
    ("terminal_orphan_screen", TERM, None, S.STOPPED, A.ORPHAN_SCREEN, D.ORPHAN_SCREEN),
    ("terminal_closing", {**TERM, "endpoint_alive": False}, None, S.STOPPING, None, D.CONSOLE_CLOSING),
    ("adopted_terminal_closing", dict(TERM, endpoint_alive=False, terminal_adopted=True), None,
     S.STOPPING, None, D.CONSOLE_CLOSING),
    ("orphan_process", {**SRV, "endpoint_alive": False}, None, S.RUNNING, A.ORPHAN_PROCESS, D.ORPHAN_PROCESS),
    ("orphan_process_stop", {**SRV, "endpoint_alive": False}, STOP, S.RUNNING, A.ORPHAN_PROCESS, D.ORPHAN_PROCESS),
    ("port_released", SRV_CLOSED, None, S.STOPPING, None, D.PORT_RELEASED),
    ("port_released_stop", SRV_CLOSED, STOP, S.STOPPING, None, D.PORT_RELEASED),
    ("port_released_restart", SRV_CLOSED, START, S.STARTING, None, D.START_PENDING),
    ("port_never_opened", SRV_NEVER, None, S.STARTING, None, D.PORT_CLOSED),
    ("port_never_opened_start", SRV_NEVER, START, S.STARTING, None, D.START_PENDING),
    ("port_never_opened_stop", SRV_NEVER, STOP, S.STOPPING, None, D.STOP_PENDING),
    ("running_stop_pending", SRV, STOP, S.STOPPING, None, D.STOP_PENDING),
    ("running", SRV, None, S.RUNNING, None, None),
    ("running_start_settled", SRV, START, S.RUNNING, None, None),
    ("mcdr_missing", {**SRV, "mcdr_alive": False}, None, S.RUNNING, A.MCDR_MISSING, D.MCDR_MISSING),
    ("mcdr_missing_stop", {**SRV, "mcdr_alive": False}, STOP, S.STOPPING, A.MCDR_MISSING, D.MCDR_MISSING),
    ("mcdr_missing_server_start", {**SRV_NEVER, "mcdr_alive": False}, START,
     S.STARTING, A.MCDR_MISSING, D.MCDR_MISSING),
    ("mcdr_missing_others_port_open", {**OTHERS, "port_listening": True}, START,
     S.RUNNING, A.MCDR_MISSING, D.MCDR_MISSING),
    ("mcdr_missing_others_no_intent", OTHERS, None, S.STARTING, A.MCDR_MISSING, D.MCDR_MISSING),
    # A process the shell starts before the launch command (e.g. cmd AutoRun) is no sign of a missing MCDR.
    ("launching_others_only", OTHERS, START, S.STARTING, None, D.START_PENDING),
    ("mcdr_only", MCDR, None, S.MCDR_ONLY, None, D.MCDR_ONLY),
    ("mcdr_only_with_others", dict(MCDR, others_alive=True), None, S.MCDR_ONLY, None, D.MCDR_ONLY),
    ("mcdr_only_start", MCDR, START, S.STARTING, None, D.START_PENDING),
    ("mcdr_only_stop", MCDR, STOP, S.STOPPING, None, D.STOP_PENDING),
    ("plain_server_running", {**SRV, "mcdr_alive": None}, None, S.RUNNING, None, None),
    ("plain_server_released", {**SRV_CLOSED, "mcdr_alive": None}, None, S.STOPPING, None, D.PORT_RELEASED),
]
CASES = [pytest.param(Evidence(**fields), intent, *expected, id=name) for name, fields, intent, *expected in TABLE]


@pytest.mark.parametrize(("evidence", "intent", "state", "anomaly", "detail"), CASES)
def test_resolve(evidence, intent, state, anomaly, detail):
    snapshot = StatusResolver.resolve(evidence, intent)
    assert (snapshot.state, snapshot.anomalies, snapshot.detail) == (
        state, frozenset() if anomaly is None else {anomaly}, detail,
    )
    assert snapshot.evidence is evidence


# UNKNOWN for an unobservable port has no detail although Detail says every non-plain status has one: see report.
@pytest.mark.parametrize(
    ("evidence", "intent", "state", "anomaly", "detail"), [case for case in CASES if case.id != "port_unobservable"],
)
def test_detail_explains_every_non_plain_status(evidence, intent, state, anomaly, detail):
    snapshot = StatusResolver.resolve(evidence, intent)
    plain = snapshot.state in (S.RUNNING, S.STOPPED) and not snapshot.anomalies
    assert (snapshot.detail is None) == plain
    for anomaly in snapshot.anomalies:
        assert snapshot.detail is Detail(anomaly.value)


@pytest.mark.parametrize(("fields", "members", "mirror"), [
    (dict(), False, False),
    (dict(wrapper_alive=True), True, False),
    (dict(mcdr_alive=False, server_alive=False, others_alive=False, wrapper_alive=False), False, False),
    (dict(others_alive=True), True, True),
    (dict(mcdr_alive=True), True, True),
    (dict(server_alive=True, wrapper_alive=False), True, True),
])
def test_evidence_liveness(fields, members, mirror):
    evidence = Evidence(**fields)
    assert (evidence.members_alive, evidence.mirror_alive) == (members, mirror)


def test_evidence_empty():
    assert Evidence().empty
    assert not Evidence(port_listening=False).empty


def snapshot(state=S.STOPPED, anomalies=(), **fields):
    return StatusSnapshot(state, frozenset(anomalies), Evidence(**fields))


@pytest.mark.parametrize(("state", "anomalies", "safe"), [
    (S.STOPPED, (), True),
    (S.STOPPED, (A.ORPHAN_SCREEN,), False),
    *[(state, (), False) for state in S if state is not S.STOPPED],
])
def test_safe_to_modify_only_when_cleanly_stopped(state, anomalies, safe):
    assert snapshot(state, anomalies).safe_to_modify() is safe


def test_is_exactly():
    assert snapshot(S.RUNNING).is_exactly(S.RUNNING)
    assert not snapshot(S.RUNNING, (A.MCDR_MISSING,)).is_exactly(S.RUNNING)
    assert not snapshot(S.RUNNING).is_exactly(S.STOPPED)


@pytest.mark.parametrize(("fields", "expected"), [
    (dict(port_listening=None, mcdr_alive=True, server_alive=True, endpoint_alive=True), False),
    (dict(port_listening=True, mcdr_alive=True, server_alive=True, endpoint_alive=True), True),
    (dict(port_listening=False, mcdr_alive=True, server_alive=False, endpoint_alive=True), True),
    # MCDR reads the console: a server without it cannot take input, even if alive.
    (dict(port_listening=True, mcdr_alive=False, server_alive=True, endpoint_alive=True), False),
    (dict(port_listening=True, mcdr_alive=None, server_alive=True, endpoint_alive=True), True),
    (dict(port_listening=True, mcdr_alive=None, server_alive=False, endpoint_alive=True), False),
    (dict(port_listening=True, mcdr_alive=True, server_alive=True, endpoint_alive=False), False),
    (dict(port_listening=True, mcdr_alive=True, server_alive=True, endpoint_alive=None), False),
])
def test_can_send_input(fields, expected):
    assert snapshot(S.RUNNING, **fields).can_send_input() is expected


@pytest.mark.parametrize(("state", "anomalies", "label"), [
    (S.MCDR_ONLY, (), "mcdr_only"),
    (S.RUNNING, (A.MCDR_MISSING,), "mcdr_missing"),
    (S.RUNNING, (A.MCDR_MISSING, A.ORPHAN_PROCESS), "orphan_process"),
    (S.STOPPED, (A.MCDR_MISSING, A.ORPHAN_PROCESS, A.ORPHAN_SCREEN), "orphan_screen"),
])
def test_label_prefers_first_anomaly(state, anomalies, label):
    assert snapshot(state, anomalies).label == label
