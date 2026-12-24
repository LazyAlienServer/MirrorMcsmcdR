import threading

import pytest

from mirror_mcsmcdr.command_utils.confirmation_utils import ConfirmationManager

SHORT = 0.05
LONG = 30
# The manager only stores the source for the caller; it never calls it.
SOURCE = object()


class Recorder:
    def __init__(self) -> None:
        self.calls: list[object] = []
        self.event = threading.Event()

    def __call__(self, *args: object) -> None:
        self.calls.append(args[0] if args else None)
        self.event.set()


@pytest.fixture
def timeouts():
    return Recorder()


@pytest.fixture
def manager(timeouts):
    manager = ConfirmationManager(timeouts)
    yield manager
    manager.clear()


def request(manager: ConfirmationManager, operator: str, timeout: float, action: str = "stop") -> Recorder:
    callback = Recorder()
    manager.request(operator, action, SOURCE, callback, timeout)
    return callback


def pending(manager: ConfirmationManager, operator: str):
    return manager.tasks[operator]


def test_confirm_runs_pending_callback_once(manager, timeouts):
    callback = request(manager, "alice", LONG)
    assert callback.calls == []
    task = manager.confirm("alice")
    assert task is not None and task.action == "stop" and task.source is SOURCE
    assert len(callback.calls) == 1
    assert not manager.has("alice")
    assert manager.confirm("alice") is None
    assert len(callback.calls) == 1


def test_confirm_unknown_operator_returns_none(manager):
    request(manager, "alice", LONG)
    assert manager.confirm("bob") is None
    assert manager.has("alice")


def test_cancel_drops_task_and_stops_its_timer(manager, timeouts):
    callback = request(manager, "alice", SHORT)
    task = pending(manager, "alice")
    assert manager.cancel("alice") is task
    task.timer.join(LONG)
    assert not task.timer.is_alive()
    assert not manager.has("alice")
    assert callback.calls == [] and timeouts.calls == []


def test_expiry_calls_on_timeout_once_and_drops_task(manager, timeouts):
    callback = request(manager, "alice", SHORT)
    task = pending(manager, "alice")
    assert timeouts.event.wait(LONG)
    task.timer.join(LONG)
    assert timeouts.calls == [task]
    assert not manager.has("alice")
    assert callback.calls == []


# fd1ea11: an expiry clears only the task that expired, not a newer one of the same operator.
def test_newer_request_survives_old_timer(manager, timeouts):
    request(manager, "alice", SHORT, action="stop")
    old = pending(manager, "alice")
    callback = request(manager, "alice", LONG, action="kill")
    new = pending(manager, "alice")
    old.timer.join(LONG)
    assert timeouts.calls == [] and manager.has("alice")
    # An old timer that had already fired before the replacement runs its function late.
    old.timer.function(*old.timer.args)
    assert timeouts.calls == []
    assert pending(manager, "alice") is new
    assert manager.confirm("alice") is new
    assert len(callback.calls) == 1


def test_operators_are_independent(manager, timeouts):
    alice = request(manager, "alice", SHORT)
    alice_task = pending(manager, "alice")
    bob = request(manager, "bob", LONG)
    assert timeouts.event.wait(LONG)
    alice_task.timer.join(LONG)
    assert timeouts.calls == [alice_task]
    assert manager.has("bob") and not manager.has("alice")
    manager.confirm("bob")
    assert len(bob.calls) == 1 and alice.calls == []


def test_clear_cancels_everything(manager, timeouts):
    callbacks = [request(manager, operator, SHORT) for operator in ("alice", "bob")]
    tasks = [pending(manager, operator) for operator in ("alice", "bob")]
    manager.clear()
    for task in tasks:
        task.timer.join(LONG)
    assert not manager.has_any()
    assert timeouts.calls == []
    assert all(callback.calls == [] for callback in callbacks)
