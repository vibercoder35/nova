#!/bin/sh
# Run the app against the engine in this checkout (development). Needs the .NET 8 SDK and a Python with numpy + Pillow.
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export PATH="$PATH:$HOME/.dotnet" DOTNET_ROOT="${DOTNET_ROOT:-$HOME/.dotnet}" DOTNET_CLI_TELEMETRY_OPTOUT=1
PY="${GX80_PYTHON:-$REPO/.venv/bin/python}"
[ -x "$PY" ] || PY=python3
# Quote the Python path so spaces stay inside the first argument (the app parses single and double quotes).
shquote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
export GX80_ENGINE_CMD="$(shquote "$PY") -W ignore" GX80_ENGINE_DIR="$REPO/webcam/engine"
exec dotnet run --project "$HERE" -c Release -- "$@"
