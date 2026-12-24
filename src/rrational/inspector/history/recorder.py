"""Append-only ledger of recorded :class:`Action` instances."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from rrational.inspector.history.actions import Action


class HistoryRecorder:
    """Append-only log of user actions on the inspector.

    Held as ``MainWindow.history``. Components push via
    ``self._main_window.history.record(action)``. A future "Undo via
    history" feature could replay or invert from the same log, mirroring
    MNELAB's history list which is rendered to a Python script on
    application close.
    """

    def __init__(self) -> None:
        self._actions: list[Action] = []
        # Called after every change so a view of the log can stay current.
        self.on_change: Callable[[], None] | None = None

    def record(self, action: Action) -> None:
        """Append ``action`` to the log. No-op when ``action`` is None."""
        if action is None:
            return
        self._actions.append(action)
        if self.on_change is not None:
            self.on_change()

    def clear(self) -> None:
        """Drop every recorded action — used when the workspace resets."""
        self._actions.clear()
        if self.on_change is not None:
            self.on_change()

    def __len__(self) -> int:
        return len(self._actions)

    def __iter__(self) -> Iterator[Action]:
        return iter(self._actions)
