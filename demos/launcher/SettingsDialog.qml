import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."
import "../common" as Common

// All settings of a demo, before it starts
LauncherDialog {
    id: dialog
    required property var launcher
    property var demo: ({})
    property var settings: null
    readonly property var obstacle: launcher.obstacles[demo.id] ?? ({text: "", hint: ""})
    signal startRequested(var demo)

    function show(which) {
        demo = which
        settings = launcher.settingsOf(which.id)
        view.contentItem.contentY = 0
        open()
    }

    width: Math.min(parent.width - 40, 820)
    height: Math.min(parent.height - 40, 900)
    padding: 0
    // Closing by accident would be easy next to so many controls
    closePolicy: Popup.CloseOnEscape

    header: RowLayout {
        spacing: 16
        Image {
            source: dialog.demo.icon ?? ""
            sourceSize: Qt.size(128, 128)
            Layout.preferredWidth: 56
            Layout.preferredHeight: 56
            Layout.margins: 20
            Layout.rightMargin: 0
        }
        ColumnLayout {
            spacing: 2
            Layout.fillWidth: true
            Text { Layout.fillWidth: true; text: dialog.demo.name ?? ""; color: Theme.text; font { pixelSize: 24; bold: true } elide: Text.ElideRight }
            Text {
                Layout.fillWidth: true
                text: dialog.launcher.kiosk ? "Settings for this start" : "Settings for the next starts, until the launcher closes"
                color: Theme.muted
                font.pixelSize: 15
                wrapMode: Text.WordWrap
            }
        }
        ShowAllSwitch {
            panel: settingsPanel
            text: dialog.width < 600 ? "Show all" : "Show all settings"
            Layout.rightMargin: 24
        }
    }

    contentItem: Item {
        ScrollView {
            id: view
            objectName: "settingsView"
            anchors { fill: parent; leftMargin: 24; rightMargin: 8 }
            contentWidth: availableWidth
            clip: true
            SettingsPanel {
                id: settingsPanel
                width: view.availableWidth - 20
                groups: dialog.settings?.groups ?? []
                configManager: manager
                choices: ({
                    "camera.device": dialog.launcher.cameras,
                    "camera.format": dialog.launcher.cameraFormats(manager.value("camera.device") ?? "")
                })
                unavailable: Object.assign({},
                    dialog.launcher.cameras.length ? {} : {
                        "camera.enable": "No camera is connected to this computer",
                        "camera.device": "No camera is connected to this computer",
                        "camera.format": "No camera is connected to this computer"
                    },
                    dialog.launcher.kiosk ? {
                        "generic.kiosk_mode": "Set by the launcher",
                        "generic.kiosk_mode_allow_shutdown": "Set by the launcher"
                    } : {})
            }
        }
        Common.ConfigManager {
            id: manager
            endpoint: dialog.settings
            onEndpointChanged: {
                cache = {}
                fetchAndApply()
            }
        }
        BusyIndicator { anchors.centerIn: parent; running: visible; visible: dialog.opened && dialog.settings?.groups.length === 0 && dialog.settings.error === "" }
        Text {
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 24 }
            visible: text !== ""
            text: dialog.settings?.error ?? ""
            color: Theme.warning
            font.pixelSize: 16
            wrapMode: Text.Wrap
        }
    }

    footer: Item {
        implicitHeight: 74
        Rectangle { width: parent.width; height: 1; color: Theme.border }
        RowLayout {
            anchors { fill: parent; leftMargin: 16; rightMargin: 24; topMargin: 1 }
            spacing: 8
            LauncherButton { objectName: "resetSettings"; flat: true; text: "Reset"; enabled: (dialog.settings?.changes ?? 0) > 0; onClicked: dialog.settings.reset() }
            LauncherButton {
                objectName: "copyDemo"
                flat: true
                enabled: !dialog.launcher.kiosk && (dialog.settings?.groups.length ?? 0) > 0
                text: copied.running ? "Copied" : "Copy YAML"
                onClicked: { dialog.launcher.copyDemo(dialog.demo.id); copied.restart() }
                ToolTip.visible: hovered && !copied.running
                ToolTip.delay: 400
                ToolTip.text: "Configuration file that starts this demo with this array and these settings"
                Timer { id: copied; interval: 1500 }
            }
            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignRight
                text: dialog.obstacle.text
                color: Theme.warning
                font.pixelSize: 15
                elide: Text.ElideRight
            }
            LauncherButton { text: "Close"; flat: true; onClicked: dialog.close() }
            LauncherButton { objectName: "startWithSettings"; text: "Start"; highlighted: true; enabled: dialog.obstacle.text === ""; onClicked: { dialog.startRequested(dialog.demo); dialog.close() } }
        }
    }
}
