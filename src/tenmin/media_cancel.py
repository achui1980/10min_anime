"""Task-local cancellation of explicitly owned media children (GUI opt-in only)."""

from __future__ import annotations

import asyncio
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_scope: ContextVar[MediaCancellation | None] = ContextVar("media_cancellation", default=None)
TERMINATE_GRACE_SECONDS = 0.5


class _MediaTask(asyncio.Task):
    """Keep cancellation propagation from reinjecting into owned cleanup."""

    def __init__(self, coroutine: Any, scope: MediaCancellation, **kwargs: Any) -> None:
        self._media_scope = scope
        super().__init__(coroutine, **kwargs)

    def cancel(self, msg: Any = None) -> bool:
        # Task.cancel propagates to its awaited future/task. Guard at the
        # recipient, including nested tasks/gather, not just at the GUI root.
        if self in self._media_scope._delivered:
            return False
        return super().cancel(msg)


class MediaCancellation:
    """Stop notification never waits on spawn, media I/O, or child cleanup."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self._wake = threading.Event()
        self._closing = threading.Event()
        self._guard = threading.Lock()
        self._children: set[subprocess.Popen] = set()
        self._delivered: set[asyncio.Task] = set()

    def request_stop(self) -> None:
        self.cancelled.set()
        self._wake.set()

    def check(self) -> None:
        if self.cancelled.is_set():
            try:
                task = asyncio.current_task()
            except RuntimeError:  # synchronous executor thread, no event loop
                task = None
            if task is not None:
                self._delivered.add(task)
            raise asyncio.CancelledError

    def cancel_task(self, task: asyncio.Future) -> None:
        """On its loop only: don't deliver a second cancellation during cleanup."""
        if task not in self._delivered:
            task.cancel()

    def task_factory(
        self, loop: asyncio.AbstractEventLoop, coroutine: Any, **kwargs: Any
    ) -> asyncio.Task:
        return _MediaTask(coroutine, self, loop=loop, **kwargs)

    def _supervise(self) -> None:
        handled: set[subprocess.Popen] = set()
        while True:
            self._wake.wait()
            self._wake.clear()
            if self.cancelled.is_set() or self._closing.is_set():
                with self._guard:
                    children = self._children - handled
                for child in children:
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=TERMINATE_GRACE_SECONDS)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait()
                    handled.add(child)
            if self._closing.is_set():
                return

    @contextmanager
    def activate(self) -> Iterator[None]:
        token = _scope.set(self)
        supervisor = threading.Thread(target=self._supervise, name="tenmin-media-stop")
        supervisor.start()
        try:
            yield
        finally:
            # asyncio.run also waits for its executor before this scope closes.
            self._closing.set()
            self._wake.set()
            supervisor.join()
            _scope.reset(token)
            self._delivered.clear()


def checkpoint() -> None:
    scope = _scope.get()
    if scope is not None:
        scope.check()


@contextmanager
def owned_popen(*args: Any, **kwargs: Any) -> Iterator[subprocess.Popen]:
    """Register before exposing a child; unregister only after wait/pipe closure."""
    scope = _scope.get()
    if scope is None:
        with subprocess.Popen(*args, **kwargs) as child:
            yield child
        return
    with scope._guard:
        scope.check()
        child = subprocess.Popen(*args, **kwargs)
        scope._children.add(child)
        if scope.cancelled.is_set():
            scope._wake.set()
    try:
        with child:
            try:
                scope.check()
                yield child
                scope.check()
            finally:
                # Cancellation supervisor owns terminate/escalation. Callback errors
                # and other exceptions must also reap before Popen closes pipes.
                if child.poll() is None and not scope.cancelled.is_set():
                    child.kill()
                child.wait()
    finally:
        with scope._guard:
            scope._children.discard(child)
        scope.check()


def capture_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
    """Keep subprocess.run's normal CLI path and timeout/output contract."""
    if _scope.get() is None:
        return subprocess.run(*args, **kwargs)
    timeout = kwargs.pop("timeout", None)
    if kwargs.pop("capture_output", False):
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    with owned_popen(*args, **kwargs) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
        return subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)
