import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "."

ApplicationWindow {
    id: window
    required property var launcher
    readonly property bool upright: width < 900 || width < height
    readonly property bool demoRunning: launcher.running.name !== undefined

    visible: true
    width: 1280
    height: 820
    minimumWidth: 560
    minimumHeight: 560
    visibility: launcher.kiosk ? ApplicationWindow.FullScreen : ApplicationWindow.Windowed
    title: "ESPARGOS"
    color: Theme.background

    Material.theme: Material.Dark
    Material.accent: Theme.accent
    Material.primary: Theme.accent
    Material.background: Theme.raised

    Shortcut { sequence: "F11"; enabled: !window.launcher.kiosk; onActivated: window.visibility = window.visibility === ApplicationWindow.FullScreen ? ApplicationWindow.Windowed : ApplicationWindow.FullScreen }

    // A kit has one web interface per board
    function openWebInterface(button) {
        if (launcher.webInterfaces.length === 1)
            launcher.openWebInterface(launcher.webInterfaces[0].host)
        else
            webMenu.popup(button, 0, button.height + 4)
    }
    // Ask before taking the array away from somebody
    function start(demo) {
        if (launcher.usedBy === "") return launcher.launch(demo.id)
        busyDialog.demo = demo
        busyDialog.usedBy = launcher.usedBy
        busyDialog.open()
    }
    Menu {
        id: webMenu
        objectName: "webMenu"
        width: 300
        Repeater {
            model: window.launcher.webInterfaces
            MenuItem {
                required property var modelData
                text: modelData.name === modelData.host ? modelData.host : modelData.name + "  ·  " + modelData.host
                onTriggered: window.launcher.openWebInterface(modelData.host)
            }
        }
    }

    ArrayPanel {
        id: panel
        launcher: window.launcher
        wide: window.upright
        x: 0; y: 0
        width: wide ? window.width : Math.max(360, Math.min(560, window.width * 0.31))
        height: wide ? Math.max(Math.min(330, window.height * 0.42), implicitHeight) : window.height
        onFindRequested: findDialog.open()
        onWebRequested: button => window.openWebInterface(button)
        onFirmwareRequested: firmwareDialog.open()
    }

    Flickable {
        id: list
        objectName: "demoList"
        anchors { left: window.upright ? parent.left : panel.right; right: parent.right; top: window.upright ? panel.bottom : parent.top; bottom: parent.bottom }
        contentHeight: groups.height + 40
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        ScrollBar.vertical: ScrollBar { }

        // Keep the focused card in view for keyboard users
        function reveal(item) {
            const top = item.mapToItem(groups, 0, 0).y
            if (top < contentY) contentY = Math.max(0, top - 30)
            else if (top + item.height + 40 > contentY + height) contentY = top + item.height + 40 - height
        }

        Column {
            id: groups
            x: 24; y: 18
            width: list.width - 48
            spacing: 20
            Repeater {
                model: window.launcher.groups
                Column {
                    id: group
                    required property var modelData
                    width: parent.width
                    spacing: 10
                    RowLayout {
                        width: parent.width
                        spacing: 12
                        Text { Layout.alignment: Qt.AlignBaseline; text: group.modelData.name; color: Theme.text; font { pixelSize: 22; bold: true } }
                        Text { Layout.fillWidth: true; Layout.alignment: Qt.AlignBaseline; text: group.modelData.subtitle; color: Theme.muted; font.pixelSize: 15; wrapMode: Text.WordWrap }
                    }
                    Grid {
                        id: grid
                        readonly property int count: Math.max(1, Math.floor((width + spacing) / (250 + spacing)))
                        readonly property real cell: Math.floor((width - (count - 1) * spacing) / count)
                        width: parent.width
                        columns: count
                        spacing: 10
                        // As high as the longest text of the group needs
                        readonly property real cellHeight: Math.max(84, ...children.map(card => card.implicitHeight))
                        Repeater {
                            model: group.modelData.demos
                            DemoCard {
                                required property var modelData
                                objectName: "demo:" + modelData.id
                                width: grid.cell
                                height: grid.cellHeight
                                demo: modelData
                                obstacle: window.launcher.obstacles[modelData.id]
                                arrayOnline: window.launcher.online
                                onActiveFocusChanged: if (activeFocus) list.reveal(this)
                                customized: window.launcher.customized.includes(modelData.id)
                                onLaunched: window.start(modelData)
                                onConfigured: settingsDialog.show(modelData)
                                onExplained: { hintDialog.demo = modelData; hintDialog.open() }
                            }
                        }
                    }
                }
            }
        }
    }
    // There is more below
    Rectangle {
        anchors { left: list.left; right: list.right; bottom: list.bottom }
        height: 48
        opacity: list.atYEnd ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: 200 } }
        gradient: Gradient {
            GradientStop { position: 0; color: "#0011191e" }
            GradientStop { position: 1; color: Theme.background }
        }
    }

    LauncherButton {
        visible: window.launcher.kiosk
        anchors { right: parent.right; top: parent.top; margins: 8 }
        width: 44
        leftPadding: 0; rightPadding: 0
        text: "✕"
        Accessible.name: "Exit"
        onClicked: exitDialog.open()
    }

    // While a demo has the array
    Rectangle {
        id: runningView
        objectName: "runningView"
        property var shown: ({})
        readonly property var current: window.launcher.running
        onCurrentChanged: if (current.name !== undefined) shown = current
        anchors.fill: parent
        opacity: window.demoRunning ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 220 } }
        color: "#f211191e"
        MouseArea { anchors.fill: parent; hoverEnabled: true; onWheel: wheel => wheel.accepted = true }
        Repeater {
            model: 4
            Rectangle {
                required property int index
                property real progress: 0
                anchors.centerIn: runningIcon
                width: 130 + progress * 520
                height: width
                radius: width / 2
                color: "transparent"
                border { width: 2; color: Theme.accent }
                opacity: 0.4 * (1 - progress)
                SequentialAnimation on progress {
                    running: window.demoRunning && window.active
                    PauseAnimation { duration: index * 900 }
                    NumberAnimation { from: 0; to: 1; duration: 3600; loops: Animation.Infinite }
                }
            }
        }
        Image { id: runningIcon; anchors { centerIn: parent; verticalCenterOffset: -70 } width: 130; height: 130; sourceSize: Qt.size(260, 260); source: runningView.shown.icon ?? "" }
        ColumnLayout {
            anchors { top: runningIcon.bottom; topMargin: 26; horizontalCenter: parent.horizontalCenter }
            spacing: 6
            Text { Layout.alignment: Qt.AlignHCenter; text: runningView.shown.name ?? ""; color: Theme.text; font { pixelSize: 32; bold: true } }
            Text { Layout.alignment: Qt.AlignHCenter; text: window.launcher.stopping ? "Closing …" : "opens in its own window"; color: Theme.muted; font.pixelSize: 17 }
            LauncherButton { objectName: "stopButton"; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 12; text: "Stop demo"; enabled: !window.launcher.stopping; onClicked: window.launcher.stop() }
        }
    }

    SettingsDialog {
        id: settingsDialog
        objectName: "settingsDialog"
        launcher: window.launcher
        onStartRequested: demo => window.start(demo)
        // The start can still be waiting for an answer
        onClosed: if (!busyDialog.visible) launcher.forgetVisitor()
    }

    FindDialog { id: findDialog; objectName: "findDialog"; launcher: window.launcher }
    FirmwareDialog { id: firmwareDialog; objectName: "firmwareDialog"; launcher: window.launcher }
    onClosing: close => close.accepted = !firmwareDialog.installing

    LauncherDialog {
        id: hintDialog
        objectName: "hintDialog"
        property var demo: ({})
        readonly property var obstacle: window.launcher.obstacles[demo.id] ?? ({text: "", hint: ""})
        width: Math.min(parent.width - 60, 580)
        title: demo.name ?? ""
        contentItem: RowLayout {
            spacing: 20
            Image { source: hintDialog.demo.icon ?? ""; sourceSize: Qt.size(180, 180); Layout.preferredWidth: 90; Layout.preferredHeight: 90; Layout.alignment: Qt.AlignTop }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 10
                Text { Layout.fillWidth: true; text: hintDialog.demo.description ?? ""; color: Theme.muted; wrapMode: Text.WordWrap; font.pixelSize: 16 }
                Text { Layout.fillWidth: true; text: hintDialog.obstacle.text === "" ? "Ready to go." : hintDialog.obstacle.text; color: hintDialog.obstacle.text === "" ? Theme.accent : Theme.warning; font { pixelSize: 17; bold: true } }
                Text { Layout.fillWidth: true; visible: text !== ""; text: hintDialog.obstacle.hint; color: Theme.text; wrapMode: Text.WordWrap; font.pixelSize: 16 }
            }
        }
        footer: Item {
            implicitHeight: 66
            Row {
                anchors { right: parent.right; rightMargin: 24; top: parent.top }
                spacing: 8
                LauncherButton { text: "Close"; flat: true; onClicked: hintDialog.close() }
                LauncherButton { id: hintWeb; enabled: window.launcher.webInterfaces.length > 0; text: "Web interface"; onClicked: window.openWebInterface(hintWeb) }
                LauncherButton { enabled: window.launcher.networkAddress !== "" && !window.launcher.searching; text: "Switch to network"; onClicked: window.launcher.switchToNetwork() }
                // Lights up as soon as the obstacle is gone
                LauncherButton { text: "Start"; highlighted: true; enabled: hintDialog.obstacle.text === ""; onClicked: { hintDialog.close(); window.start(hintDialog.demo) } }
            }
        }
    }

    LauncherDialog {
        id: busyDialog
        objectName: "busyDialog"
        property var demo: ({})
        property string usedBy
        title: "The array is in use"
        onClosed: window.launcher.forgetVisitor()
        width: Math.min(parent.width - 60, 520)
        contentItem: Text {
            text: "At the moment, " + busyDialog.usedBy + " receives its data. Starting " + (busyDialog.demo.name ?? "") + " would interrupt that."
            color: Theme.text
            wrapMode: Text.WordWrap
            font.pixelSize: 17
        }
        footer: Item {
            implicitHeight: 66
            Row {
                anchors { right: parent.right; rightMargin: 24; top: parent.top }
                spacing: 8
                LauncherButton { text: "Cancel"; flat: true; onClicked: busyDialog.close() }
                LauncherButton { text: "Start anyway"; highlighted: true; onClicked: { window.launcher.launch(busyDialog.demo.id); busyDialog.close() } }
            }
        }
    }

    LauncherDialog {
        id: exitDialog
        objectName: "exitDialog"
        title: "Leave the launcher?"
        width: 360
        contentItem: ColumnLayout {
            spacing: 8
            LauncherButton { text: "Close launcher"; Layout.fillWidth: true; onClicked: window.close() }
            LauncherButton { text: "Shut down computer"; danger: true; enabled: Qt.platform.os === "linux"; Layout.fillWidth: true; onClicked: window.launcher.shutdownComputer() }
            LauncherButton { text: "Cancel"; flat: true; Layout.fillWidth: true; onClicked: exitDialog.close() }
        }
    }

    LauncherDialog {
        id: errorDialog
        objectName: "errorDialog"
        property string message
        property string log
        width: Math.min(parent.width - 60, 760)
        contentItem: ColumnLayout {
            spacing: 12
            Text { Layout.fillWidth: true; text: errorDialog.message; color: Theme.text; textFormat: Text.PlainText; wrapMode: Text.Wrap; font.pixelSize: 17; maximumLineCount: 6; elide: Text.ElideRight }
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(260, logText.implicitHeight + 20)
                visible: errorDialog.log !== ""
                color: Theme.background
                radius: 8
                ScrollView {
                    anchors { fill: parent; margins: 10 }
                    contentWidth: availableWidth
                    TextEdit { id: logText; width: parent.width; text: errorDialog.log; readOnly: true; selectByMouse: true; color: Theme.muted; textFormat: TextEdit.PlainText; wrapMode: TextEdit.WrapAnywhere; font { family: "monospace"; pixelSize: 12 } }
                }
            }
        }
        footer: Item {
            implicitHeight: 66
            LauncherButton { anchors { right: parent.right; rightMargin: 24; top: parent.top } text: "OK"; highlighted: true; onClicked: errorDialog.close() }
        }
    }
    Connections {
        target: window.launcher
        function onFailed(title, message, log) { errorDialog.title = title; errorDialog.message = message; errorDialog.log = log; errorDialog.open() }
    }
}
