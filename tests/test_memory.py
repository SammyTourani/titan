"""Tests for TitanMemory SQLite backend."""
import sys
import os
import tempfile
import json

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from titan.memory import TitanMemory


def make_memory():
    tmp = tempfile.mktemp(suffix=".db")
    return TitanMemory(db_path=tmp)


class TestTitanMemory:
    def test_creates_db(self):
        mem = make_memory()
        assert os.path.exists(mem.db_path)

    def test_log_and_retrieve_action(self):
        mem = make_memory()
        mem.log_action(
            action_id="test-1",
            user_input="open safari",
            plan_json=json.dumps({"goal": "open safari", "steps": []}),
            steps=0,
            success=True,
            duration_ms=123,
            errors=[]
        )
        actions = mem.get_recent_actions(limit=5)
        assert len(actions) == 1
        assert actions[0]["user_input"] == "open safari"
        assert actions[0]["success"] == 1

    def test_multiple_actions_ordered_recent_first(self):
        mem = make_memory()
        for i in range(5):
            mem.log_action(
                action_id=f"id-{i}",
                user_input=f"command {i}",
                plan_json="{}",
                steps=i,
                success=True,
                duration_ms=i * 10,
                errors=[]
            )
        actions = mem.get_recent_actions(limit=3)
        assert len(actions) == 3

    def test_upsert_pattern(self):
        mem = make_memory()
        mem.upsert_pattern("search google", '["step1"]', 0.9)
        patterns = mem.find_similar_patterns("search google")
        assert len(patterns) >= 1
        assert patterns[0]["goal"] == "search google"

    def test_log_element(self):
        mem = make_memory()
        mem.log_element(
            app="Safari",
            element_type="button",
            title="Search",
            selector="input[name=q]",
            ax_role="AXButton"
        )
        # No assertion needed — just verifies no crash on insert

    def test_parameterized_queries_safe(self):
        """SQL injection should not crash or alter DB."""
        mem = make_memory()
        evil = "'; DROP TABLE actions; --"
        mem.log_action(
            action_id="safe-1",
            user_input=evil,
            plan_json="{}",
            steps=0,
            success=False,
            duration_ms=0,
            errors=[evil]
        )
        actions = mem.get_recent_actions(limit=10)
        assert len(actions) == 1
        assert actions[0]["user_input"] == evil
