# TITAN — Claude Code Instructions

## Project

TITAN is a local macOS automation agent. See `skills/TITAN_CORE.md` for full architecture context.

## gstack Skills

This project uses [gstack](https://github.com/garrytan/gstack) for the development workflow.

Available skills (installed at `~/.claude/skills/gstack`):
- `/office-hours` — reframe features before building
- `/plan-eng-review` — validate architecture changes
- `/review` — pre-PR code audit
- `/qa` — browser-based QA testing
- `/ship` — run tests, audit, open PR

For browser testing, use `/browse` (gstack's headless Chromium) instead of built-in browser tools.

## Loop Engineering

The loop that governs this project:

**Goal condition** (used with `/goal`):
```
python3 -m pytest tests/ -v --tb=short && curl -s http://localhost:11434 | grep -q ollama
```

**Maker/Checker separation:**
- Maker: implements features in `src/titan/`
- Checker: `.claude/agents/titan-checker.md` — runs after every implementation

**Worktrees:** Use `git worktree add ../<feature-name> -b feature/<feature-name>` for parallel work.

**State:** Track progress in `.context/` (gitignored).

## Key Rules

1. **Python 3.9.6 only** — no `X | Y` unions, no `match`, no `list[X]` hints
2. **PyObjC imports always in try/except** — AX permission may not be granted
3. **No SQL f-strings** — always use parameterized queries (`?` placeholders)
4. **Circuit breakers are module-level singletons** — never create per-call
5. **Ollama model names:** text=`qwen3`, vision=`qwen2.5-vl`
6. **All paths via `Path.expanduser()`** — never hardcode `/Users/...`

## Testing

```bash
python3 -m pytest tests/ -v
python3 -m py_compile src/titan/resilience.py  # syntax check
```

Tests in `tests/` mock Ollama — no running Ollama needed for unit tests.

## Skills File

Full project knowledge is in `skills/TITAN_CORE.md`. Read it before making architectural changes.
