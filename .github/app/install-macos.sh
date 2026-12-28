#!/bin/bash
# Install the app from the disk image and start it
set -eo pipefail

exec > >(tee "$RUNNER_TEMP/install.log") 2>&1
hdiutil attach -nobrowse -readonly -mountpoint "$RUNNER_TEMP/image" bundles/*-"$([ "$RUNNER_ARCH" = ARM64 ] && echo Apple-Silicon || echo Intel)".dmg
cp -R "$RUNNER_TEMP/image/ESPARGOS Launcher.app" "$RUNNER_TEMP/image/Applications/"
hdiutil detach "$RUNNER_TEMP/image"
app="/Applications/ESPARGOS Launcher.app"
codesign --verify --strict --verbose "$app"
"$app/Contents/MacOS/ESPARGOS Launcher" --help
# Qt refuses the camera if something is missing in the app
"$app/Contents/MacOS/python" -c 'from PyQt6.QtCore import *; status = QCoreApplication([]).checkPermission(QCameraPermission()); print(status); assert status != Qt.PermissionStatus.Denied'
# The window has to stay open until the time is over
env -u QT_QPA_PLATFORM open "$app"
sleep 20
cat ~/Library/Logs/"ESPARGOS Launcher.log"
pkill -f "$app/Contents/MacOS/ESPARGOS Launcher"
echo "BUNDLED_PYTHON=$app/Contents/MacOS/python" >> "$GITHUB_ENV"
