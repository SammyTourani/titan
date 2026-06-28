"""Unit tests for orchestrator — mocked Ollama, no network required."""
import sys
import os
import json
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))


class TestParseIntentMocked:
    """Tests for parse_intent with Ollama mocked out."""

    def test_valid_json_response(self):
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {
            "response": json.dumps({
                "goal": "open safari and search",
                "steps": [
                    {"id": "step_1", "type": "web", "action": "Open Safari", "parameters": {}},
                    {"id": "step_2", "type": "web", "action": "Navigate to google.com", "parameters": {"url": "https://google.com"}}
                ]
            })
        }

        with patch("requests.post", return_value=mock_response):
            from titan.orchestrator import parse_intent
            result = parse_intent("open safari and search google")

        assert result["success"] is True
        assert len(result["steps"]) == 2
        assert result["steps"][0]["type"] == "web"

    def test_invalid_json_returns_empty_steps(self):
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"response": "not valid json {{{}"}

        with patch("requests.post", return_value=mock_response):
            from titan.orchestrator import parse_intent
            result = parse_intent("do something")

        assert result["success"] is False
        assert result["steps"] == []

    def test_ollama_connection_error(self):
        import requests as req
        with patch("requests.post", side_effect=req.exceptions.ConnectionError("no ollama")):
            from titan.orchestrator import parse_intent
            result = parse_intent("anything")

        assert result["success"] is False

    def test_execute_plan_cache_hit_skips_execution(self):
        """Cached plan result is returned without re-executing steps."""
        import json
        from titan.orchestrator import action_cache, execute_plan

        plan = {
            "goal": "cached goal",
            "steps": [{"id": "s1", "type": "web", "action": "open safari", "parameters": {}}]
        }
        cached_result = {
            "success": True,
            "steps_completed": 1,
            "total_steps": 1,
            "result": "Completed 1/1 steps",
            "errors": [],
            "cache_hits": 0,
            "duration_ms": 50,
        }

        # Pre-warm the plan cache with the key format execute_plan uses
        plan_cache_key = json.dumps(
            {"goal": plan["goal"], "steps": plan["steps"]}, sort_keys=True
        )
        action_cache.put(plan_cache_key, cached_result)

        # Even with no Ollama or web controller, should return from cache
        with patch("requests.post", side_effect=Exception("should not reach Ollama")):
            result = execute_plan(plan)

        assert result["success"] is True
        assert result["cache_hits"] >= 1
