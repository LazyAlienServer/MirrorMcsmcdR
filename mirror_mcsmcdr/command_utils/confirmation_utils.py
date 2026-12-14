from threading import Lock, Timer
from typing import Callable, Dict, Optional

from mcdreforged.api.all import CommandSource


class ConfirmationTask:
    """A command waiting for its operator to confirm it."""

    def __init__(self, action: str, source: CommandSource, callback: Callable[[], object]) -> None:
        self.action = action
        self.source = source
        self.callback = callback
        self.timer: Optional[Timer] = None

    def cancel(self) -> None:
        if self.timer is not None:
            self.timer.cancel()

    def execute(self) -> None:
        self.callback()


class ConfirmationManager:
    """Holds at most one pending confirmation per operator."""

    def __init__(self, on_timeout: Callable[[ConfirmationTask], None]) -> None:
        """:param on_timeout: Called from the timer thread with a task that expired."""
        self.on_timeout = on_timeout
        self.tasks: Dict[str, ConfirmationTask] = {}
        self._lock = Lock()

    def request(self, operator: str, action: str, source: CommandSource, callback: Callable[[], object], timeout: float) -> None:
        """
        Park ``callback`` until ``operator`` confirms it.

        :param timeout: Seconds until the task expires.
        """
        task = ConfirmationTask(action, source, callback)
        task.timer = Timer(timeout, self._timeout, args=(operator, task))
        with self._lock:
            previous = self.tasks.get(operator)
            if previous is not None:
                previous.cancel()
            self.tasks[operator] = task
            task.timer.start()

    def _timeout(self, operator: str, task: ConfirmationTask) -> None:
        with self._lock:
            if self.tasks.get(operator) is not task:
                return
            del self.tasks[operator]
        self.on_timeout(task)

    def cancel(self, operator: str) -> Optional[ConfirmationTask]:
        """
        Drop the pending task of ``operator`` without running it.

        :return: The dropped task; None if there was none.
        """
        with self._lock:
            task = self.tasks.pop(operator, None)
        if task is not None:
            task.cancel()
        return task

    def confirm(self, operator: str) -> Optional[ConfirmationTask]:
        """
        Run the pending task of ``operator`` and drop it.

        :return: The task that ran; None if there was none.
        """
        task = self.cancel(operator)
        if task is not None:
            task.execute()
        return task

    def has(self, operator: str) -> bool:
        with self._lock:
            return operator in self.tasks

    def has_any(self) -> bool:
        with self._lock:
            return bool(self.tasks)

    def clear(self) -> None:
        with self._lock:
            for task in self.tasks.values():
                task.cancel()
            self.tasks.clear()
