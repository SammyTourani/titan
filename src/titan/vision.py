"""
Vision subsystem: screenshot capture + Qwen2.5-VL analysis via Ollama.

Dependencies: requests, mss, Pillow (for resize), stdlib base64/json.
"""

import base64
import io
import json
import logging
import time
from typing import Dict, List, Optional

import requests

from .resilience import CircuitBreaker

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level circuit breaker for Ollama vision calls
# ---------------------------------------------------------------------------

_ollama_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=15.0)

_OLLAMA_BASE = "http://localhost:11434"
_VISION_MODEL = "qwen2.5-vl"
_GENERATE_ENDPOINT = f"{_OLLAMA_BASE}/api/generate"

# Maximum screenshot width to keep payloads manageable
_MAX_WIDTH_PX = 1920


# ---------------------------------------------------------------------------
# Screenshot capture
# ---------------------------------------------------------------------------

def take_screenshot() -> bytes:
    """
    Capture the primary display and return PNG bytes.

    The image is resized to at most *_MAX_WIDTH_PX* wide while preserving
    aspect ratio.  Uses the ``mss`` library which requires no AX permission.
    """
    try:
        import mss  # type: ignore
        import mss.tools  # type: ignore
        from PIL import Image  # type: ignore

        with mss.mss() as sct:
            # Monitor index 1 = primary display (index 0 is the "all" virtual monitor)
            monitor = sct.monitors[1]
            raw = sct.grab(monitor)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        if img.width > _MAX_WIDTH_PX:
            ratio = _MAX_WIDTH_PX / img.width
            new_h = int(img.height * ratio)
            img = img.resize((_MAX_WIDTH_PX, new_h), Image.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    except ImportError as exc:
        logger.error("take_screenshot: missing dependency — %s", exc)
        raise
    except Exception as exc:
        logger.error("take_screenshot: capture failed — %s", exc)
        raise


# ---------------------------------------------------------------------------
# Internal helper: call Ollama with retry + circuit breaker
# ---------------------------------------------------------------------------

def _call_ollama(
    prompt: str,
    image_bytes: Optional[bytes],
    model: str = _VISION_MODEL,
    temperature: float = 0.3,
    use_json_format: bool = False,
    max_retries: int = 3,
) -> Dict:
    """
    POST a generate request to Ollama and return the parsed response dict.

    Raises RuntimeError if the circuit is open or all retries are exhausted.
    """
    if not _ollama_breaker.can_execute():
        raise RuntimeError("Ollama circuit breaker is OPEN — skipping call")

    payload: Dict = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": temperature},
    }

    if use_json_format:
        payload["format"] = "json"

    if image_bytes is not None:
        payload["images"] = [base64.b64encode(image_bytes).decode("utf-8")]

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries):
        try:
            resp = requests.post(
                _GENERATE_ENDPOINT,
                json=payload,
                timeout=60,
            )
            resp.raise_for_status()
            data = resp.json()
            _ollama_breaker.record_success()
            return data
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            _ollama_breaker.record_failure()
            if attempt < max_retries - 1:
                wait = 2 ** attempt
                logger.warning(
                    "_call_ollama: attempt %d/%d failed (%s), retrying in %ds",
                    attempt + 1,
                    max_retries,
                    exc,
                    wait,
                )
                time.sleep(wait)
            else:
                logger.error("_call_ollama: all retries exhausted: %s", exc)

    raise RuntimeError(f"Ollama call failed after {max_retries} attempts: {last_exc}")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def analyze_screen(
    prompt: str,
    screenshot_bytes: Optional[bytes] = None,
    max_retries: int = 3,
) -> Dict:
    """
    Send a natural-language prompt together with a screenshot to Qwen2.5-VL.

    Returns
    -------
    dict with keys:
        text        : str  — model response text
        success     : bool — whether the call completed without error
        tokens_used : int  — eval_count from Ollama (0 if unavailable)
    """
    try:
        if screenshot_bytes is None:
            screenshot_bytes = take_screenshot()

        data = _call_ollama(
            prompt=prompt,
            image_bytes=screenshot_bytes,
            temperature=0.3,
            use_json_format=False,
            max_retries=max_retries,
        )

        return {
            "text": data.get("response", ""),
            "success": True,
            "tokens_used": data.get("eval_count", 0),
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("analyze_screen failed: %s", exc)
        return {"text": "", "success": False, "tokens_used": 0}


def detect_elements(
    categories: List[str],
    screenshot_bytes: Optional[bytes] = None,
) -> Dict:
    """
    Ask the vision model to locate UI elements on screen.

    Parameters
    ----------
    categories : list of element type strings to look for,
                 e.g. ["button", "text_field", "link"]

    Returns
    -------
    dict with keys:
        elements : list of {"type": str, "label": str, "approx_position": [x, y]}
        success  : bool
    """
    categories_str = ", ".join(categories) if categories else "button, text_field, link"

    prompt = (
        "You are a macOS UI element detector. Examine the screenshot carefully.\n"
        f"Find all visible UI elements of these types: {categories_str}.\n\n"
        "Respond ONLY with a valid JSON object using this exact schema:\n"
        '{"elements": [{"type": "string", "label": "string", "approx_position": [x, y]}]}\n\n'
        "Rules:\n"
        "- approx_position must be integer pixel coordinates [x, y] from the top-left corner\n"
        "- label must be the visible text or name of the element\n"
        "- type must be one of the requested categories\n"
        "- Do NOT include any text outside the JSON object\n"
        "- If no elements are found, return: {\"elements\": []}\n"
    )

    try:
        if screenshot_bytes is None:
            screenshot_bytes = take_screenshot()

        data = _call_ollama(
            prompt=prompt,
            image_bytes=screenshot_bytes,
            temperature=0.2,
            use_json_format=True,
        )

        raw = data.get("response", "{}")
        parsed = json.loads(raw)
        elements = parsed.get("elements", [])

        return {"elements": elements, "success": True}

    except json.JSONDecodeError as exc:
        logger.error("detect_elements: JSON parse error — %s", exc)
        return {"elements": [], "success": False}
    except Exception as exc:  # noqa: BLE001
        logger.error("detect_elements failed: %s", exc)
        return {"elements": [], "success": False}


def validate_action(
    action: str,
    screenshot_bytes: Optional[bytes] = None,
) -> Dict:
    """
    Ask the vision model whether a recently performed action was successful.

    Parameters
    ----------
    action : human-readable description of the action that was performed

    Returns
    -------
    dict with keys:
        looks_correct : bool
        confidence    : float (0.0 – 1.0)
        reasoning     : str
    """
    prompt = (
        "You are a macOS automation validator. An automated agent just performed this action:\n"
        f"  ACTION: {action}\n\n"
        "Look at the current screenshot and determine whether the action appears to have succeeded.\n\n"
        "Your response MUST start with exactly one of these words on its own line:\n"
        "  SUCCESS\n"
        "  PARTIAL\n"
        "  FAILURE\n\n"
        "After that keyword, provide a single concise sentence explaining your reasoning.\n"
        "Example:\n"
        "SUCCESS\n"
        "The browser navigated to the expected URL and the page loaded correctly.\n"
    )

    try:
        if screenshot_bytes is None:
            screenshot_bytes = take_screenshot()

        data = _call_ollama(
            prompt=prompt,
            image_bytes=screenshot_bytes,
            temperature=0.3,
            use_json_format=False,
        )

        raw_text: str = data.get("response", "").strip()
        lines = raw_text.splitlines()
        verdict_line = lines[0].strip().upper() if lines else "FAILURE"
        reasoning = " ".join(lines[1:]).strip() if len(lines) > 1 else raw_text

        if verdict_line == "SUCCESS":
            looks_correct = True
            confidence = 0.9
        elif verdict_line == "PARTIAL":
            looks_correct = True
            confidence = 0.5
        else:
            looks_correct = False
            confidence = 0.1

        return {
            "looks_correct": looks_correct,
            "confidence": confidence,
            "reasoning": reasoning,
        }

    except Exception as exc:  # noqa: BLE001
        logger.error("validate_action failed: %s", exc)
        return {
            "looks_correct": False,
            "confidence": 0.0,
            "reasoning": f"Validation error: {exc}",
        }
