# TITAN Core — Project Knowledge

## What This Is

TITAN is a local-only macOS automation agent. It lets users give natural language commands that are planned by Qwen3 and executed via the macOS Accessibility API + Safari. Nothing leaves the machine.

## Key Architecture Decisions

- **AX API is primary** for native apps (PyObjC 11+). AppleScript is the Safari fallback only.
- **Qwen3** (Ollama) handles planning/intent parsing. Temperature 0.3 for consistency.
- **Qwen2.5-VL** (Ollama) handles post-action screenshot validation.
- **Circuit breakers** (CLOSED/OPEN/HALF_OPEN) wrap every external call. Module-level singletons: `safari_breaker`, `ax_breaker`, `_ollama_breaker`.
- **LRU ActionCache** (TTL 1hr, max 100 entries) avoids re-executing identical step sequences.
- **SQLite** at `~/.titan/memory.db` stores action history and learned patterns.

## Module Map

| File | Role |
|---|---|
| `src/titan/resilience.py` | CircuitBreaker, RetryStrategy, ActionCache — no external deps |
| `src/titan/memory.py` | SQLite CRUD, TitanMemory class |
| `src/titan/vision.py` | mss screenshots + Qwen2.5-VL via Ollama REST |
| `src/titan/web_controller.py` | Safari via osascript + JS injection, circuit breaker |
| `src/titan/native_controller.py` | PyObjC AX API + Quartz input events |
| `src/titan/orchestrator.py` | Qwen3 intent parsing, plan execution, state machine |
| `src/titan/ui/spotlight.py` | PyQt6 frameless command bar |
| `src/titan/ui/dashboard.py` | PyQt6 stats/log dashboard |
| `src/titan/main.py` | Entry point, health checks |

## Ollama API Pattern

All LLM calls use `POST http://localhost:11434/api/generate` with `"stream": false`.
Vision calls pass images as `"images": ["data:image/png;base64,..."]`.
Always use `"format": "json"` for structured output except vision validation.

## Python Version

Python 3.9.6. No 3.10+ syntax. Use `Optional[X]` not `X | Y`. Use `List[X]` not `list[X]` in type hints.

## Testing

Run tests: `python3 -m pytest tests/ -v`
Self-test orchestrator: `python3 -m titan.orchestrator --selftest`

## Loop Engineering

- Goal condition: `python3 -m pytest tests/ && curl -s http://localhost:11434 | grep -q ollama`
- Checker agent: `.claude/agents/titan-checker.md`
- Worktrees for parallel feature work: `git worktree add ../<name> -b feature/<name>`
