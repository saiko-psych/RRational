"""Dialog that asks for the labels of a BIDS or PRISM export."""

from __future__ import annotations

from qtpy.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)


def default_task(section: str) -> str:
    """Task label for a section: its name, or "rest" for a whole recording."""
    label = "".join(c for c in section if c.isascii() and c.isalnum())
    return label if label and section != "recording" else "rest"


class ExportLabelsDialog(QDialog):
    """Participant, session, task and what else the export needs.

    ``sections`` offers a choice of section (PRISM), ``ask_personal`` the box
    for the recording date and names (BIDS).
    """

    def __init__(
        self,
        title: str,
        participant_id: str,
        parent: QWidget | None = None,
        *,
        sections: list[str] | None = None,
        ask_personal: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        self._section = QComboBox()
        self._participant = QLineEdit(participant_id)
        self._session = QLineEdit()
        self._session.setPlaceholderText("optional")
        self._task = QLineEdit("rest")
        if sections:
            self._section.addItems(sections)
            form.addRow("Section:", self._section)
            self._section.currentTextChanged.connect(
                lambda name: self._task.setText(default_task(name))
            )
            self._task.setText(default_task(sections[0]))
        form.addRow("Participant (sub-):", self._participant)
        form.addRow("Session (ses-):", self._session)
        form.addRow("Task (task-):", self._task)

        self._personal = QCheckBox("Include recording date, experimenter and notes")
        self._personal.setToolTip("Leave this off for data you share with others.")
        if ask_personal:
            form.addRow(self._personal)

        self._hint = QLabel("Labels may only contain the letters a-z and digits.")
        layout.addWidget(self._hint)
        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        layout.addWidget(self._buttons)
        for field in (self._participant, self._session, self._task):
            field.textChanged.connect(self._check)
        self._check()

    def _check(self) -> None:
        def ok(text: str) -> bool:
            return text.isascii() and text.isalnum()

        valid = (
            ok(self.participant_id())
            and ok(self.task())
            and (self.session() is None or ok(self.session()))
        )
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(valid)

    def participant_id(self) -> str:
        return self._participant.text().strip()

    def session(self) -> str | None:
        return self._session.text().strip() or None

    def task(self) -> str:
        return self._task.text().strip()

    def section(self) -> str | None:
        return self._section.currentText() or None

    def include_personal(self) -> bool:
        return self._personal.isChecked()
