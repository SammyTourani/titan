"""
Safari / web-page automation.

Primary path: AppleScript + JavaScript (osascript).
Secondary path: same, with retry.

All functions are guarded by a module-level CircuitBreaker.
"""

import logging
import subprocess
import time
from typing import Optional

from .resilience import CircuitBreaker

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level circuit breaker
# ---------------------------------------------------------------------------

safari_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=10.0)

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _escape_for_applescript(text: str) -> str:
    """
    Escape a Python string so it can be safely embedded inside an
    AppleScript double-quoted string literal.

    Backslashes and double-quotes are the only characters that need escaping
    inside an AppleScript string.
    """
    text = text.replace("\\", "\\\\")
    text = text.replace('"', '\\"')
    return text


def _run_osascript(script: str, timeout: int = 15) -> str:
    """
    Run *script* via ``osascript -e`` and return stdout.

    Raises subprocess.CalledProcessError on non-zero exit.
    """
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip()
        raise RuntimeError(f"osascript error (rc={result.returncode}): {stderr}")
    return result.stdout.strip()


def _safari_js(js_code: str) -> str:
    """
    Build and execute an AppleScript that evaluates *js_code* inside Safari.

    Returns the JS return value as a string.
    """
    escaped_js = _escape_for_applescript(js_code)
    script = (
        'tell application "Safari"\n'
        f'    set result to do JavaScript "{escaped_js}" in front document\n'
        '    return result\n'
        'end tell'
    )
    return _run_osascript(script)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def safari_execute_js(js_code: str, max_retries: int = 3) -> str:
    """
    Execute *js_code* in Safari's front document.

    Returns the string result of the expression, or empty string on failure.
    Retries with exponential backoff; uses the module-level circuit breaker.
    """
    if not safari_breaker.can_execute():
        logger.warning("safari_execute_js: circuit breaker OPEN — skipping")
        return ""

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries):
        try:
            result = _safari_js(js_code)
            safari_breaker.record_success()
            return result
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            safari_breaker.record_failure()
            if attempt < max_retries - 1:
                wait = 2 ** attempt
                logger.warning(
                    "safari_execute_js: attempt %d/%d failed (%s), retrying in %ds",
                    attempt + 1,
                    max_retries,
                    exc,
                    wait,
                )
                time.sleep(wait)
            else:
                logger.error("safari_execute_js: all retries exhausted: %s", exc)

    return ""


def safari_set_url(url: str, max_retries: int = 2) -> bool:
    """
    Navigate Safari to *url*.

    Adds ``https://`` prefix if the URL has no scheme.
    Returns True on success.
    """
    if not url.startswith(("http://", "https://", "file://")):
        url = "https://" + url

    if not safari_breaker.can_execute():
        logger.warning("safari_set_url: circuit breaker OPEN — skipping")
        return False

    escaped_url = _escape_for_applescript(url)
    script = (
        'tell application "Safari"\n'
        '    activate\n'
        f'    set URL of front document to "{escaped_url}"\n'
        'end tell'
    )

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries):
        try:
            _run_osascript(script)
            safari_breaker.record_success()
            logger.info("safari_set_url: navigated to %s", url)
            return True
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            safari_breaker.record_failure()
            if attempt < max_retries - 1:
                wait = 2 ** attempt
                logger.warning(
                    "safari_set_url: attempt %d/%d failed (%s), retrying in %ds",
                    attempt + 1,
                    max_retries,
                    exc,
                    wait,
                )
                time.sleep(wait)
            else:
                logger.error("safari_set_url: all retries exhausted: %s", exc)

    return False


def safari_get_page_text() -> str:
    """
    Return the visible body text of Safari's front document.

    Uses ``document.body.innerText`` via JS.
    """
    result = safari_execute_js("document.body.innerText")
    return result


def safari_click_element(css_selector: str) -> bool:
    """
    Click the first element matching *css_selector* in Safari's front document.

    Returns True if the JS ran without error.
    """
    escaped_sel = _escape_for_applescript(css_selector.replace("'", "\\'"))
    js = f"document.querySelector('{escaped_sel}').click(); 'ok'"
    result = safari_execute_js(js)
    if result == "ok":
        logger.debug("safari_click_element: clicked '%s'", css_selector)
        return True
    logger.warning("safari_click_element: unexpected result '%s' for '%s'", result, css_selector)
    return False


def safari_fill_input(css_selector: str, value: str) -> bool:
    """
    Set the value of an input element and dispatch input + change events.

    Returns True on apparent success.
    """
    escaped_sel = _escape_for_applescript(css_selector.replace("'", "\\'"))
    escaped_val = _escape_for_applescript(value.replace("'", "\\'"))

    js = (
        "(function() {"
        f"  var el = document.querySelector('{escaped_sel}');"
        "  if (!el) return 'not_found';"
        f"  el.value = '{escaped_val}';"
        "  el.dispatchEvent(new Event('input', {bubbles: true}));"
        "  el.dispatchEvent(new Event('change', {bubbles: true}));"
        "  return 'ok';"
        "})()"
    )

    result = safari_execute_js(js)
    if result == "ok":
        logger.debug("safari_fill_input: filled '%s'", css_selector)
        return True
    logger.warning("safari_fill_input: result '%s' for selector '%s'", result, css_selector)
    return False


def safari_wait_for_element(css_selector: str, timeout: int = 10) -> bool:
    """
    Poll until *css_selector* appears in the DOM or *timeout* seconds elapse.

    Polls every 0.5 s.  Returns True if the element was found in time.
    """
    escaped_sel = _escape_for_applescript(css_selector.replace("'", "\\'"))
    js = f"document.querySelector('{escaped_sel}') ? 'found' : 'not_found'"

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = safari_execute_js(js)
        if result == "found":
            logger.debug("safari_wait_for_element: found '%s'", css_selector)
            return True
        time.sleep(0.5)

    logger.warning(
        "safari_wait_for_element: timed out after %ds waiting for '%s'",
        timeout,
        css_selector,
    )
    return False
