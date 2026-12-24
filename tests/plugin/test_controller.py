import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import psutil
import pytest

from mirror_mcsmcdr.server import controller
from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.backend.base import ServerBackend, TerminalProxy
from mirror_mcsmcdr.server.controller import RecoverOutcome, ServerController, WaitEnd
from mirror_mcsmcdr.server.status import Anomaly, Detail, Evidence, Origin, ServerState, StatusSnapshot
from mirror_mcsmcdr.server.system_utils import process_utils
from mirror_mcsmcdr.server.system_utils.port_utils import PortListener
from mirror_mcsmcdr.server.system_utils.process_utils import ProcessIdentity
from mirror_mcsmcdr.server.system_utils.screen_utils import ScreenError
from mirror_mcsmcdr.server.tracker import Adoption, ProcessRecord, ProcessTracker, TreeView

Outcome = ActionResult.Outcome
STOPPED = Evidence(port_listening=False)
IDLE = Evidence(port_listening=False, mcdr_alive=True, endpoint_alive=True)
RUNNING = Evidence(port_listening=True, mcdr_alive=True, server_alive=True, endpoint_alive=True)
EXITING = replace(RUNNING, port_listening=False, server_listened=True)
ORPHAN = replace(RUNNING, endpoint_alive=False)


def make_controller(backend: ServerBackend) -> ServerController:
    return ServerController([backend], start_timeout=3, stop_timeout=5)


class Backend(ServerBackend):
    supports = frozenset(Action)

    def __init__(self) -> None:
        self.now = 0.0
        self.evidence: Evidence | Exception = RUNNING
        self.changes: list[Evidence | Exception] = []
        self.calls: list[Action] = []
        self.outcome = Outcome.ACCEPTED
        self.after_action: Evidence | None = None

    def monotonic(self) -> float:
        return self.now

    def observe(self) -> Evidence:
        if isinstance(self.evidence, Exception):
            raise self.evidence
        return self.evidence

    def perform(self, result: ActionResult, listed: frozenset[ProcessIdentity] | None = None) -> ActionResult:
        self.calls.append(result.action)
        if self.after_action is not None:
            self.evidence = self.after_action
        return replace(result, outcome=self.outcome)

    def watch(self, timeout: float) -> None:
        assert timeout > 0 and self.now < 100, "wait did not terminate"
        self.now += timeout
        if self.changes:
            self.evidence = self.changes.pop(0)


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Backend:
    fake = Backend()
    # Advance only the controller's clock, not pytest's or psutil's.
    monkeypatch.setattr(controller, "time", fake)
    return fake


@pytest.mark.parametrize("action,pending,expiry", [
    (Action.START, ServerState.STARTING, 3),
    (Action.STOP, ServerState.STOPPING, 5),
])
def test_intent_expires_on_ambiguous_evidence(backend: Backend, action: Action, pending: ServerState, expiry: int) -> None:
    backend.evidence = IDLE
    server = make_controller(backend)
    assert server.execute(action).accepted
    backend.now = expiry - 0.5
    assert server.status().state is pending
    assert server.settling() is pending
    backend.now = expiry
    assert server.status().state is ServerState.MCDR_ONLY
    assert server.settling() is None


@pytest.mark.parametrize("action,final,state", [
    (Action.START, RUNNING, ServerState.RUNNING),
    (Action.STOP, STOPPED, ServerState.STOPPED),
])
def test_settled_intent_does_not_return(backend: Backend, action: Action, final: Evidence, state: ServerState) -> None:
    backend.evidence = IDLE
    server = make_controller(backend)
    assert server.execute(action).accepted
    backend.evidence = final
    assert server.status().state is state
    backend.evidence = IDLE
    assert server.status().state is ServerState.MCDR_ONLY
    assert server.settling() is None


@pytest.mark.parametrize("state", [ServerState.STARTING, ServerState.STOPPING])
def test_only_panel_transitions_count_as_settling_without_intent(backend: Backend, state: ServerState) -> None:
    server = make_controller(backend)
    backend.evidence = Evidence(panel_state=state)
    assert server.settling() is state
    backend.evidence = replace(RUNNING, port_listening=False) if state is ServerState.STARTING else EXITING
    assert server.status().state is state
    assert server.settling() is None


def test_retry_renews_stop_without_clearing_it_on_precheck(backend: Backend) -> None:
    server = make_controller(backend)
    assert server.execute(Action.STOP).accepted
    backend.now = 4
    assert server.status(ignore_stop=True).state is ServerState.RUNNING
    assert server.check(Action.STOP, retry=True).accepted
    assert server.execute(Action.STOP).outcome is Outcome.WRONG_STATE
    assert server.execute(Action.STOP, retry=True).accepted
    assert backend.calls == [Action.STOP, Action.STOP]
    backend.now = 8
    assert server.settling() is ServerState.STOPPING
    backend.now = 9
    assert server.status().state is ServerState.RUNNING


def test_retry_does_not_ignore_start(backend: Backend) -> None:
    backend.evidence = IDLE
    server = make_controller(backend)
    assert server.execute(Action.START).accepted
    result = server.execute(Action.STOP, retry=True)
    assert result.outcome is Outcome.WRONG_STATE
    assert result.snapshot.detail is Detail.START_PENDING
    assert backend.calls == [Action.START]


@pytest.mark.parametrize("action", [Action.KILL, Action.FORCEKILL])
def test_kill_ends_pending_stop(backend: Backend, action: Action) -> None:
    server = make_controller(backend)
    assert server.execute(Action.STOP).accepted
    assert server.execute(action).accepted
    assert server.status().state is ServerState.RUNNING
    assert server.settling() is None


@pytest.mark.parametrize("evidence,retry,expected", [
    (STOPPED, False, Outcome.WRONG_STATE),
    (ORPHAN, False, Outcome.ANOMALY),
    (EXITING, True, Outcome.ALREADY_STOPPING),
])
def test_stop_refused_before_input(backend: Backend, evidence: Evidence, retry: bool, expected: Outcome) -> None:
    backend.evidence = evidence
    server = make_controller(backend)
    assert server.check(Action.STOP, retry=retry).outcome is expected
    assert server.execute(Action.STOP, retry=retry).outcome is expected
    assert not backend.calls
    assert server.settling() is None


def test_unsupported_action_and_recovery(backend: Backend) -> None:
    backend.supports = frozenset({Action.START})
    server = make_controller(backend)
    assert server.check(Action.STOP).outcome is Outcome.UNSUPPORTED
    assert server.execute(Action.STOP).outcome is Outcome.UNSUPPORTED
    assert not backend.calls
    assert server.recover(None).outcome is RecoverOutcome.UNSUPPORTED
    assert server.close_terminal() == []


def test_failed_launch_leaves_no_start_pending(backend: Backend) -> None:
    backend.evidence = STOPPED
    backend.outcome = Outcome.PATH_NOT_FOUND
    server = make_controller(backend)
    assert server.execute(Action.START).outcome is Outcome.PATH_NOT_FOUND
    backend.evidence = IDLE
    assert server.status().state is ServerState.MCDR_ONLY
    assert server.settling() is None


@pytest.mark.parametrize("after,expected", [
    (replace(RUNNING, port=25566), Outcome.CONSOLE_INPUT_FAILED),
    (STOPPED, Outcome.WRONG_STATE),
    (IDLE, Outcome.WRONG_STATE),  # Still allowed, but now requires exit rather than stop_exit.
    (ORPHAN, Outcome.ANOMALY),
])
def test_console_failure_rejudged_without_resending(backend: Backend, after: Evidence, expected: Outcome) -> None:
    backend.outcome = Outcome.CONSOLE_INPUT_FAILED
    backend.after_action = after
    server = make_controller(backend)
    result = server.execute(Action.STOP)
    assert result.outcome is expected
    assert result.snapshot.evidence == after
    assert backend.calls == [Action.STOP]
    assert server.settling() is None


def running(snapshot: StatusSnapshot) -> bool:
    return snapshot.is_exactly(ServerState.RUNNING)


def test_wait_rechecks_after_wakeup_and_recovers_from_error(backend: Backend) -> None:
    backend.evidence = STOPPED
    backend.changes = [OSError("temporary"), IDLE, RUNNING]
    result = make_controller(backend).wait_until(
        running, 10, 2, give_up=lambda s: s.state is ServerState.UNKNOWN, tolerate=lambda e: isinstance(e, OSError),
    )
    assert result.end is WaitEnd.REACHED
    assert result.snapshot.evidence == RUNNING
    assert result.error is None
    assert backend.now == 6


def test_wait_limits_last_interval_and_reports_latest_status(backend: Backend) -> None:
    backend.evidence = STOPPED
    backend.changes = [IDLE, IDLE, ORPHAN]
    result = make_controller(backend).wait_until(running, 5, 2)
    assert result.end is WaitEnd.TIMEOUT
    assert result.snapshot.anomalies == {Anomaly.ORPHAN_PROCESS}
    assert backend.now == 5


def test_wait_gives_up_before_deadline(backend: Backend) -> None:
    backend.evidence = IDLE
    backend.changes = [STOPPED, RUNNING]
    result = make_controller(backend).wait_until(running, 10, 2, give_up=StatusSnapshot.safe_to_modify)
    assert result.end is WaitEnd.GAVE_UP
    assert result.snapshot.state is ServerState.STOPPED
    assert backend.now == 2


def test_cancelled_wait_returns_previous_snapshot(backend: Backend) -> None:
    backend.evidence = IDLE
    backend.changes = [RUNNING]
    result = make_controller(backend).wait_until(running, 10, 2, cancelled=lambda: True)
    assert result.end is WaitEnd.CANCELLED
    assert result.snapshot.state is ServerState.MCDR_ONLY
    assert backend.now == 2


def test_wait_propagates_errors_unless_tolerated(backend: Backend) -> None:
    error = OSError("offline")
    backend.evidence = error
    server = make_controller(backend)
    with pytest.raises(OSError, match="offline"):
        server.wait_until(running, 0, 1)
    result = server.wait_until(lambda _: True, 0, 1, tolerate=lambda e: e is error)
    assert result.end is WaitEnd.TIMEOUT
    assert result.snapshot.state is ServerState.UNKNOWN
    assert result.error is error


class Listener(PortListener):
    owner: int | None = None

    def owners(self) -> set[int | None]:
        return set() if self.owner is None else {self.owner}


class Terminal(TerminalProxy):
    name = "test"
    supports = frozenset(Action)

    def __init__(self, path: Path, root: subprocess.Popen[str]) -> None:
        self.path = str(path)
        self.tracker = ProcessTracker(path / "process.json", lambda key, **kwargs: pytest.fail(f"{key}: {kwargs}"))
        self.listener = Listener(25565)
        self.is_mcdr = False
        self.root = root
        self.candidates: list[psutil.Process] = []
        self.outer: psutil.Process | None = psutil.Process(root.pid)
        self.observe_error: Exception | None = None

    def spawn(self) -> psutil.Process:
        assert self.root.stdin is not None
        self.root.stdin.write("spawn\n")
        self.root.stdin.flush()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for marker in Path(self.path).glob("*.ready"):
                process = psutil.Process(int(marker.stem))
                if process not in self.candidates:
                    self.candidates.append(process)
                    return process
            time.sleep(0.01)
        pytest.fail("child did not signal readiness")

    def find_untracked(self) -> tuple[list[psutil.Process], list[psutil.Process]]:
        return self.candidates, []

    def terminal_of(self, process: psutil.Process) -> tuple[psutil.Process, Adoption] | None:
        return (self.outer, Adoption("screen", owned=True)) if self.outer is not None else None

    def observe(self) -> Evidence:
        if self.observe_error is not None and self.tracker.path.exists():
            raise self.observe_error
        return super().observe()

    def _endpoint_alive(self, view: TreeView, record: ProcessRecord) -> bool:
        return record.adoption is not None and record.adoption.console is not None

    def _launch(self, result: ActionResult) -> ActionResult:
        pytest.fail("unexpected launch")

    def _type(self, view: TreeView, command: str) -> bool:
        pytest.fail("unexpected console input")

    def _end(self, targets) -> list[Exception]:
        pytest.fail("unreviewed processes must not be killed")


# Each line starts a process in the same tree. EOF releases every child even if the parent dies.
DRIVER = """
import subprocess, sys
child = 'import os, pathlib, sys; pathlib.Path(f"{os.getpid()}.ready").touch(); sys.stdin.read()'
children = []
for line in sys.stdin:
    children.append(subprocess.Popen([sys.executable, '-I', '-S', '-c', child], stdin=subprocess.PIPE))
for process in children:
    process.communicate()
"""


@pytest.fixture
def terminal(tmp_path: Path) -> Iterator[Terminal]:
    root = subprocess.Popen([sys.executable, "-I", "-S", "-c", DRIVER], cwd=tmp_path, stdin=subprocess.PIPE, text=True)
    try:
        yield Terminal(tmp_path, root)
    finally:
        try:
            root.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            root.kill()
            root.wait(timeout=5)
            raise


def test_scan_blocks_duplicate_launch_but_wait_does_not_scan(terminal: Terminal) -> None:
    candidate = terminal.spawn()
    server = make_controller(terminal)
    assert server.wait_until(StatusSnapshot.safe_to_modify, 0, 1).end is WaitEnd.REACHED
    status = server.status(scan=True)
    assert status.detail is Detail.UNTRACKED
    assert [info.pid for info in status.evidence.untracked] == [candidate.pid]
    assert server.execute(Action.START).outcome is Outcome.WRONG_STATE


def test_recover_requires_unique_candidate_or_matching_pid(terminal: Terminal) -> None:
    server = make_controller(terminal)
    assert server.recover(None).outcome is RecoverOutcome.NONE_FOUND
    first, second = terminal.spawn(), terminal.spawn()
    result = server.recover(None)
    assert result.outcome is RecoverOutcome.AMBIGUOUS
    assert {info.pid for info in result.found} == {first.pid, second.pid}
    assert server.recover(terminal.root.pid).outcome is RecoverOutcome.NOT_FOUND
    terminal.listener.owner = second.pid
    assert server.recover(first.pid).outcome is RecoverOutcome.FOREIGN_LISTENER
    assert not terminal.tracker.path.exists()
    result = server.recover(second.pid)
    assert result.ok and result.picked.pid == second.pid


def test_plain_recovery_binds_confirmation_to_identity(terminal: Terminal) -> None:
    candidate = terminal.spawn()
    server = make_controller(terminal)
    preview = server.recover(None, dry_run=True)
    assert preview.ok and preview.reviewed.identity == process_utils.identity(candidate)
    assert [(info.pid, info.origin) for info in preview.found] == [(candidate.pid, Origin.UNTRACKED)]
    assert preview.picked.origin is Origin.PICKED
    assert not terminal.tracker.path.exists()
    stale = replace(preview.reviewed, identity=(candidate.pid, "old-token"))
    assert server.recover(None, shown=stale).outcome is RecoverOutcome.GONE
    other = terminal.spawn()
    result = server.recover(other.pid, shown=preview.reviewed)
    assert result.ok and not result.console
    assert result.picked.pid == candidate.pid and result.picked.origin is Origin.ADOPTED
    assert server.recover(None).outcome is RecoverOutcome.TRACKED
    assert server.check(Action.FORCEKILL).accepted
    targets = server.forcekill_targets()
    assert targets.identities() == {process_utils.identity(candidate)}
    assert server.execute(Action.FORCEKILL, listed=frozenset()).outcome is Outcome.TARGETS_CHANGED


def test_full_upgrade_rechecks_tree_before_adopting(terminal: Terminal) -> None:
    candidate = terminal.spawn()
    server = make_controller(terminal)
    assert server.recover(None).ok
    preview = server.recover(None, dry_run=True, full=True)
    assert preview.ok and preview.terminal[0].pid == terminal.root.pid
    assert (candidate.pid, Origin.ADOPTED) in [(info.pid, info.origin) for info in preview.terminal]
    sibling = terminal.spawn()
    assert server.recover(None, full=True, shown=preview.reviewed).outcome is RecoverOutcome.CHANGED
    assert server.forcekill_targets().identities() == {process_utils.identity(candidate)}
    reviewed = server.recover(None, dry_run=True, full=True).reviewed
    result = server.recover(None, full=True, shown=reviewed)
    assert result.ok and result.console
    assert result.terminal[0].pid == terminal.root.pid
    assert {info.pid for info in result.terminal} >= {candidate.pid, sibling.pid}
    assert all(info.origin is Origin.ADOPTED for info in result.terminal)
    assert server.recover(None, full=True).outcome is RecoverOutcome.TRACKED


def test_full_recovery_requires_same_terminal_and_excludes_host(terminal: Terminal) -> None:
    terminal.spawn()
    server = make_controller(terminal)
    preview = server.recover(None, full=True, dry_run=True)
    assert preview.ok
    terminal.outer = None
    assert server.recover(None, full=True, shown=preview.reviewed).outcome is RecoverOutcome.GONE
    assert server.recover(None, full=True).outcome is RecoverOutcome.NO_TERMINAL
    terminal.outer = psutil.Process()
    assert server.recover(None, full=True).outcome is RecoverOutcome.HOST_INSIDE
    assert not terminal.tracker.path.exists()


def test_failed_observation_does_not_undo_adoption(terminal: Terminal) -> None:
    terminal.spawn()
    server = make_controller(terminal)
    terminal.observe_error = ScreenError("unavailable")
    result = server.recover(None, full=True)
    assert result.ok and result.observe_error is terminal.observe_error
    assert [info.pid for info in result.terminal] == [terminal.root.pid]
    terminal.observe_error = None
    assert server.recover(None).outcome is RecoverOutcome.TRACKED


def test_close_terminal_reports_screen_failure(terminal: Terminal, monkeypatch: pytest.MonkeyPatch) -> None:
    error = ScreenError("cannot list sessions")

    def close() -> list[Exception]:
        raise error

    monkeypatch.setattr(terminal, "close_terminal", close)
    assert make_controller(terminal).close_terminal() == [error]
