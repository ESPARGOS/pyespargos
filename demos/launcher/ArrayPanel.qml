import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

// The array in use: what it looks like, how it is doing and what can be done with it.
Rectangle {
    id: panel
    required property var launcher
    property bool wide: false        // on top of the demos instead of beside them
    readonly property bool hasSetup: launcher.currentSetup >= 0
    readonly property bool ready: launcher.status.startsWith("Ready")
    signal findRequested()
    signal webRequested(Item button)

    gradient: Gradient {
        GradientStop { position: 0; color: "#182a2b" }
        GradientStop { position: 1; color: Theme.panel }
    }
    clip: true

    ArrayView {
        id: view
        // Behind the texts, so that the waves can fill the panel
        anchors.fill: parent
        offsetX: panel.wide ? details.width / 2 - (panel.launcher.kiosk ? 22 : 0) : 0
        offsetY: panel.wide ? 0 : (top.height - details.height) / 2
        active: panel.launcher.running.name === undefined && Qt.application.state !== Qt.ApplicationHidden
        searching: panel.launcher.searching
        tiles: panel.hasSetup ? panel.launcher.tiles : [{board: "", host: "", x: 0, y: 0, columns: 4, rows: 2, rotation: 0, online: false}]
        labels: {
            const names = {}
            for (const tile of tiles) if (tile.host !== "") names[tile.board] = tile.name ? tile.name + "\n" + tile.host : tile.host
            return names
        }
        // The real board blinks along
        onBoardClicked: (board, host) => {
            blink(board)
            if (host !== "" && tiles.find(t => t.board === board)?.online) panel.launcher.blink(host)
        }
    }

    ColumnLayout {
        id: top
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 24 }
        width: panel.wide ? details.width : undefined
        spacing: 16
        Image { source: "../common/img/espargos_logo.svg"; sourceSize.height: 80; Layout.preferredHeight: 40; Layout.preferredWidth: 200; fillMode: Image.PreserveAspectFit; horizontalAlignment: Image.AlignLeft; mipmap: true; Layout.leftMargin: -13 }
        Flow {
            Layout.fillWidth: true
            Layout.maximumWidth: panel.wide ? details.width : -1
            visible: panel.launcher.setupNames.length > (panel.hasSetup ? 1 : 0)
            spacing: 6
            Repeater {
                model: panel.launcher.setupNames
                LauncherButton {
                    required property int index
                    required property string modelData
                    text: modelData
                    flat: index !== panel.launcher.currentSetup
                    onClicked: panel.launcher.select(index)
                }
            }
        }
    }

    ColumnLayout {
        id: details
        anchors { left: parent.left; bottom: parent.bottom; margins: 24 }
        width: panel.wide ? Math.min(400, panel.width * 0.5) : panel.width - 48
        spacing: 4
        Text {
            Layout.fillWidth: true
            text: panel.hasSetup ? panel.launcher.setupNames[panel.launcher.currentSetup] : panel.launcher.searching ? "Hello!" : "Let's find your array"
            color: Theme.text
            font { pixelSize: 34; bold: true }
            elide: Text.ElideRight
        }
        RowLayout {
            spacing: 10
            Rectangle {
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: 6
                width: 11; height: 11; radius: 6
                color: panel.ready ? Theme.accent : Theme.warning
                SequentialAnimation on opacity {
                    running: !panel.ready
                    alwaysRunToEnd: true
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.25; duration: 600 }
                    NumberAnimation { to: 1; duration: 600 }
                }
            }
            Text {
                Layout.fillWidth: true
                text: panel.launcher.status
                color: panel.ready ? Theme.muted : Theme.text
                font.pixelSize: 17
                wrapMode: Text.WordWrap
                maximumLineCount: 4
                elide: Text.ElideRight
            }
        }
        ScanProgress { Layout.fillWidth: true; Layout.topMargin: 8; visible: !panel.hasSetup; launcher: panel.launcher }
        Flow {
            Layout.fillWidth: true
            Layout.topMargin: 12
            spacing: 8
            LauncherButton {
                visible: !panel.launcher.kiosk
                text: !panel.hasSetup && panel.launcher.found.length > 0 ? "Choose array" : "Find arrays"
                highlighted: true
                onClicked: panel.findRequested()
            }
            LauncherButton {
                id: web
                visible: panel.hasSetup
                enabled: panel.launcher.webInterfaces.length > 0
                text: "Web interface"
                onClicked: panel.webRequested(web)
            }
            LauncherButton {
                visible: panel.hasSetup && !panel.launcher.kiosk
                text: copied.running ? "Copied ✓" : "Copy YAML"
                flat: true
                onClicked: { panel.launcher.copySetup(); copied.restart() }
                Timer { id: copied; interval: 1500 }
            }
        }
    }
}
