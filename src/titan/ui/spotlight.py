"""
Titan Spotlight-style command bar (PyQt6).

A frameless, always-on-top window that accepts natural-language commands and
dispatches them to the orchestrator on a background QThread so the UI stays
responsive.
"""

import logging
from typing import Dict, List, Optional

from PyQt6.QtCore import (
    Qt,
    QThread,
    pyqtSignal,
)
from PyQt6.QtGui import QFont, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------

_BG_DARK = "#0a0a0f"
_BG_PANEL = "#12121a"
_PURPLE_ACCENT = "#7c5cfc"
_TEXT_PRIMARY = "#e8e8f0"
_TEXT_MUTED = "#6b6b80"
_BORDER = "#2a2a3a"

_STYLESHEET = f"""
QWidget {{
    background-color: {_BG_DARK};
    color: {_TEXT_PRIMARY};
    font-family: "SF Pro Display", "Helvetica Neue", Arial, sans-serif;
}}

QLineEdit#commandInput {{
    background-color: {_BG_PANEL};
    border: 2px solid {_PURPLE_ACCENT};
    border-radius: 10px;
    padding: 12px 16px;
    font-size: 16px;
    color: {_TEXT_PRIMARY};
    selection-background-color: {_PURPLE_ACCENT};
}}

QLineEdit#commandInput:focus {{
    border-color: {_PURPLE_ACCENT};
}}

QListWidget#historyList {{
    background-color: {_BG_PANEL};
    border: 1px solid {_BORDER};
    border-radius: 8px;
    padding: 4px;
    color: {_TEXT_MUTED};
    font-size: 13px;
    outline: 0;
}}

QListWidget#historyList::item {{
    padding: 6px 12px;
    border-radius: 5px;
}}

QListWidget#historyList::item:hover {{
    background-color: #1e1e2e;
    color: {_TEXT_PRIMARY};
}}

QListWidget#historyList::item:selected {{
    background-color: {_PURPLE_ACCENT};
    color: {_TEXT_PRIMARY};
}}

QLabel#statusBar {{
    background-color: {_BG_PANEL};
    border: 1px solid {_BORDER};
    border-radius: 6px;
    padding: 6px 12px;
    font-size: 12px;
    color: {_TEXT_MUTED};
}}
"""


# ---------------------------------------------------------------------------
# Background worker thread
# ---------------------------------------------------------------------------

class TitanWorker(QThread):
    """
    Runs orchestrator.run_command() off the main thread.

    Signals
    -------
    step_update(str)  — emitted for each completed step with a status message
    finished(dict)    — emitted when run_command returns, payload is the result dict
    error(str)        — emitted if an unexpected exception escapes run_command
    """

    step_update = pyqtSignal(str)
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, user_input: str, parent: Optional[QThread] = None) -> None:
        super().__init__(parent)
        self._user_input = user_input

    def run(self) -> None:
        try:
            from titan import orchestrator  # type: ignore  # noqa: PLC0415

            def _on_step(step_id: str, success: bool, message: str) -> None:
                icon = "✓" if success else "✗"
                self.step_update.emit(f"{icon} [{step_id}] {message}")

            result = orchestrator.run_command(self._user_input, on_step_complete=_on_step)
            self.finished.emit(result)
        except Exception as exc:  # noqa: BLE001
            logger.error("TitanWorker: unexpected error: %s", exc)
            self.error.emit(str(exc))


# ---------------------------------------------------------------------------
# Spotlight window
# ---------------------------------------------------------------------------

class SpotlightWindow(QWidget):
    """
    Frameless always-on-top command bar.

    Layout (top → bottom):
        • QLineEdit  — command input
        • QListWidget — last-5-commands history
        • QLabel     — status bar
    """

    # Maximum history entries shown
    _MAX_HISTORY = 5

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history: List[str] = []
        self._worker: Optional[TitanWorker] = None

        self._setup_window()
        self._build_ui()
        self._connect_signals()
        self._try_register_hotkey()

    # ------------------------------------------------------------------
    # Window setup
    # ------------------------------------------------------------------

    def _setup_window(self) -> None:
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setStyleSheet(_STYLESHEET)
        self.setFixedWidth(620)
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            self.move(400, 200)
            return
        geo = screen.availableGeometry()
        self.move(
            geo.center().x() - self.width() // 2,
            geo.top() + int(geo.height() * 0.25),
        )

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(8)

        # --- Command input ---
        self._input = QLineEdit()
        self._input.setObjectName("commandInput")
        self._input.setPlaceholderText("Ask TITAN anything…")
        self._input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._input.setFixedHeight(50)
        root.addWidget(self._input)

        # --- History list ---
        self._history_list = QListWidget()
        self._history_list.setObjectName("historyList")
        self._history_list.setMaximumHeight(140)
        self._history_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self._history_list)

        # --- Status bar ---
        self._status = QLabel("Idle")
        self._status.setObjectName("statusBar")
        self._status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self._status)

        self.adjustSize()

    def _connect_signals(self) -> None:
        self._input.returnPressed.connect(self._on_submit)
        self._history_list.itemClicked.connect(self._on_history_click)

        # Escape closes the window
        close_shortcut = QShortcut(QKeySequence("Escape"), self)
        close_shortcut.activated.connect(self.hide)

    # ------------------------------------------------------------------
    # Hotkey registration
    # ------------------------------------------------------------------

    def _try_register_hotkey(self) -> None:
        """
        Try to register a global hotkey (⌘+Space analog) via the `keyboard`
        library.  Failure is non-fatal — the window can still be shown
        programmatically or via the menu-bar icon.
        """
        try:
            import keyboard  # type: ignore  # noqa: PLC0415

            keyboard.add_hotkey("ctrl+space", self._toggle_visibility)
            logger.info("SpotlightWindow: global hotkey Ctrl+Space registered")
        except Exception as exc:  # noqa: BLE001
            logger.warning("SpotlightWindow: could not register global hotkey: %s", exc)

    def _toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
            self._input.setFocus()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_submit(self) -> None:
        text = self._input.text().strip()
        if not text:
            return

        # Prevent concurrent submissions
        if self._worker and self._worker.isRunning():
            self._set_status("Still working on previous command…", color=_TEXT_MUTED)
            return

        self._add_to_history(text)
        self._input.clear()
        self._set_status("Planning…", color=_PURPLE_ACCENT)

        self._worker = TitanWorker(text, parent=self)
        self._worker.step_update.connect(self._on_step_update)
        self._worker.finished.connect(self._on_finished)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _on_history_click(self, item: QListWidgetItem) -> None:
        self._input.setText(item.text())
        self._input.setFocus()

    def _on_step_update(self, message: str) -> None:
        self._set_status(f"Executing: {message}", color=_TEXT_PRIMARY)

    def _on_finished(self, result: Dict) -> None:
        if result.get("success"):
            msg = f"Done — {result.get('result', 'Completed')}"
            color = "#50fa7b"  # green
        else:
            errors = result.get("errors", [])
            msg = f"Partial — {errors[0] if errors else 'Some steps failed'}"
            color = "#ff5555"  # red

        steps_done = result.get("steps_completed", 0)
        total = result.get("total_steps", 0)
        hits = result.get("cache_hits", 0)
        ms = result.get("duration_ms", 0)
        detail = f"{steps_done}/{total} steps · {hits} cache hits · {ms}ms"
        self._set_status(f"{msg}  [{detail}]", color=color)

    def _on_error(self, error_msg: str) -> None:
        self._set_status(f"Error: {error_msg}", color="#ff5555")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _add_to_history(self, text: str) -> None:
        if text in self._history:
            self._history.remove(text)
        self._history.insert(0, text)
        self._history = self._history[: self._MAX_HISTORY]
        self._refresh_history_list()

    def _refresh_history_list(self) -> None:
        self._history_list.clear()
        for entry in self._history:
            self._history_list.addItem(entry)

    def _set_status(self, message: str, color: str = _TEXT_MUTED) -> None:
        self._status.setText(message)
        self._status.setStyleSheet(
            f"QLabel#statusBar {{ color: {color}; background-color: {_BG_PANEL}; "
            f"border: 1px solid {_BORDER}; border-radius: 6px; "
            f"padding: 6px 12px; font-size: 12px; }}"
        )

    # ------------------------------------------------------------------
    # Qt overrides
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._input.setFocus()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        """Allow dragging the frameless window."""
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if event.buttons() == Qt.MouseButton.LeftButton and hasattr(self, "_drag_pos"):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
