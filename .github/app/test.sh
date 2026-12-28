#!/bin/bash
# Test the installed launcher and its demos without a window
set -eo pipefail

python -m pip install --target test-tools pytest pytest-xdist pytest-github-actions-annotate-failures
cp -r "$GITHUB_WORKSPACE/tests" installed-tests
demos=$("$BUNDLED_PYTHON" -c 'import pyespargos_demos; print(list(pyespargos_demos.__path__)[0])')
export PYTHONPATH=$(python -c 'import os, sys; print(os.pathsep.join(map(os.path.abspath, sys.argv[1:])))' "$demos" test-tools)
# To find updates
"$BUNDLED_PYTHON" -c 'from PyQt6.QtNetwork import QSslSocket; assert QSslSocket.supportsSsl()'
"$BUNDLED_PYTHON" -m pytest -q -p no:cacheprovider -n auto --dist worksteal installed-tests/test_launcher.py installed-tests/test_launcher_window.py
