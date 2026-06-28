"""
Titan agent — entry point.

Usage
-----
    python -m titan.main              # show Spotlight bar only
    python -m titan.main --dashboard  # show Spotlight bar + dashboard
"""

import argparse
import logging
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Logging setup (must happen before any titan imports so module loggers attach)
# ---------------------------------------------------------------------------

def _setup_logging() -> None:
    log_dir = Path("~/.titan/logs").expanduser()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "titan.log"

    fmt = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"
    handlers = [
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(str(log_file), encoding="utf-8"),
    ]

    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=handlers,
    )


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pre-flight checks
# ---------------------------------------------------------------------------

def _check_ollama() -> bool:
    """Return True if Ollama is reachable, False otherwise."""
    try:
        import requests  # type: ignore  # noqa: PLC0415

        resp = requests.get("http://localhost:11434", timeout=3)
        return resp.status_code in (200, 404)  # 404 = running but no root handler
    except Exception:  # noqa: BLE001
        return False


def _check_ax_permission() -> bool:
    """Return True if the process has Accessibility API permission."""
    try:
        from titan.native_controller import check_accessibility_permission  # type: ignore  # noqa: PLC0415

        return check_accessibility_permission()
    except Exception:  # noqa: BLE001
        return False


def _print_ollama_instructions() -> None:
    print()
    print("=" * 60)
    print("  TITAN: Ollama is not running.")
    print()
    print("  To start Ollama:")
    print("    brew install ollama        # install once")
    print("    ollama serve               # start the server")
    print()
    print("  Required models:")
    print("    ollama pull qwen3          # planning / intent parsing")
    print("    ollama pull qwen2.5-vl    # screen validation")
    print("=" * 60)
    print()


def _print_ax_warning() -> None:
    print()
    print("=" * 60)
    print("  TITAN: Accessibility permission not granted.")
    print()
    print("  Native app control (click, type) will not work until you")
    print("  grant permission:")
    print()
    print("  System Settings → Privacy & Security → Accessibility")
    print("  → enable your terminal / Python runtime.")
    print()
    print("  (Web automation via Safari will still work.)")
    print("=" * 60)
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    _setup_logging()
    logger.info("TITAN starting")

    parser = argparse.ArgumentParser(description="TITAN macOS automation agent")
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="Also open the live dashboard window",
    )
    args = parser.parse_args()

    # --- Ollama health check (blocking — required) ---
    if not _check_ollama():
        _print_ollama_instructions()
        return 1

    logger.info("Ollama reachable at http://localhost:11434")

    # --- AX permission (warn but continue) ---
    if not _check_ax_permission():
        _print_ax_warning()
        logger.warning("Accessibility permission not granted — native control disabled")
    else:
        logger.info("Accessibility permission granted")

    # --- PyQt6 application ---
    try:
        from PyQt6.QtWidgets import QApplication  # type: ignore  # noqa: PLC0415
    except ImportError:
        logger.error("PyQt6 not installed. Run: pip install PyQt6")
        print("ERROR: PyQt6 not installed. Run:  pip install PyQt6")
        return 1

    app = QApplication(sys.argv)
    app.setApplicationName("TITAN")
    app.setOrganizationName("TitanProject")

    # On macOS, prevent the app from showing in the Dock as a standalone window
    # when launched without a menu bar (optional — comment out for regular launch)
    try:
        from AppKit import NSApp, NSApplicationActivationPolicyAccessory  # type: ignore  # noqa: PLC0415
        NSApp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    except Exception:  # noqa: BLE001
        pass  # non-fatal; happens outside macOS or without PyObjC

    # --- Spotlight window (always shown) ---
    try:
        from titan.ui.spotlight import SpotlightWindow  # type: ignore  # noqa: PLC0415
    except Exception as exc:
        logger.error("Could not load SpotlightWindow: %s", exc)
        print(f"ERROR: Could not load UI: {exc}")
        return 1

    spotlight = SpotlightWindow()
    spotlight.show()

    # --- Dashboard (optional) ---
    dashboard = None
    if args.dashboard:
        try:
            from titan.ui.dashboard import DashboardWindow  # type: ignore  # noqa: PLC0415

            dashboard = DashboardWindow()
            dashboard.show()
        except Exception as exc:
            logger.warning("Could not open dashboard: %s", exc)

    logger.info("TITAN UI ready — entering event loop")
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
