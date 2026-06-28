"""
Titan dashboard window (PyQt6).

Shows live action log, circuit-breaker state, and cache statistics.
Auto-refreshes every 2 seconds by polling TitanMemory and the module-level
singletons in orchestrator / web_controller / native_controller.
"""

import logging
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Palette (matches Spotlight)
# ---------------------------------------------------------------------------

_BG_DARK = "#0a0a0f"
_BG_PANEL = "#12121a"
_PURPLE_ACCENT = "#7c5cfc"
_TEXT_PRIMARY = "#e8e8f0"
_TEXT_MUTED = "#6b6b80"
_BORDER = "#2a2a3a"
_GREEN = "#50fa7b"
_RED = "#ff5555"
_YELLOW = "#f1fa8c"

_STYLESHEET = f"""
QMainWindow, QWidget {{
    background-color: {_BG_DARK};
    color: {_TEXT_PRIMARY};
    font-family: "SF Pro Display", "Helvetica Neue", Arial, sans-serif;
}}

QLabel.section-title {{
    font-size: 11px;
    font-weight: bold;
    color: {_PURPLE_ACCENT};
    letter-spacing: 1px;
    text-transform: uppercase;
}}

QListWidget#actionLog {{
    background-color: {_BG_PANEL};
    border: 1px solid {_BORDER};
    border-radius: 8px;
    padding: 4px;
    font-size: 12px;
    color: {_TEXT_PRIMARY};
    outline: 0;
}}

QListWidget#actionLog::item {{
    padding: 6px 10px;
    border-bottom: 1px solid {_BORDER};
}}

QFrame#statsPanel {{
    background-color: {_BG_PANEL};
    border: 1px solid {_BORDER};
    border-radius: 8px;
}}

QLabel.stat-value {{
    font-size: 20px;
    font-weight: bold;
    color: {_PURPLE_ACCENT};
}}

QLabel.stat-label {{
    font-size: 11px;
    color: {_TEXT_MUTED};
}}

QLabel.cb-open {{
    color: {_RED};
    font-weight: bold;
}}

QLabel.cb-closed {{
    color: {_GREEN};
    font-weight: bold;
}}

QLabel.cb-half {{
    color: {_YELLOW};
    font-weight: bold;
}}
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _cb_state_label(state: str) -> str:
    """Return an HTML-coloured state badge."""
    colours = {
        "CLOSED": _GREEN,
        "OPEN": _RED,
        "HALF_OPEN": _YELLOW,
    }
    colour = colours.get(state.upper(), _TEXT_MUTED)
    return f'<span style="color:{colour}; font-weight:bold">{state}</span>'


def _format_action_row(action: Dict[str, Any]) -> str:
    ts = (action.get("timestamp") or "")[:19].replace("T", " ")
    icon = "✓" if action.get("success") else "✗"
    colour = _GREEN if action.get("success") else _RED
    goal = (action.get("user_input") or "")[:60]
    steps = action.get("steps_executed", 0)
    ms = action.get("duration_ms", 0)
    return (
        f'<span style="color:{colour}">{icon}</span> '
        f'<span style="color:{_TEXT_MUTED}">{ts}</span>  '
        f'<b>{goal}</b>  '
        f'<span style="color:{_TEXT_MUTED}">[{steps} steps · {ms}ms]</span>'
    )


# ---------------------------------------------------------------------------
# Dashboard window
# ---------------------------------------------------------------------------

class DashboardWindow(QMainWindow):
    """
    Agent status dashboard.

    Layout
    ------
    Left (70%): scrollable action log (newest at top)
    Right (30%): stats panel — cache hits/misses, circuit-breaker states
    """

    _REFRESH_MS = 2000  # auto-refresh interval

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TITAN Dashboard")
        self.resize(900, 560)
        self.setStyleSheet(_STYLESHEET)

        self._build_ui()
        self._start_refresh_timer()
        self._refresh()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # ---- Left: action log ----
        left = QVBoxLayout()
        left.setSpacing(8)

        log_title = QLabel("RECENT ACTIONS")
        log_title.setProperty("class", "section-title")
        log_title.setStyleSheet(
            f"font-size: 11px; font-weight: bold; color: {_PURPLE_ACCENT}; letter-spacing: 1px;"
        )
        left.addWidget(log_title)

        self._action_log = QListWidget()
        self._action_log.setObjectName("actionLog")
        self._action_log.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.addWidget(self._action_log)

        left_widget = QWidget()
        left_widget.setLayout(left)

        # ---- Right: stats ----
        right = QVBoxLayout()
        right.setSpacing(12)

        stats_title = QLabel("STATISTICS")
        stats_title.setStyleSheet(
            f"font-size: 11px; font-weight: bold; color: {_PURPLE_ACCENT}; letter-spacing: 1px;"
        )
        right.addWidget(stats_title)

        stats_frame = QFrame()
        stats_frame.setObjectName("statsPanel")
        stats_layout = QGridLayout(stats_frame)
        stats_layout.setContentsMargins(12, 12, 12, 12)
        stats_layout.setSpacing(8)

        # Cache stats
        self._label_hits = self._make_stat_value("—")
        self._label_misses = self._make_stat_value("—")
        self._label_size = self._make_stat_value("—")

        stats_layout.addWidget(self._label_hits, 0, 0)
        stats_layout.addWidget(QLabel("Cache Hits"), 1, 0)
        stats_layout.addWidget(self._label_misses, 0, 1)
        stats_layout.addWidget(QLabel("Cache Misses"), 1, 1)
        stats_layout.addWidget(self._label_size, 0, 2)
        stats_layout.addWidget(QLabel("Cache Size"), 1, 2)

        for col in range(3):
            lbl = stats_layout.itemAtPosition(1, col).widget()
            lbl.setStyleSheet(f"font-size: 11px; color: {_TEXT_MUTED};")

        # Divider
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"color: {_BORDER};")
        stats_layout.addWidget(divider, 2, 0, 1, 3)

        # Circuit breaker states
        cb_header = QLabel("Circuit Breakers")
        cb_header.setStyleSheet(
            f"font-size: 11px; font-weight: bold; color: {_PURPLE_ACCENT};"
        )
        stats_layout.addWidget(cb_header, 3, 0, 1, 3)

        self._cb_ollama = QLabel("—")
        self._cb_safari = QLabel("—")
        self._cb_ax = QLabel("—")

        for row, (name_lbl, val_lbl) in enumerate(
            [("Ollama", self._cb_ollama), ("Safari", self._cb_safari), ("AX API", self._cb_ax)],
            start=4,
        ):
            name = QLabel(name_lbl)
            name.setStyleSheet(f"font-size: 12px; color: {_TEXT_MUTED};")
            stats_layout.addWidget(name, row, 0)
            stats_layout.addWidget(val_lbl, row, 1, 1, 2)

        right.addWidget(stats_frame)
        right.addStretch()

        right_widget = QWidget()
        right_widget.setLayout(right)
        right_widget.setFixedWidth(260)

        root.addWidget(left_widget, stretch=7)
        root.addWidget(right_widget, stretch=3)

    @staticmethod
    def _make_stat_value(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"font-size: 20px; font-weight: bold; color: {_PURPLE_ACCENT};"
        )
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return lbl

    # ------------------------------------------------------------------
    # Refresh timer
    # ------------------------------------------------------------------

    def _start_refresh_timer(self) -> None:
        self._timer = QTimer(self)
        self._timer.setInterval(self._REFRESH_MS)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()

    def _refresh(self) -> None:
        self._refresh_action_log()
        self._refresh_stats()

    # ------------------------------------------------------------------
    # Action log
    # ------------------------------------------------------------------

    def _refresh_action_log(self) -> None:
        try:
            from titan.memory import TitanMemory  # type: ignore  # noqa: PLC0415

            mem = TitanMemory()
            actions: List[Dict[str, Any]] = mem.get_recent_actions(limit=50)
        except Exception as exc:  # noqa: BLE001
            logger.debug("DashboardWindow: could not load actions: %s", exc)
            return

        self._action_log.clear()
        for action in actions:
            item = QListWidgetItem()
            item.setText("")  # text handled by HTML label below
            self._action_log.addItem(item)

            label = QLabel(_format_action_row(action))
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setStyleSheet(f"background: transparent; padding: 2px; color: {_TEXT_PRIMARY};")
            self._action_log.setItemWidget(item, label)
            item.setSizeHint(label.sizeHint())

    # ------------------------------------------------------------------
    # Stats panel
    # ------------------------------------------------------------------

    def _refresh_stats(self) -> None:
        try:
            from titan.orchestrator import action_cache, ollama_breaker  # type: ignore  # noqa: PLC0415
            self._label_hits.setText(str(action_cache.hits))
            self._label_misses.setText(str(action_cache.misses))
            self._label_size.setText(str(action_cache.size))
            self._cb_ollama.setText(ollama_breaker.state)
            self._cb_ollama.setStyleSheet(self._cb_colour(ollama_breaker.state))
        except Exception as exc:  # noqa: BLE001
            logger.debug("DashboardWindow: orchestrator stats unavailable: %s", exc)

        try:
            from titan.web_controller import safari_breaker  # type: ignore  # noqa: PLC0415
            self._cb_safari.setText(safari_breaker.state)
            self._cb_safari.setStyleSheet(self._cb_colour(safari_breaker.state))
        except Exception as exc:  # noqa: BLE001
            logger.debug("DashboardWindow: safari_breaker unavailable: %s", exc)

        try:
            from titan.native_controller import ax_breaker  # type: ignore  # noqa: PLC0415
            self._cb_ax.setText(ax_breaker.state)
            self._cb_ax.setStyleSheet(self._cb_colour(ax_breaker.state))
        except Exception as exc:  # noqa: BLE001
            logger.debug("DashboardWindow: ax_breaker unavailable: %s", exc)

    @staticmethod
    def _cb_colour(state: str) -> str:
        colour_map = {
            "CLOSED": _GREEN,
            "OPEN": _RED,
            "HALF_OPEN": _YELLOW,
        }
        colour = colour_map.get(state.upper(), _TEXT_MUTED)
        return (
            f"font-size: 13px; font-weight: bold; color: {colour}; background: transparent;"
        )
