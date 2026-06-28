"""
macOS native app control via PyObjC Accessibility API + Quartz input events.

All PyObjC / Quartz imports live inside try/except blocks so the module
loads safely even when AX permission has not been granted yet or when running
in a non-macOS environment.
"""

import logging
import subprocess
from typing import Any, Dict, Optional

from .resilience import CircuitBreaker

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level circuit breaker
# ---------------------------------------------------------------------------

ax_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=10.0)

# ---------------------------------------------------------------------------
# Lazy import helpers
# ---------------------------------------------------------------------------

def _import_ax():
    """Return (ApplicationServices, kAXErrorSuccess) or raise ImportError."""
    try:
        import ApplicationServices  # type: ignore  # noqa: PLC0415
        return ApplicationServices
    except ImportError:
        try:
            from ApplicationServices import (  # type: ignore  # noqa: PLC0415
                AXUIElementCreateApplication,
                AXUIElementCopyAttributeValue,
                AXUIElementCopyAttributeNames,
                AXUIElementPerformAction,
                kAXErrorSuccess,
            )
            return None  # unused when individual symbols were imported
        except ImportError as exc:
            raise ImportError(
                "PyObjC ApplicationServices not available. "
                "Install with: pip install pyobjc-framework-ApplicationServices"
            ) from exc


def _import_quartz():
    """Return the Quartz module or raise ImportError."""
    try:
        import Quartz  # type: ignore  # noqa: PLC0415
        return Quartz
    except ImportError as exc:
        raise ImportError(
            "PyObjC Quartz not available. "
            "Install with: pip install pyobjc-framework-Quartz"
        ) from exc


def _import_cocoa():
    """Return the AppKit/NSApplication module or raise ImportError."""
    try:
        from AppKit import NSWorkspace, NSRunningApplication  # type: ignore  # noqa: PLC0415
        return NSWorkspace, NSRunningApplication
    except ImportError as exc:
        raise ImportError(
            "PyObjC AppKit not available. "
            "Install with: pip install pyobjc-framework-Cocoa"
        ) from exc


# ---------------------------------------------------------------------------
# AX permission check
# ---------------------------------------------------------------------------

def check_accessibility_permission() -> bool:
    """
    Return True if the current process has Accessibility API permission.

    Uses AXIsProcessTrusted() which does NOT prompt the user.
    """
    try:
        import ApplicationServices  # type: ignore  # noqa: PLC0415
        trusted = ApplicationServices.AXIsProcessTrusted()
        return bool(trusted)
    except Exception as exc:  # noqa: BLE001
        logger.debug("check_accessibility_permission: could not call AXIsProcessTrusted: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Front application
# ---------------------------------------------------------------------------

def get_front_application() -> Dict[str, Any]:
    """
    Return metadata about the frontmost running application.

    Returns
    -------
    dict with keys: pid (int), bundle_id (str), name (str).
    Returns empty values on failure.
    """
    if not ax_breaker.can_execute():
        logger.warning("get_front_application: AX circuit breaker OPEN")
        return {"pid": 0, "bundle_id": "", "name": ""}

    try:
        # lsappinfo front gives us structured output including the PID
        result = subprocess.run(
            ["lsappinfo", "front"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        pid: int = 0
        bundle_id: str = ""
        name: str = ""

        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("pid ="):
                try:
                    pid = int(line.split("=", 1)[1].strip())
                except ValueError:
                    pass
            elif line.startswith('"bundleID"'):
                # e.g. "bundleID" = "com.apple.Safari"
                parts = line.split("=", 1)
                if len(parts) == 2:
                    bundle_id = parts[1].strip().strip('"')
            elif line.startswith('"name"') or line.startswith('"ASN"'):
                parts = line.split("=", 1)
                if len(parts) == 2:
                    candidate = parts[1].strip().strip('"')
                    if candidate and not name:
                        name = candidate

        # Try to get the proper display name via NSWorkspace if PyObjC is available
        if pid:
            try:
                NSWorkspace, NSRunningApplication = _import_cocoa()
                app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                if app:
                    name = str(app.localizedName() or name)
                    bundle_id = str(app.bundleIdentifier() or bundle_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug("get_front_application: NSRunningApplication lookup failed: %s", exc)

        ax_breaker.record_success()
        return {"pid": pid, "bundle_id": bundle_id, "name": name}

    except Exception as exc:  # noqa: BLE001
        ax_breaker.record_failure()
        logger.error("get_front_application failed: %s", exc)
        return {"pid": 0, "bundle_id": "", "name": ""}


# ---------------------------------------------------------------------------
# AX tree traversal
# ---------------------------------------------------------------------------

def find_element(
    ax_element: Any,
    role: Optional[str] = None,
    title: Optional[str] = None,
    depth: int = 0,
    max_depth: int = 5,
) -> Optional[Any]:
    """
    Depth-first search through an AX element tree.

    Parameters
    ----------
    ax_element : AXUIElement root to search from
    role       : AXRole string to match (e.g. "AXButton"), or None to skip
    title      : AXTitle/AXDescription string to match, or None to skip
    depth      : current recursion depth (internal)
    max_depth  : maximum recursion depth

    Returns the first matching element, or None.
    """
    if depth > max_depth or ax_element is None:
        return None

    try:
        import ApplicationServices as AS  # type: ignore  # noqa: PLC0415

        # Check current element
        element_role: Optional[str] = None
        element_title: Optional[str] = None

        err, value = AS.AXUIElementCopyAttributeValue(ax_element, "AXRole", None)
        if err == AS.kAXErrorSuccess:
            element_role = str(value)

        err, value = AS.AXUIElementCopyAttributeValue(ax_element, "AXTitle", None)
        if err == AS.kAXErrorSuccess:
            element_title = str(value) if value else ""

        if not element_title:
            err, value = AS.AXUIElementCopyAttributeValue(ax_element, "AXDescription", None)
            if err == AS.kAXErrorSuccess:
                element_title = str(value) if value else ""

        role_match = (role is None) or (element_role == role)
        title_match = (title is None) or (element_title and title.lower() in element_title.lower())

        if role_match and title_match:
            return ax_element

        # Recurse into children
        err, children = AS.AXUIElementCopyAttributeValue(ax_element, "AXChildren", None)
        if err == AS.kAXErrorSuccess and children:
            for child in children:
                found = find_element(child, role=role, title=title, depth=depth + 1, max_depth=max_depth)
                if found is not None:
                    return found

    except Exception as exc:  # noqa: BLE001
        logger.debug("find_element: traversal error at depth %d: %s", depth, exc)

    return None


# ---------------------------------------------------------------------------
# Click via AX action
# ---------------------------------------------------------------------------

def click_element(ax_element: Any) -> bool:
    """
    Press an AX element using the AXPress action.

    Returns True on success.
    """
    if not ax_breaker.can_execute():
        logger.warning("click_element: AX circuit breaker OPEN")
        return False

    try:
        import ApplicationServices as AS  # type: ignore  # noqa: PLC0415

        err = AS.AXUIElementPerformAction(ax_element, "AXPress")
        if err == AS.kAXErrorSuccess:
            ax_breaker.record_success()
            return True
        logger.warning("click_element: AXPress returned error code %d", err)
        ax_breaker.record_failure()
        return False

    except Exception as exc:  # noqa: BLE001
        ax_breaker.record_failure()
        logger.error("click_element failed: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Keyboard input via Quartz
# ---------------------------------------------------------------------------

def type_text(text: str) -> bool:
    """
    Type *text* using Quartz keyboard events (one event per character).

    This does not depend on AX permission — it uses CGEventPost which
    requires only normal user-level access.
    """
    try:
        Quartz = _import_quartz()

        for char in text:
            # Key-down
            event_down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
            Quartz.CGEventKeyboardSetUnicodeString(event_down, len(char), char)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event_down)

            # Key-up
            event_up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
            Quartz.CGEventKeyboardSetUnicodeString(event_up, len(char), char)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event_up)

        logger.debug("type_text: typed %d character(s)", len(text))
        return True

    except ImportError:
        logger.error("type_text: Quartz not available")
        return False
    except Exception as exc:  # noqa: BLE001
        logger.error("type_text failed: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Mouse events via Quartz
# ---------------------------------------------------------------------------

def move_mouse(x: int, y: int) -> bool:
    """Move the mouse cursor to screen coordinates (*x*, *y*)."""
    try:
        Quartz = _import_quartz()

        event = Quartz.CGEventCreateMouseEvent(
            None,
            Quartz.kCGEventMouseMoved,
            Quartz.CGPoint(x, y),
            Quartz.kCGMouseButtonLeft,
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        logger.debug("move_mouse: moved to (%d, %d)", x, y)
        return True

    except ImportError:
        logger.error("move_mouse: Quartz not available")
        return False
    except Exception as exc:  # noqa: BLE001
        logger.error("move_mouse failed: %s", exc)
        return False


def click_at(x: int, y: int) -> bool:
    """
    Perform a left-click at screen coordinates (*x*, *y*).

    Posts mouse-down followed immediately by mouse-up.
    """
    try:
        Quartz = _import_quartz()

        pos = Quartz.CGPoint(x, y)
        btn = Quartz.kCGMouseButtonLeft

        down = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, pos, btn)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)

        up = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, pos, btn)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)

        logger.debug("click_at: clicked (%d, %d)", x, y)
        return True

    except ImportError:
        logger.error("click_at: Quartz not available")
        return False
    except Exception as exc:  # noqa: BLE001
        logger.error("click_at failed: %s", exc)
        return False
