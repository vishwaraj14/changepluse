#!/bin/sh
# Starts the ChangePlus that is installed on this computer. Installs and downloads nothing.
#
# An editor that was not started from a terminal often has a shorter PATH, so the folders where uv
# and pip --user put commands are tried as well.

for program in \
    "$(command -v changeplus)" \
    "${UV_TOOL_BIN_DIR:+$UV_TOOL_BIN_DIR/changeplus}" \
    "${XDG_BIN_HOME:+$XDG_BIN_HOME/changeplus}" \
    "${HOME:+$HOME/.local/bin/changeplus}"
do
    case $program in
        /*) if [ -f "$program" ] && [ -x "$program" ]; then exec "$program" "$@"; fi ;;
    esac
done

cat >&2 <<'TEXT'
ChangePlus is not installed, or its command was not found. In a terminal, run:

    uv tool install "changeplus-dev[code-intelligence]"
    changeplus --version

Then start Claude Code again. Without uv, see
https://github.com/vishwaraj14/changepluse/blob/main/docs/installation.md
TEXT
exit 127
