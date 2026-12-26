import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "."

// The array in use: what it looks like, how it is doing and what can be done with it.
Rectangle {
    id: panel
    required property var launcher
    property bool wide: false        // on top of the demos instead of beside them
    readonly property bool hasSetup: launcher.selected.length > 0
    readonly property bool several: launcher.selected.length > 1
    readonly property bool ready: launcher.status.startsWith("Ready")
    implicitHeight: top.height + details.height + 64  // without overlaps
    signal findRequested()
    signal webRequested(Item button)
    signal firmwareRequested()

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
        offsetY: panel.wide ? (list.visible ? list.height / 2 : 0) : (top.height - details.height) / 2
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
        spacing: 16
        RowLayout {
            Image { source: "../common/img/espargos_logo.svg"; sourceSize.height: 80; Layout.preferredHeight: 40; Layout.fillWidth: true; Layout.preferredWidth: 200; Layout.maximumWidth: 200; fillMode: Image.PreserveAspectFit; horizontalAlignment: Image.AlignLeft; mipmap: true; Layout.leftMargin: -13 }
            Item { Layout.fillWidth: true }
            LauncherButton {
                objectName: "update"
                readonly property string state: panel.launcher.update.state
                readonly property bool available: state === "available"
                enabled: !panel.launcher.kiosk && (available || state === "current" || state === "unknown")
                text: available ? "Update available" : state === "current" ? "Up to date ✓" : state === "unknown" ? "No update info" : "Checking …"
                flat: !available
                font.pixelSize: 14
                leftPadding: 10; rightPadding: 10; topInset: 0; bottomInset: 0
                Layout.preferredHeight: 32
                Material.foreground: available ? Theme.accent : Theme.muted
                onClicked: available ? panel.launcher.openDownloadPage() : panel.launcher.check_for_update()
                ToolTip.visible: hovered || visualFocus
                ToolTip.delay: 400
                ToolTip.text: "This is version " + panel.launcher.version + ". " + (available ? "Version " + panel.launcher.update.version + " is available. Click to open the download page"
                    : state === "current" ? "There is no newer one. Click to check again" : "Could not ask espargos.net for a newer one. Click to try again")
            }
        }
        Flickable {
            id: list
            objectName: "arrayList"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(chips.height, panel.wide ? 90 : panel.height * 0.35)
            visible: panel.launcher.setupNames.length > 0
            contentHeight: chips.height
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height
            clip: true
            ScrollBar.vertical: ScrollBar { }
            Flow {
                id: chips
                width: list.width
                spacing: 6
                Repeater {
                    model: panel.launcher.setupNames
                    ArrayChip {
                        required property int index
                        required property string modelData
                        text: modelData
                        selected: panel.launcher.selected.includes(index)
                        onChosen: panel.launcher.select(index)
                        onToggled: panel.launcher.toggle(index)
                    }
                }
            }
        }
    }

    // Without the usual margins, because there can be several rows in a small window
    component PanelButton: LauncherButton { topInset: 0; bottomInset: 0; height: 42 }

    ColumnLayout {
        id: details
        anchors { left: parent.left; bottom: parent.bottom; margins: 24 }
        width: panel.wide ? Math.min(400, panel.width * 0.5) : panel.width - 48
        spacing: 4
        Text {
            Layout.fillWidth: true
            text: panel.hasSetup ? panel.launcher.title : panel.launcher.searching ? "Hello!" : "Let's find your array"
            color: Theme.text
            font { pixelSize: panel.several ? 24 : 34; bold: true }
            wrapMode: panel.several ? Text.Wrap : Text.NoWrap
            maximumLineCount: 2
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
        RowLayout {
            enabled: panel.several
            spacing: 10
            Switch {
                objectName: "sharedClock"
                text: "Shared clock"
                font.pixelSize: 16
                leftPadding: 0
                checked: panel.launcher.sharedClock
                onToggled: panel.launcher.sharedClock = checked
            }
            Text {
                Layout.fillWidth: true
                text: !panel.several ? "Needs several arrays" : panel.launcher.sharedClock ? "Clock cables connect all of them" : "Each array has its own clock"
                color: Theme.muted
                font.pixelSize: 15
                wrapMode: Text.WordWrap
            }
        }
        ScanProgress { Layout.fillWidth: true; Layout.topMargin: 8; visible: !panel.hasSetup; launcher: panel.launcher }
        Flow {
            Layout.fillWidth: true
            Layout.topMargin: 12
            spacing: 8
            PanelButton {
                enabled: !panel.launcher.kiosk
                text: !panel.hasSetup && panel.launcher.found.length > 0 ? "Choose array" : "Find arrays"
                highlighted: true
                onClicked: panel.findRequested()
            }
            PanelButton {
                id: web
                enabled: panel.launcher.webInterfaces.length > 0
                text: "Web interface"
                onClicked: panel.webRequested(web)
            }
            PanelButton {
                objectName: "firmware"
                readonly property string state: panel.launcher.firmware.state
                readonly property bool available: state === "available"
                enabled: panel.hasSetup && !panel.launcher.kiosk
                text: available ? "Firmware update" : state === "current" ? "Firmware up to date" : state === "checking" ? "Checking firmware …" : "No firmware info"
                flat: !available
                Material.foreground: available ? Theme.accent : Theme.muted
                onClicked: panel.firmwareRequested()
            }
            PanelButton {
                enabled: panel.hasSetup && !panel.launcher.kiosk
                text: copied.running ? "Copied ✓" : "Copy YAML"
                flat: true
                onClicked: { panel.launcher.copySetup(); copied.restart() }
                Timer { id: copied; interval: 1500 }
            }
        }
    }
}
