import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "."

// Which firmware the boards run, and the way to the published one: a newer one, the same again or an older one.
LauncherDialog {
    id: dialog
    required property var launcher
    readonly property var firmware: launcher.firmware
    readonly property bool installing: launcher.installing.text !== undefined

    width: Math.min(parent.width - 40, 760)
    title: "Firmware"
    closePolicy: installing ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside

    contentItem: ColumnLayout {
        spacing: 14
        ListView {
            id: list
            objectName: "firmwareList"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(contentHeight, dialog.parent.height - 370)
            clip: true
            spacing: 8
            boundsBehavior: Flickable.StopAtBounds
            model: dialog.firmware.boards.length
            ScrollBar.vertical: ScrollBar { }
            delegate: Rectangle {
                id: row
                required property int index
                readonly property var board: dialog.firmware.boards[index] ?? {host: "", name: "", state: "", text: "", installed: "", channel: "", page: ""}
                width: ListView.view.width
                height: texts.implicitHeight + 24
                radius: 10
                color: Theme.raised
                border { width: 1; color: Theme.border }
                RowLayout {
                    anchors { fill: parent; leftMargin: 14; rightMargin: 10 }
                    spacing: 8
                    ColumnLayout {
                        id: texts
                        Layout.fillWidth: true
                        spacing: 2
                        Text { Layout.fillWidth: true; text: row.board.name === row.board.host ? row.board.host : row.board.name + "  ·  " + row.board.host; color: Theme.text; font { pixelSize: 17; bold: true } elide: Text.ElideRight }
                        Text { Layout.fillWidth: true; visible: text !== ""; text: row.board.installed; color: Theme.muted; font.pixelSize: 15; wrapMode: Text.WordWrap }
                        Text { objectName: "channel:" + row.board.name; Layout.fillWidth: true; visible: row.board.channel !== ""; text: "Channel: " + row.board.channel; color: Theme.muted; font.pixelSize: 15; elide: Text.ElideRight }
                        Text {
                            Layout.fillWidth: true
                            text: row.board.text + (row.board.state === "current" ? " ✓" : "")
                            color: ["available", "newer", "current"].includes(row.board.state) ? Theme.accent : row.board.state === "unknown" ? Theme.warning : Theme.muted
                            font.pixelSize: 15
                            wrapMode: Text.WordWrap
                        }
                    }
                    LauncherButton {
                        objectName: "updatePage:" + row.board.name
                        text: "Update page"
                        enabled: row.board.page !== "" && !dialog.installing
                        onClicked: dialog.launcher.openUpdatePage(row.board.page)
                    }
                }
            }
        }
        Text {
            objectName: "firmwareText"
            Layout.fillWidth: true
            text: dialog.installing ? dialog.launcher.installing.text + " Keep the array powered."
                : dialog.firmware.obstacle !== "" ? dialog.firmware.obstacle
                : dialog.firmware.state === "available" ? "The array restarts and keeps its settings."
                : dialog.firmware.state === "newer" ? "The older firmware may reset settings, including the network address." : ""
            color: !dialog.installing && dialog.firmware.obstacle !== "" ? Theme.warning : Theme.text
            font.pixelSize: 16
            wrapMode: Text.WordWrap
        }
        // Keeps its place when there is nothing to do
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 6
            radius: 3
            color: Theme.border
            opacity: dialog.installing ? 1 : 0
            Rectangle {
                objectName: "installProgress"
                width: parent.width * (dialog.launcher.installing.progress ?? 0)
                height: parent.height
                radius: 3
                color: Theme.accent
            }
        }
    }

    footer: Item {
        implicitHeight: 66
        Row {
            anchors { right: parent.right; rightMargin: 24; top: parent.top }
            spacing: 8
            LauncherButton { text: "Check again"; flat: true; enabled: !dialog.installing && dialog.firmware.state !== "checking"; onClicked: dialog.launcher.checkFirmware() }
            LauncherButton { text: "Close"; flat: true; enabled: !dialog.installing; onClicked: dialog.close() }
            LauncherButton {
                objectName: "installFirmware"
                text: dialog.installing ? "Installing …" : dialog.firmware.state === "current" ? "Install again" : dialog.firmware.state === "newer" ? "Downgrade" : "Update now"
                highlighted: dialog.firmware.state !== "current" && dialog.firmware.state !== "newer"
                enabled: !dialog.installing && dialog.firmware.installable && dialog.firmware.obstacle === ""
                onClicked: dialog.launcher.updateFirmware()
            }
        }
    }
}
