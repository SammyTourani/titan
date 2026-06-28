#!/bin/bash
set -e

echo "=== TITAN Setup ==="
echo ""

# Check macOS
if [[ "$(uname)" != "Darwin" ]]; then
  echo "ERROR: TITAN requires macOS 13.0+"
  exit 1
fi

# Check Ollama
if ! command -v ollama &> /dev/null; then
  echo "Installing Ollama..."
  brew install ollama
fi

# Start Ollama if not running
if ! curl -s http://localhost:11434 &> /dev/null; then
  echo "Starting Ollama..."
  ollama serve &
  sleep 3
fi

# Pull models
echo "Pulling Qwen3 (text model, ~5GB)..."
ollama pull qwen3

echo "Pulling Qwen2.5-VL (vision model, ~5GB)..."
ollama pull qwen2.5-vl

# Python venv
echo "Creating Python virtual environment..."
python3 -m venv .venv
source .venv/bin/activate

# Install deps
echo "Installing Python dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

# Create data dir
mkdir -p ~/.titan

echo ""
echo "=== Setup complete ==="
echo ""
echo "Grant Accessibility permission:"
echo "  System Settings → Privacy & Security → Accessibility → Add Terminal (or your app)"
echo ""
echo "Run TITAN:"
echo "  source .venv/bin/activate && python3 -m titan"
echo ""
echo "Run with dashboard:"
echo "  source .venv/bin/activate && python3 -m titan --dashboard"
