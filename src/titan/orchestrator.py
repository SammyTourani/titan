"""
Titan orchestrator: intent parsing (Qwen3) → plan execution → memory logging.

This module is the brain of the agent.  It ties together all subsystems:
resilience (cache, circuit breaker), vision (validation), web/native
controllers, and the persistent memory store.
"""

import json
import logging
import time
import uuid
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

import requests

from .memory import TitanMemory
from .resilience import ActionCache, CircuitBreaker, RetryStrategy

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level singletons
# ---------------------------------------------------------------------------

action_cache = ActionCache(max_size=100, ttl_seconds=3600)
ollama_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=10.0)
_retry = RetryStrategy(max_retries=3, base_wait=1.0)
_memory = TitanMemory()

_OLLAMA_BASE = "http://localhost:11434"
_PLANNING_MODEL = "qwen3"
_GENERATE_ENDPOINT = f"{_OLLAMA_BASE}/api/generate"

# ---------------------------------------------------------------------------
# Agent state machine
# ---------------------------------------------------------------------------


class AgentState(Enum):
    IDLE = "idle"
    PLANNING = "planning"
    EXECUTING = "executing"
    VALIDATING = "validating"
    DONE = "done"
    ERROR = "error"


# ---------------------------------------------------------------------------
# Intent parsing
# ---------------------------------------------------------------------------

_PLANNING_PROMPT_TEMPLATE = """You are TITAN, a macOS automation agent. Parse the user's request
and produce an execution plan as a JSON object.

OUTPUT SCHEMA (strict):
{{
  "goal": "<short description of what will be accomplished>",
  "steps": [
    {{
      "id": "<unique_id e.g. step_1>",
      "type": "<web|native>",
      "action": "<verb_noun e.g. navigate_url|click_button|type_text|open_app>",
      "parameters": {{
        "<key>": "<value>"
      }}
    }}
  ],
  "success": true
}}

RULES:
- Use type "web" for anything involving a browser (Safari)
- Use type "native" for native macOS app interactions (clicking, typing, open apps)
- parameters keys depend on action:
    navigate_url  → {{"url": "..."}}
    click_element → {{"selector": "..." or "title": "..."}}
    type_text     → {{"text": "...", "selector": "(optional css selector)"}}
    open_app      → {{"app_name": "..."}}
    search_web    → {{"query": "..."}}
    fill_form     → {{"selector": "...", "value": "..."}}
    wait_element  → {{"selector": "...", "timeout": 10}}
- Keep steps minimal and sequential
- Return ONLY valid JSON — no markdown fences, no prose

EXAMPLES:

User: "Open Safari and go to github.com"
{{
  "goal": "Navigate Safari to github.com",
  "steps": [
    {{"id": "step_1", "type": "native", "action": "open_app", "parameters": {{"app_name": "Safari"}}}},
    {{"id": "step_2", "type": "web", "action": "navigate_url", "parameters": {{"url": "https://github.com"}}}}
  ],
  "success": true
}}

User: "Search Google for 'Python tutorials'"
{{
  "goal": "Search Google for Python tutorials",
  "steps": [
    {{"id": "step_1", "type": "web", "action": "navigate_url", "parameters": {{"url": "https://www.google.com"}}}},
    {{"id": "step_2", "type": "web", "action": "fill_form", "parameters": {{"selector": "input[name=q]", "value": "Python tutorials"}}}},
    {{"id": "step_3", "type": "web", "action": "click_element", "parameters": {{"selector": "input[type=submit]"}}}}
  ],
  "success": true
}}

User: "Click the Download button on the current page"
{{
  "goal": "Click the Download button",
  "steps": [
    {{"id": "step_1", "type": "web", "action": "click_element", "parameters": {{"selector": "a[href*=download], button", "title": "Download"}}}}
  ],
  "success": true
}}

Now parse this user request:
User: "{user_input}"
"""


def parse_intent(user_input: str) -> Dict[str, Any]:
    """
    Call Qwen3 via Ollama to parse *user_input* into a structured action plan.

    Returns
    -------
    dict with keys:
        goal    : str
        steps   : list of step dicts
        success : bool
    """
    if not ollama_breaker.can_execute():
        logger.warning("parse_intent: Ollama circuit breaker OPEN")
        return {"goal": user_input, "steps": [], "success": False}

    prompt = _PLANNING_PROMPT_TEMPLATE.format(user_input=user_input)

    payload = {
        "model": _PLANNING_MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.3},
    }

    try:
        resp = requests.post(_GENERATE_ENDPOINT, json=payload, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        raw_text: str = data.get("response", "{}")

        ollama_breaker.record_success()

        plan = json.loads(raw_text)
        # Validate minimal shape
        if "steps" not in plan:
            plan["steps"] = []
        if "goal" not in plan:
            plan["goal"] = user_input
        plan["success"] = True
        logger.info("parse_intent: parsed %d step(s) for goal '%s'", len(plan["steps"]), plan["goal"])
        return plan

    except json.JSONDecodeError as exc:
        logger.error("parse_intent: JSON parse failed — %s", exc)
        ollama_breaker.record_failure()
        return {"goal": user_input, "steps": [], "success": False}
    except Exception as exc:  # noqa: BLE001
        logger.error("parse_intent: Ollama request failed — %s", exc)
        ollama_breaker.record_failure()
        return {"goal": user_input, "steps": [], "success": False}


# ---------------------------------------------------------------------------
# Step dispatch
# ---------------------------------------------------------------------------

def _dispatch_web_step(step: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a single web-type step.  Returns {'success': bool, 'message': str}."""
    from . import web_controller  # lazy import to avoid circular deps

    action = step.get("action", "")
    params = step.get("parameters", {})

    try:
        if action == "navigate_url":
            url = params.get("url", "")
            ok = web_controller.safari_set_url(url)
            return {"success": ok, "message": f"Navigated to {url}" if ok else f"Failed to navigate to {url}"}

        elif action == "click_element":
            selector = params.get("selector", "")
            ok = web_controller.safari_click_element(selector)
            return {"success": ok, "message": f"Clicked '{selector}'" if ok else f"Click failed for '{selector}'"}

        elif action == "fill_form":
            selector = params.get("selector", "")
            value = params.get("value", "")
            ok = web_controller.safari_fill_input(selector, value)
            return {"success": ok, "message": f"Filled '{selector}'" if ok else f"Fill failed for '{selector}'"}

        elif action == "search_web":
            query = params.get("query", "")
            search_url = f"https://www.google.com/search?q={requests.utils.quote(query)}"
            ok = web_controller.safari_set_url(search_url)
            return {"success": ok, "message": f"Searched for '{query}'" if ok else "Search failed"}

        elif action == "wait_element":
            selector = params.get("selector", "")
            timeout = int(params.get("timeout", 10))
            ok = web_controller.safari_wait_for_element(selector, timeout=timeout)
            return {"success": ok, "message": f"Element '{selector}' appeared" if ok else f"Timed out waiting for '{selector}'"}

        elif action == "get_page_text":
            text = web_controller.safari_get_page_text()
            ok = bool(text)
            return {"success": ok, "message": text[:200] if ok else "Could not get page text", "data": text}

        else:
            logger.warning("_dispatch_web_step: unknown action '%s'", action)
            return {"success": False, "message": f"Unknown web action: {action}"}

    except Exception as exc:  # noqa: BLE001
        logger.error("_dispatch_web_step (%s) failed: %s", action, exc)
        return {"success": False, "message": str(exc)}


def _dispatch_native_step(step: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a single native-type step.  Returns {'success': bool, 'message': str}."""
    from . import native_controller  # lazy import

    action = step.get("action", "")
    params = step.get("parameters", {})

    try:
        if action == "open_app":
            app_name = params.get("app_name", "")
            import subprocess  # noqa: PLC0415
            result = subprocess.run(
                ["open", "-a", app_name],
                capture_output=True,
                text=True,
                timeout=10,
            )
            ok = result.returncode == 0
            return {"success": ok, "message": f"Opened {app_name}" if ok else f"Failed to open {app_name}"}

        elif action == "type_text":
            text = params.get("text", "")
            ok = native_controller.type_text(text)
            return {"success": ok, "message": f"Typed text ({len(text)} chars)" if ok else "Typing failed"}

        elif action == "click_at":
            x = int(params.get("x", 0))
            y = int(params.get("y", 0))
            ok = native_controller.click_at(x, y)
            return {"success": ok, "message": f"Clicked at ({x},{y})" if ok else f"Click at ({x},{y}) failed"}

        elif action == "move_mouse":
            x = int(params.get("x", 0))
            y = int(params.get("y", 0))
            ok = native_controller.move_mouse(x, y)
            return {"success": ok, "message": f"Moved mouse to ({x},{y})" if ok else "Mouse move failed"}

        elif action == "click_button":
            title = params.get("title", "")
            info = native_controller.get_front_application()
            pid = info.get("pid", 0)
            if pid:
                try:
                    import ApplicationServices as AS  # type: ignore  # noqa: PLC0415
                    root = AS.AXUIElementCreateApplication(pid)
                    elem = native_controller.find_element(root, role="AXButton", title=title)
                    if elem:
                        ok = native_controller.click_element(elem)
                        return {"success": ok, "message": f"Clicked button '{title}'" if ok else f"Button click failed: '{title}'"}
                except Exception as exc:  # noqa: BLE001
                    logger.error("click_button: AX error: %s", exc)
            return {"success": False, "message": f"Button '{title}' not found"}

        else:
            logger.warning("_dispatch_native_step: unknown action '%s'", action)
            return {"success": False, "message": f"Unknown native action: {action}"}

    except Exception as exc:  # noqa: BLE001
        logger.error("_dispatch_native_step (%s) failed: %s", action, exc)
        return {"success": False, "message": str(exc)}


# ---------------------------------------------------------------------------
# Plan execution
# ---------------------------------------------------------------------------

def execute_plan(
    plan: Dict[str, Any],
    on_step_complete: Optional[Callable[[str, bool, str], None]] = None,
) -> Dict[str, Any]:
    """
    Execute a parsed action plan step by step.

    Parameters
    ----------
    plan             : dict as returned by parse_intent
    on_step_complete : optional callback(step_id, success, message) for UI updates

    Returns
    -------
    dict with keys:
        success         : bool
        steps_completed : int
        total_steps     : int
        result          : str  (summary message)
        errors          : list of str
        cache_hits      : int
        duration_ms     : int
    """
    from .vision import validate_action  # lazy import

    start_ms = time.monotonic()
    steps: List[Dict[str, Any]] = plan.get("steps", [])
    total_steps = len(steps)
    steps_completed = 0
    errors: List[str] = []
    cache_hits = 0
    overall_success = True

    # Check whole-plan cache
    plan_cache_key = json.dumps(
        {"goal": plan.get("goal", ""), "steps": steps}, sort_keys=True
    )
    cached = action_cache.get(plan_cache_key)
    if cached:
        logger.info("execute_plan: full-plan cache hit")
        cached["cache_hits"] = cache_hits + 1
        return cached

    for step in steps:
        step_id = step.get("id", f"step_{steps_completed + 1}")
        step_type = step.get("type", "native")

        # Check step-level cache
        step_cache_key = json.dumps(step, sort_keys=True)
        step_cached = action_cache.get(step_cache_key)

        if step_cached and step_cached.get("success"):
            logger.info("execute_plan: cache hit for step '%s'", step_id)
            cache_hits += 1
            steps_completed += 1
            if on_step_complete:
                on_step_complete(step_id, True, f"(cached) {step_cached.get('message', '')}")
            continue

        # Dispatch
        logger.info("execute_plan: executing step '%s' (type=%s action=%s)", step_id, step_type, step.get("action"))
        if step_type == "web":
            result = _dispatch_web_step(step)
        else:
            result = _dispatch_native_step(step)

        step_success = result.get("success", False)
        step_message = result.get("message", "")

        # Post-step visual validation
        try:
            action_desc = f"{step.get('action', '')} with params {step.get('parameters', {})}"
            validation = validate_action(action_desc)
            if not validation.get("looks_correct") and validation.get("confidence", 0) > 0.5:
                logger.warning(
                    "execute_plan: validation flagged step '%s': %s",
                    step_id,
                    validation.get("reasoning", ""),
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("execute_plan: validation skipped: %s", exc)

        if step_success:
            steps_completed += 1
            action_cache.put(step_cache_key, result)
        else:
            error_msg = f"Step '{step_id}' failed: {step_message}"
            errors.append(error_msg)
            overall_success = False
            logger.warning("execute_plan: %s", error_msg)

        if on_step_complete:
            on_step_complete(step_id, step_success, step_message)

    duration_ms = int((time.monotonic() - start_ms) * 1000)

    summary_result = (
        f"Completed {steps_completed}/{total_steps} steps"
        if not overall_success
        else f"All {total_steps} step(s) completed successfully"
    )

    output = {
        "success": overall_success,
        "steps_completed": steps_completed,
        "total_steps": total_steps,
        "result": summary_result,
        "errors": errors,
        "cache_hits": cache_hits,
        "duration_ms": duration_ms,
    }

    if overall_success:
        action_cache.put(plan_cache_key, output)

    return output


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------

def run_command(
    user_input: str,
    on_step_complete: Optional[Callable[[str, bool, str], None]] = None,
) -> Dict[str, Any]:
    """
    Full pipeline: intent parsing → plan execution → memory persistence.

    Parameters
    ----------
    user_input       : raw string from the user
    on_step_complete : forwarded to execute_plan for real-time UI updates

    Returns
    -------
    Same dict as execute_plan, plus:
        goal : str — the goal extracted from the plan
    """
    action_id = str(uuid.uuid4())
    start_ms = time.monotonic()

    logger.info("run_command [%s]: '%s'", action_id, user_input)

    # 1 — Parse
    plan = parse_intent(user_input)
    if not plan.get("steps"):
        logger.warning("run_command: no steps generated for '%s'", user_input)

    goal = plan.get("goal", user_input)

    # 2 — Execute
    result = execute_plan(plan, on_step_complete=on_step_complete)
    result["goal"] = goal

    # 3 — Persist
    duration_ms = int((time.monotonic() - start_ms) * 1000)
    errors_str = "; ".join(result.get("errors", []))
    plan_json = json.dumps(plan)

    _memory.log_action(
        action_id=action_id,
        user_input=user_input,
        plan_json=plan_json,
        steps=result.get("steps_completed", 0),
        success=result.get("success", False),
        duration_ms=duration_ms,
        errors=errors_str,
        cache_hit=result.get("cache_hits", 0) > 0,
    )

    # 4 — Update pattern memory
    if result.get("success"):
        total = result.get("total_steps", 1)
        completed = result.get("steps_completed", 0)
        rate = completed / total if total > 0 else 0.0
        _memory.upsert_pattern(
            goal=goal,
            steps_json=json.dumps(plan.get("steps", [])),
            success_rate=rate,
        )

    logger.info(
        "run_command [%s]: finished (success=%s, steps=%d/%d, %dms)",
        action_id,
        result.get("success"),
        result.get("steps_completed"),
        result.get("total_steps"),
        duration_ms,
    )

    return result
