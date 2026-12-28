#!/bin/bash
# Test the installed launcher with a real window, after test.sh
set -eo pipefail

demos=$("$BUNDLED_PYTHON" -c 'import pyespargos_demos; print(list(pyespargos_demos.__path__)[0])')
export PYTHONPATH="$demos:$PWD/test-tools"
# "Keyboard navigation" in the system settings: without it, Tab skips buttons in all apps
defaults write NSGlobalDomain AppleKeyboardUIMode -int 2
result=0
QT_QPA_PLATFORM=cocoa "$BUNDLED_PYTHON" -m pytest -q -rs -p no:cacheprovider installed-tests/test_launcher_window.py -k "$([ "$RUNNER_ARCH" = X64 ] && echo "3d_view or dragging")" > window.log 2>&1 || result=$?
cat window.log
echo "::$([ $result = 0 ] && echo notice || echo warning) title=Tests with a real window::$(tail -n 8 window.log | sed 's/%/%25/g' | awk '{printf "%s%%0A", $0}')"
exit $result
