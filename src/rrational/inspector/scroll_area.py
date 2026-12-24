"""Vertical scroll areas for tall panels.

Without one, a panel's minimum height becomes the minimum height of the whole
main window, and the status bar ends up below the edge of a laptop screen.
"""

from __future__ import annotations

from qtpy.QtCore import QEvent, QObject, Qt
from qtpy.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QScrollArea,
    QWidget,
)


class _WheelGuard(QObject):
    """Keeps the mouse wheel from changing a value while the page scrolls.

    Qt changes a combo box or spin box when the wheel turns above it. Inside a
    scroll area that silently alters analysis settings, so the event is left to
    the scroll area instead.
    """

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt convention
        if event.type() == QEvent.Wheel:
            event.ignore()
            return True
        return False


def guard_wheel(content: QWidget) -> None:
    """Stop the wheel from changing any combo box or spin box in ``content``."""
    guard = _WheelGuard(content)
    for kind in (QComboBox, QAbstractSpinBox):
        for field in content.findChildren(kind):
            field.installEventFilter(guard)


def scrollable(content: QWidget, parent: QWidget | None = None) -> QScrollArea:
    """Wrap ``content`` in a frameless scroll area that follows its width."""
    area = QScrollArea(parent)
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    area.setWidget(content)
    return area
