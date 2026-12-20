#!/bin/sh
# Tests for app/run-dev.sh and webcam/app/run-dev.sh. Uses fake dotnet/python/app files in a temp tree.
set -u
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
FAILED=0

pass() { printf 'ok   %s\n' "$1"; }
fail() { printf 'FAIL %s\n' "$1"; FAILED=$((FAILED + 1)); }

for f in "$ROOT/app/run-dev.sh" "$ROOT/webcam/app/run-dev.sh"; do
    if sh -n "$f"; then pass "syntax: $f"; else fail "syntax: $f"; fi
done

mkdir -p "$TMP/bin-ok" "$TMP/bin-fail" "$TMP/home" "$TMP/repo with space/.venv/bin" "$TMP/.venv/bin"
cat > "$TMP/bin-ok/dotnet" <<'EOF'
#!/bin/sh
{
  printf 'DOTNET_ARGS=%s\n' "$*"
  printf 'ENGINE_CMD=%s\n' "${GX80_ENGINE_CMD-}"
  printf 'ENGINE_DIR=%s\n' "${GX80_ENGINE_DIR-}"
  printf 'DOTNET_ROOT_LINE=%s\n' "${DOTNET_ROOT-}"
  printf 'PATH_LINE=%s\n' "$PATH"
  for a in "$@"; do printf 'ARG=%s\n' "$a"; done
} > "$FAKE_DOTNET_OUT"
exit 0
EOF
cat > "$TMP/bin-fail/dotnet" <<'EOF'
#!/bin/sh
echo "error CS0000: fake build failure"
exit 1
EOF
chmod +x "$TMP/bin-ok/dotnet" "$TMP/bin-fail/dotnet"

# A decoy .venv one level above the repo: the old scripts picked this one by mistake.
printf '#!/bin/sh\nexit 0\n' > "$TMP/.venv/bin/python"
chmod +x "$TMP/.venv/bin/python"

# ---------------------------------------------------------------- app/run-dev.sh
REPO="$TMP/repo with space"
mkdir -p "$REPO/app/bin/Release/net8.0"
cp "$ROOT/app/run-dev.sh" "$REPO/app/run-dev.sh"
printf '#!/bin/sh\nexit 0\n' > "$REPO/.venv/bin/python"
chmod +x "$REPO/.venv/bin/python"
cat > "$REPO/app/bin/Release/net8.0/NOVA-Installer" <<'EOF'
#!/bin/sh
{
  printf 'APP_RAN=1\n'
  printf 'ENGINE_CMD=%s\n' "${GX80_ENGINE_CMD-}"
  printf 'ENGINE_DIR=%s\n' "${GX80_ENGINE_DIR-}"
  printf 'DOTNET_ROOT_LINE=%s\n' "${DOTNET_ROOT-}"
  printf 'PATH_LINE=%s\n' "$PATH"
  printf 'AUTOSTART=%s\n' "${GX80_AUTOSTART-}"
} > "$FAKE_APP_OUT"
EOF
chmod +x "$REPO/app/bin/Release/net8.0/NOVA-Installer"

FAKE_APP_OUT="$TMP/app-ok.out"; export FAKE_APP_OUT
export FAKE_DOTNET_OUT="$TMP/dotnet-ok.out"
DOTNET_ROOT= HOME="$TMP/home" PATH="$TMP/bin-ok:$PATH" sh "$REPO/app/run-dev.sh" > "$TMP/app-ok.log" 2>&1
rc=$?
if [ "$rc" -eq 0 ]; then pass "app/run-dev.sh builds and starts"; else fail "app/run-dev.sh builds and starts (rc=$rc)"; fi
grep -Fx 'APP_RAN=1' "$FAKE_APP_OUT" >/dev/null 2>&1 && pass "app/run-dev.sh starts the app" || fail "app/run-dev.sh starts the app"
CMD=$(sed -n 's/^ENGINE_CMD=//p' "$FAKE_APP_OUT")
if python3 - "$CMD" "$REPO/.venv/bin/python" <<'PY'
import shlex, sys
parts = shlex.split(sys.argv[1])
assert parts[0] == sys.argv[2], parts
assert parts[1:] == ["-W", "ignore", "-m", "gx80inst"], parts
PY
then pass "app/run-dev.sh picks repo .venv and quotes paths with spaces"; else fail "app/run-dev.sh picks repo .venv and quotes paths with spaces (got: $CMD)"; fi
if [ "$(sed -n 's/^ENGINE_DIR=//p' "$FAKE_APP_OUT")" = "$REPO/installer" ]; then
    pass "app/run-dev.sh sets GX80_ENGINE_DIR"
else
    fail "app/run-dev.sh sets GX80_ENGINE_DIR"
fi
if [ -z "$(sed -n 's/^DOTNET_ROOT_LINE=//p' "$FAKE_APP_OUT")" ]; then
    pass "app/run-dev.sh does not export a nonexistent HOME/.dotnet as DOTNET_ROOT"
else
    fail "app/run-dev.sh does not export a nonexistent HOME/.dotnet as DOTNET_ROOT"
fi
if grep -F "$TMP/home/.dotnet" "$FAKE_APP_OUT" >/dev/null; then
    fail "app/run-dev.sh does not add a nonexistent HOME/.dotnet to PATH"
else
    pass "app/run-dev.sh does not add a nonexistent HOME/.dotnet to PATH"
fi

FAKE_APP_OUT="$TMP/app-dotnetroot.out"; export FAKE_APP_OUT
FAKE_DOTNET_OUT="$TMP/dotnet-root.out"; export FAKE_DOTNET_OUT
DOTNET_ROOT="$TMP/custom-dotnet" HOME="$TMP/home" PATH="$TMP/bin-ok:$PATH" sh "$REPO/app/run-dev.sh" > "$TMP/app-dotnetroot.log" 2>&1
rc=$?
if [ "$rc" -eq 0 ] && [ "$(sed -n 's/^DOTNET_ROOT_LINE=//p' "$FAKE_APP_OUT")" = "$TMP/custom-dotnet" ]; then
    pass "app/run-dev.sh preserves an existing DOTNET_ROOT"
else
    fail "app/run-dev.sh preserves an existing DOTNET_ROOT (rc=$rc, got: $(sed -n 's/^DOTNET_ROOT_LINE=//p' "$FAKE_APP_OUT"))"
fi

FAKE_APP_OUT="$TMP/app-demo.out"; export FAKE_APP_OUT
FAKE_DOTNET_OUT="$TMP/dotnet-demo.out"; export FAKE_DOTNET_OUT
DOTNET_ROOT= HOME="$TMP/home" PATH="$TMP/bin-ok:$PATH" sh "$REPO/app/run-dev.sh" demo > "$TMP/app-demo.log" 2>&1
grep -Fx 'AUTOSTART=demo' "$FAKE_APP_OUT" >/dev/null 2>&1 && pass "app/run-dev.sh demo sets GX80_AUTOSTART" || fail "app/run-dev.sh demo sets GX80_AUTOSTART"

rm -f "$TMP/app-fail.out"
FAKE_APP_OUT="$TMP/app-fail.out"; export FAKE_APP_OUT
FAKE_DOTNET_OUT="$TMP/dotnet-fail.out"; export FAKE_DOTNET_OUT
if DOTNET_ROOT= HOME="$TMP/home" PATH="$TMP/bin-fail:$PATH" sh "$REPO/app/run-dev.sh" > "$TMP/app-fail.log" 2>&1; then
    fail "app/run-dev.sh returns non-zero when dotnet build fails"
else
    pass "app/run-dev.sh returns non-zero when dotnet build fails"
fi
grep -q 'error CS0000' "$TMP/app-fail.log" && pass "app/run-dev.sh shows the dotnet build error" || fail "app/run-dev.sh shows the dotnet build error"
if [ -e "$TMP/app-fail.out" ]; then fail "app/run-dev.sh does not start the app after a failed build"; else pass "app/run-dev.sh does not start the app after a failed build"; fi

# ---------------------------------------------------------------- webcam/app/run-dev.sh (path without spaces)
WREPO="$TMP/webrepo"
mkdir -p "$WREPO/webcam/app" "$WREPO/webcam/engine" "$WREPO/.venv/bin"
cp "$ROOT/webcam/app/run-dev.sh" "$WREPO/webcam/app/run-dev.sh"
printf '#!/bin/sh\nexit 0\n' > "$WREPO/.venv/bin/python"
chmod +x "$WREPO/.venv/bin/python"

FAKE_DOTNET_OUT="$TMP/webcam-ok.out"; export FAKE_DOTNET_OUT
DOTNET_ROOT= HOME="$TMP/home" PATH="$TMP/bin-ok:$PATH" sh "$WREPO/webcam/app/run-dev.sh" first "two words" > "$TMP/webcam-ok.log" 2>&1
rc=$?
if [ "$rc" -eq 0 ]; then pass "webcam/app/run-dev.sh runs dotnet"; else fail "webcam/app/run-dev.sh runs dotnet (rc=$rc)"; fi
if [ -z "$(sed -n 's/^DOTNET_ROOT_LINE=//p' "$FAKE_DOTNET_OUT")" ]; then
    pass "webcam/app/run-dev.sh does not export a nonexistent HOME/.dotnet as DOTNET_ROOT"
else
    fail "webcam/app/run-dev.sh does not export a nonexistent HOME/.dotnet as DOTNET_ROOT"
fi
if grep -F "$TMP/home/.dotnet" "$FAKE_DOTNET_OUT" >/dev/null; then
    fail "webcam/app/run-dev.sh does not add a nonexistent HOME/.dotnet to PATH"
else
    pass "webcam/app/run-dev.sh does not add a nonexistent HOME/.dotnet to PATH"
fi

FAKE_DOTNET_OUT="$TMP/webcam-dotnetroot.out"; export FAKE_DOTNET_OUT
DOTNET_ROOT="$TMP/custom-dotnet" HOME="$TMP/home" PATH="$TMP/bin-ok:$PATH" sh "$WREPO/webcam/app/run-dev.sh" > "$TMP/webcam-dotnetroot.log" 2>&1
rc=$?
if [ "$rc" -eq 0 ] && [ "$(sed -n 's/^DOTNET_ROOT_LINE=//p' "$FAKE_DOTNET_OUT")" = "$TMP/custom-dotnet" ]; then
    pass "webcam/app/run-dev.sh preserves an existing DOTNET_ROOT"
else
    fail "webcam/app/run-dev.sh preserves an existing DOTNET_ROOT (rc=$rc, got: $(sed -n 's/^DOTNET_ROOT_LINE=//p' "$FAKE_DOTNET_OUT"))"
fi
FAKE_DOTNET_OUT="$TMP/webcam-ok.out"; export FAKE_DOTNET_OUT
WCMD=$(sed -n 's/^ENGINE_CMD=//p' "$FAKE_DOTNET_OUT")
if python3 - "$WCMD" "$WREPO/.venv/bin/python" <<'PY'
import shlex, sys
parts = shlex.split(sys.argv[1])
assert parts[0] == sys.argv[2], parts
assert parts[1:] == ["-W", "ignore"], parts
PY
then pass "webcam/app/run-dev.sh picks repo .venv and quotes paths"; else fail "webcam/app/run-dev.sh picks repo .venv and quotes paths (got: $WCMD)"; fi
if [ "$(sed -n 's/^ENGINE_DIR=//p' "$FAKE_DOTNET_OUT")" = "$WREPO/webcam/engine" ]; then
    pass "webcam/app/run-dev.sh sets GX80_ENGINE_DIR"
else
    fail "webcam/app/run-dev.sh sets GX80_ENGINE_DIR"
fi
grep -Fx "ARG=$WREPO/webcam/app" "$FAKE_DOTNET_OUT" >/dev/null && pass "webcam/app/run-dev.sh passes the project path" || fail "webcam/app/run-dev.sh passes the project path"
grep -Fx 'ARG=two words' "$FAKE_DOTNET_OUT" >/dev/null && pass "webcam/app/run-dev.sh keeps app arguments with spaces" || fail "webcam/app/run-dev.sh keeps app arguments with spaces"

# ---------------------------------------------------------------- webcam/app/run-dev.sh (path with spaces)
WSREPO="$TMP/web repo with space"
mkdir -p "$WSREPO/webcam/app" "$WSREPO/webcam/engine" "$WSREPO/.venv/bin"
cp "$ROOT/webcam/app/run-dev.sh" "$WSREPO/webcam/app/run-dev.sh"
printf '#!/bin/sh\nexit 0\n' > "$WSREPO/.venv/bin/python"
chmod +x "$WSREPO/.venv/bin/python"

FAKE_DOTNET_OUT="$TMP/webcam-space.out"; export FAKE_DOTNET_OUT
DOTNET_ROOT= HOME="$TMP/home" PATH="$TMP/bin-ok:$PATH" sh "$WSREPO/webcam/app/run-dev.sh" > "$TMP/webcam-space.log" 2>&1
rc=$?
if [ "$rc" -eq 0 ]; then pass "webcam/app/run-dev.sh works with spaces in the repo path"; else fail "webcam/app/run-dev.sh works with spaces in the repo path (rc=$rc)"; fi
SCMD=$(sed -n 's/^ENGINE_CMD=//p' "$FAKE_DOTNET_OUT")
if python3 - "$SCMD" "$WSREPO/.venv/bin/python" <<'PY'
import shlex, sys
parts = shlex.split(sys.argv[1])
assert parts[0] == sys.argv[2], parts
assert parts[1:] == ["-W", "ignore"], parts
PY
then pass "webcam/app/run-dev.sh quotes a Python path with spaces" ; else fail "webcam/app/run-dev.sh quotes a Python path with spaces (got: $SCMD)" ; fi
if [ "$(sed -n 's/^ENGINE_DIR=//p' "$FAKE_DOTNET_OUT")" = "$WSREPO/webcam/engine" ]; then
    pass "webcam/app/run-dev.sh sets GX80_ENGINE_DIR with a spaced repo path"
else
    fail "webcam/app/run-dev.sh sets GX80_ENGINE_DIR with a spaced repo path"
fi
grep -Fx "ARG=$WSREPO/webcam/app" "$FAKE_DOTNET_OUT" >/dev/null && pass "webcam/app/run-dev.sh passes a spaced project path intact" || fail "webcam/app/run-dev.sh passes a spaced project path intact"

if [ "$FAILED" -eq 0 ]; then echo "ALL PASS"; else echo "$FAILED FAILED"; fi
[ "$FAILED" -eq 0 ]
