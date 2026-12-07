# env.sh — settings for ./testrun.sh (a second instance from this checkout).
# Sourced by testrun.sh; edit here instead of exporting variables by hand.

# Do not use 8780 (default) or 35000 (the installed server).
export C4AI_DEV_PORT=18780
export C4AI_DEV_HOST=0.0.0.0

# Own data dir: never share devices.json/sessions with the installed server.
export C4AI_DEV_DATA_DIR="$HOME/.clicker4ai-dev"

# Folders this instance's devices may reach (allowed_roots).
export C4AI_DEV_ROOT="$HOME/devop"

# tmux session name used by start/stop/status.
export C4AI_DEV_SESSION=clicker4ai-dev
