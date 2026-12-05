#!/bin/bash
# The benchmark's own Codex home (GOAL_HOME, default benchmarks/goal/home, ignored by git). Every Codex process of a run
# (the working session's TUI and its daemon, our line's copy and door, the rivals' brain) runs with HOME=GOAL_HOME, so it
# never loads your own Codex configuration or MCP servers and never sees your sessions. Only the sign-in is shared: a
# symlink to your auth file (CODEX_AUTH, default ~/.codex/auth.json); nothing is copied.
#   benchmarks/goal/harness/setup_home.sh
set -euo pipefail
. "$(dirname "$0")/../../env.sh"
G=$BENCH/goal
GOAL_HOME=${GOAL_HOME:-$G/home}
CODEX_AUTH=${CODEX_AUTH:-$HOME/.codex/auth.json}
mkdir -p "$GOAL_HOME/.codex" "$G/scratch"
[ -e "$GOAL_HOME/.codex/auth.json" ] || ln -s "$CODEX_AUTH" "$GOAL_HOME/.codex/auth.json"
[ -e "$GOAL_HOME/.codex/config.toml" ] || cat > "$GOAL_HOME/.codex/config.toml" <<TOML
# The working session's settings (the copies and the rivals' brain run with --ignore-user-config and do not read this).
model = "${GOAL_MODEL:-gpt-6-luna}"
model_reasoning_effort = "low"
approval_policy = "never"
sandbox_mode = "workspace-write"
check_for_update_on_startup = false

[projects."$G/scratch"]
trust_level = "trusted"
TOML
if [ -n "${GOAL_PYTHONUSERBASE:-}" ] && ! grep -q shell_environment_policy "$GOAL_HOME/.codex/config.toml"; then
  printf '\n[shell_environment_policy]\nset = { PYTHONUSERBASE = "%s" }\n' "$GOAL_PYTHONUSERBASE" >> "$GOAL_HOME/.codex/config.toml"
fi
echo "Codex home for the goal benchmark: $GOAL_HOME"
