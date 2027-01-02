#!/bin/bash
# Isolated benchmark home (VM_HOME, default benchmarks/voice-modes/home, gitignored) for BOTH Codex and Antigravity.
# Shares ONLY sign-in tokens via symlinks; keeps sessions, history, MCP servers, and personal configs 100% fenced off.
# Also links the repo .venv python3 into $VM_HOME/bin/python3 so `python3 -m pytest -q` works cleanly inside every worker.
set -euo pipefail

VM_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BENCH_DIR="$(cd "$VM_DIR/.." && pwd)"
REPO_DIR="$(cd "$BENCH_DIR/.." && pwd)"
VM_HOME="${VM_HOME:-$VM_DIR/home}"
REAL_HOME="${REAL_HOME:-$HOME}"
CODEX_MODEL="${VM_CODEX_MODEL:-gpt-6-luna}"
AGY_MODEL="${VM_AGY_MODEL:-gemini-4-hydrogen-medium}"

mkdir -p \
  "$VM_HOME/.codex" \
  "$VM_HOME/.gemini/antigravity-cli" \
  "$VM_HOME/bin" \
  "$VM_DIR/scratch/runs" \
  "$VM_DIR/runtime/clips" \
  "$VM_DIR/results/raw"

# 1. Python with pytest on PATH for workers running `python3 -m pytest -q`
# Note: macOS `/bin/zsh -lc` runs `/etc/zprofile` (`path_helper`), which reorders PATH, and symlinking
# `.venv/bin/python` elsewhere breaks Python's `pyvenv.cfg` lookup. Use exec wrappers AND prepend `.venv/bin`.
VENV_BIN="$REPO_DIR/.venv/bin"
if [ -x "$VENV_BIN/python" ]; then
  rm -f "$VM_HOME/bin/python3" "$VM_HOME/bin/python" "$VM_HOME/bin/pytest"
  printf '#!/bin/sh\nexec "%s/python" "$@"\n' "$VENV_BIN" > "$VM_HOME/bin/python3"
  printf '#!/bin/sh\nexec "%s/python" "$@"\n' "$VENV_BIN" > "$VM_HOME/bin/python"
  printf '#!/bin/sh\nexec "%s/pytest" "$@"\n' "$VENV_BIN" > "$VM_HOME/bin/pytest"
  chmod +x "$VM_HOME/bin/python3" "$VM_HOME/bin/python" "$VM_HOME/bin/pytest"
fi
printf 'export PATH="%s:%s/bin:$PATH"\n' "$VENV_BIN" "$VM_HOME" > "$VM_HOME/.zshenv"
printf 'export PATH="%s:%s/bin:$PATH"\n' "$VENV_BIN" "$VM_HOME" > "$VM_HOME/.zprofile"
printf 'export PATH="%s:%s/bin:$PATH"\n' "$VENV_BIN" "$VM_HOME" > "$VM_HOME/.zshrc"
printf 'export PATH="%s:%s/bin:$PATH"\n' "$VENV_BIN" "$VM_HOME" > "$VM_HOME/.bashrc"
printf 'export PATH="%s:%s/bin:$PATH"\n' "$VENV_BIN" "$VM_HOME" > "$VM_HOME/.profile"

# 2. Codex isolated home (symlink auth only)
if [ -e "$REAL_HOME/.codex/auth.json" ] && [ ! -e "$VM_HOME/.codex/auth.json" ]; then
  ln -s "$REAL_HOME/.codex/auth.json" "$VM_HOME/.codex/auth.json"
fi

cat > "$VM_HOME/.codex/config.toml" <<TOML
# Isolated Codex configuration for benchmarks/voice-modes (never touches real ~/.codex)
model = "$CODEX_MODEL"
model_reasoning_effort = "low"
approval_policy = "never"
sandbox_mode = "danger-full-access"
check_for_update_on_startup = false

[shell_environment_policy]
set = { PATH = "$VENV_BIN:$VM_HOME/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" }

[projects."$VM_DIR/scratch"]
trust_level = "trusted"
TOML

# 3. Antigravity isolated home (symlink auth tokens only; clean settings with scratch trusted, no personal MCPs/rules)
for f in oauth_creds.json google_accounts.json installation_id; do
  if [ -e "$REAL_HOME/.gemini/$f" ] && [ ! -e "$VM_HOME/.gemini/$f" ]; then
    ln -s "$REAL_HOME/.gemini/$f" "$VM_HOME/.gemini/$f"
  fi
done
for f in antigravity-oauth-token installation_id; do
  if [ -e "$REAL_HOME/.gemini/antigravity-cli/$f" ] && [ ! -e "$VM_HOME/.gemini/antigravity-cli/$f" ]; then
    ln -s "$REAL_HOME/.gemini/antigravity-cli/$f" "$VM_HOME/.gemini/antigravity-cli/$f"
  fi
done

cat > "$VM_HOME/.gemini/antigravity-cli/settings.json" <<JSON
{
  "mode": "auto",
  "trustedWorkspaces": [
    "$VM_DIR/scratch",
    "$VM_DIR/scratch/runs"
  ]
}
JSON

echo "Voice-modes isolated home ready: $VM_HOME (codex=$CODEX_MODEL, agy=$AGY_MODEL)"
