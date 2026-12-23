#!/bin/zsh
# Builds dist/Kapowarr.app.  "./build.sh install" also copies it to /Applications.
set -euo pipefail
cd "${0:a:h}"
app=dist/Kapowarr.app
installed=/Applications/Kapowarr.app
venv=build/macos-venv

fail() { echo "$1" >&2; exit 1 }
version() { "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true }
stop_if_running() {
  if [[ "$1" == install ]] && pgrep -f "^$installed/" >/dev/null; then
    fail "Kapowarr is running. Quit it from the menu bar, then run ./build.sh install again."
  fi
}

[[ -z "${1:-}" || "$1" == install ]] || fail "Usage: ./build.sh [install]"
stop_if_running "${1:-}"
xcrun --find swiftc >/dev/null 2>&1 || fail "Apple's Command Line Tools are missing. Run: xcode-select --install"

# Use $PYTHON if it's set. Otherwise use the default Python if it's new enough,
# or else the newest one that is.
candidates=(python3 python3.{15,14,13,12})
if [[ -n "${PYTHON:-}" ]]; then candidates=($PYTHON); fi
python=
for candidate in $candidates; do
  if [[ "$(version $candidate)" == 3.(12|13|14|15) ]]; then python=$candidate; break; fi
done
if [[ -z "$python" && -n "${PYTHON:-}" ]]; then
  fail "$PYTHON isn't installed, or isn't Python 3.12 to 3.15."
fi
[[ -n "$python" ]] || fail "Python 3.12 to 3.15 is needed. Run: brew install python"

# Start over when the last build used another Python.
if [[ "$(version $venv/bin/python)" != "$(version $python)" ]]; then
  rm -rf $venv
  $python -m venv $venv
fi
$venv/bin/python -m pip install --quiet --disable-pip-version-check -r packaging/macos/requirements.txt
$venv/bin/python packaging/macos/build.py --skip-dmg

if [[ "${1:-}" == install ]]; then
  stop_if_running install
  rm -rf "$installed.new"
  ditto "$app" "$installed.new"
  rm -rf "$installed"
  mv "$installed.new" "$installed"
  echo "Installed $installed"
fi
