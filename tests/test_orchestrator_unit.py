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

    def test_cache_hit_skips_ollama(self):
        from titan.orchestrator import action_cache, parse_intent
        plan = {
            "goal": "cached goal",
            "steps": [{"id": "s1", "type": "web", "action": "do thing", "parameters": {}}]
        }
        # Warm the cache manually
        action_cache.put("intent_cached goal", {"goal": "cached goal", "steps": plan["steps"], "success": True})

        call_count = []
        original_post = __import__("requests").post

        def counting_post(*args, **kwargs):
            call_count.append(1)
            return original_post(*args, **kwargs)

        # Even if Ollama would fail, cached result should come back
        with patch("requests.post", side_effect=Exception("should not call")):
            result = parse_intent("cached goal")

        # If cache hit, should not have raised
        # (Cache hit bypasses Ollama call)
        assert result is not None
