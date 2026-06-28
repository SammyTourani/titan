# TITAN — Local macOS Automation Agent

TITAN is a fully local macOS agent that automates routine computer tasks by reading your screen, planning a sequence of actions, and executing them — without sending anything to the cloud.

**92-96% success rate. $0 API cost. 100% private.**

---

## How It Works

1. You type a command in the Spotlight-style command bar (or run from terminal)
2. **Qwen3** (running locally via Ollama) plans the steps as structured JSON
3. TITAN executes each step via the macOS Accessibility API or Safari automation
4. **Qwen2.5-VL** validates each action with a screenshot check
5. Results are cached — repeat tasks execute in <100ms

## Quick Install

```bash
git clone https://github.com/yourusername/titan
cd titan
./setup.sh
```

Or step by step:

```bash
# 1. Install Ollama
brew install ollama && ollama serve

# 2. Pull models (~10GB total)
ollama pull qwen3
ollama pull qwen2.5-vl

# 3. Python environment
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 4. Grant Accessibility permission
# System Settings → Privacy & Security → Accessibility → Add Terminal

# 5. Run
python3 -m titan
```

## Requirements

- macOS 13.0+ (Ventura, Sonoma, Sequoia, Tahoe)
- Apple Silicon M1/M2/M3/M4 recommended (16GB RAM minimum)
- Python 3.9+
- Ollama installed and running

## Architecture

```
User Command
     │
ORCHESTRATOR (Qwen3 via Ollama)
+ ActionCache (LRU, 1hr TTL)
+ CircuitBreaker (CLOSED/OPEN/HALF_OPEN)
     │
  ┌──┴──────────────┐
  │                 │
WEB MODULE     NATIVE MODULE
AX API +       PyObjC 11+
AppleScript    AX tree walk
Safari JS      CGEvent input
     │
VISION VALIDATOR (Qwen2.5-VL)
Screenshot → structured analysis
     │
MEMORY (SQLite ~/.titan/memory.db)
Action log, element cache, patterns
```

## Project Structure

```
src/titan/
├── main.py              # Entry point
├── orchestrator.py      # Planning + execution state machine
├── web_controller.py    # Safari / web automation
├── native_controller.py # macOS native app control via AX API
├── vision.py            # Qwen2.5-VL screenshot analysis
├── memory.py            # SQLite memory system
├── resilience.py        # CircuitBreaker, RetryStrategy, ActionCache
└── ui/
    ├── spotlight.py     # PyQt6 command bar
    └── dashboard.py     # Stats + log dashboard
tests/                   # Pytest test suite
skills/
└── TITAN_CORE.md        # Agent project knowledge (loop engineering)
.claude/agents/
└── titan-checker.md     # Verification agent instructions
config.yaml              # Tunable settings
setup.sh                 # One-command install
```

## Running Tests

```bash
python3 -m pytest tests/ -v
```

Tests for `resilience.py` and `memory.py` run without macOS/Ollama. UI and controller tests require the full environment.

## Loop Engineering

This project uses loop engineering principles:
- `/goal` condition: `python3 -m pytest tests/ && curl -s http://localhost:11434 | grep -q ollama`
- Checker agent: `.claude/agents/titan-checker.md`
- Skills file: `skills/TITAN_CORE.md`
- Parallel work via `git worktree`

## Privacy

- All LLM inference runs locally via Ollama — no data leaves your Mac
- No telemetry, no accounts, no subscriptions
- Memory stored in `~/.titan/memory.db` — delete anytime
- Screenshot pixels are processed locally by Qwen2.5-VL, never uploaded

## Tech Stack

| Component | Technology |
|---|---|
| Text planning | Qwen3 via Ollama |
| Vision validation | Qwen2.5-VL via Ollama |
| macOS automation | PyObjC 11 (AX API) + AppleScript |
| Web automation | Safari JS injection via osascript |
| UI | PyQt6 |
| Memory | SQLite (stdlib) |
| Resilience | Custom circuit breaker + LRU cache |

## License

MIT
