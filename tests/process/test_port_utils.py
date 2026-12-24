from collections.abc import Callable

import psutil


def test_listener_ownership_ends_with_process(listening_child: tuple, wait_until: Callable) -> None:
    child, listener = listening_child
    process = psutil.Process(child.pid)
    assert child.pid in listener.owners()
    assert listener.listened_by([process])
    assert not listener.listened_by([psutil.Process()])
    child.stdin.close()
    child.wait(timeout=5)
    wait_until(lambda: child.pid not in listener.owners())
    assert not listener.listened_by([process])
