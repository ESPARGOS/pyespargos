import QtQuick
import "."

// How far the search is. Keeps its place when there is none.
Rectangle {
    id: bar
    required property var launcher
    implicitHeight: 4
    radius: 2
    color: Theme.border
    opacity: launcher.searching ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: 250 } }
    Rectangle {
        height: parent.height
        width: parent.width * bar.launcher.scan.progress
        radius: 2
        color: Theme.accent
        Behavior on width { enabled: bar.launcher.searching; NumberAnimation { duration: 200 } }
    }
}
