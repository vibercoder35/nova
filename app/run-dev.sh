#!/bin/sh
# Developer launcher: builds the app and runs it against the installer in this checkout.
#   ./run-dev.sh          real installer (needs the camera)
#   ./run-dev.sh demo     simulated camera and card: nothing is read or written
if [ -x "$HOME/.dotnet/dotnet" ]; then
    case ":${PATH}:" in *":$HOME/.dotnet:"*) ;; *) PATH="$HOME/.dotnet:$PATH" ;; esac
    if [ -z "${DOTNET_ROOT:-}" ]; then DOTNET_ROOT="$HOME/.dotnet"; fi
    export PATH DOTNET_ROOT
fi
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
if ! dotnet build -c Release "$HERE"; then
    echo "dotnet build failed" >&2
    exit 1
fi
export GX80_ENGINE_DIR="$REPO/installer"
if [ -x "$REPO/.venv/bin/python" ]; then PY="$REPO/.venv/bin/python"; else PY=python3; fi
# Quote the Python path so spaces stay inside the first argument (the app parses single and double quotes).
shquote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
export GX80_ENGINE_CMD="$(shquote "$PY") -W ignore -m gx80inst"
[ "$1" = demo ] && export GX80_AUTOSTART=demo
exec "$HERE/bin/Release/net8.0/NOVA-Installer"
