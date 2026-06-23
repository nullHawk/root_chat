#!/usr/bin/env bash
#
# install.sh - add a `root-chat` alias to your shell so you can launch lanchat
# from anywhere by typing:  root-chat [nickname]
#
# Safe to re-run: it replaces its own block instead of piling up duplicates.

set -e

ALIAS_NAME="root-chat"

# Absolute path to this script's directory, no matter where it's run from.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
TARGET="$SCRIPT_DIR/root_chat.py"

if [ ! -f "$TARGET" ]; then
    echo "error: cannot find root_chat.py next to install.sh ($TARGET)" >&2
    exit 1
fi

# Find a python interpreter.
PY="$(command -v python3 || command -v python || true)"
if [ -z "$PY" ]; then
    echo "error: python3 not found on your PATH" >&2
    exit 1
fi

chmod +x "$TARGET" 2>/dev/null || true

# Pick the rc file that matches the user's login shell.
shell_name="$(basename "${SHELL:-}")"
case "$shell_name" in
    zsh)  RC="$HOME/.zshrc" ;;
    bash) RC="$HOME/.bashrc" ;;
    *)
        if   [ -n "${ZSH_VERSION:-}" ]; then RC="$HOME/.zshrc"
        elif [ -f "$HOME/.zshrc" ];     then RC="$HOME/.zshrc"
        elif [ -f "$HOME/.bashrc" ];    then RC="$HOME/.bashrc"
        else RC="$HOME/.profile"
        fi
        ;;
esac

touch "$RC"

MARK_BEGIN="# >>> lanchat root-chat alias >>>"
MARK_END="# <<< lanchat root-chat alias <<<"

# Drop any block we added on a previous run (keeps this idempotent).
if grep -qF "$MARK_BEGIN" "$RC"; then
    tmp="$(mktemp)"
    sed "/$MARK_BEGIN/,/$MARK_END/d" "$RC" > "$tmp"
    mv "$tmp" "$RC"
fi

{
    echo "$MARK_BEGIN"
    echo "alias $ALIAS_NAME='$PY \"$TARGET\"'"
    echo "$MARK_END"
} >> "$RC"

echo "Added '$ALIAS_NAME' alias to $RC"
echo
echo "  Activate it now:  source \"$RC\""
echo "  (or just open a new terminal)"
echo
echo "  Then start chatting:  $ALIAS_NAME [nickname]"
