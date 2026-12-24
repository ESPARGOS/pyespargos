import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../../common" as Common

Common.AppDrawer {
    id: root
    required property var controller
    readonly property var state: controller.state
    title: "Transmitter Settings"
    edge: Qt.LeftEdge
    implicitWidth: 420
    sections: ["transmitter", "calibration"]
    settings.enabled: state.authorized && !state.exclusive && !state.closing

    Button {
        objectName: "txStart"
        text: root.state.playing ? "■ Stop transmission" : "▶ Start transmission"
        Layout.columnSpan: 2
        Layout.fillWidth: true
        enabled: root.settings.enabled
        onClicked: root.controller.toggleTx()
    }
    Button {
        objectName: "txCalibrate"
        text: root.state.calibrating ? "Calibrating…" : "Calibrate RX + TX"
        Layout.columnSpan: 2
        Layout.fillWidth: true
        Material.background: root.state.calibrated ? "#227b3d" : "#c53d3d"
        Material.foreground: "#ffffff"
        enabled: root.state.authorized && !root.state.busy && !root.state.closing
        onClicked: root.controller.calibrate()
    }
    Label { text: root.state.message; Layout.columnSpan: 2; Layout.fillWidth: true; wrapMode: Text.Wrap }
    ProgressBar { Layout.columnSpan: 2; Layout.fillWidth: true; indeterminate: true; visible: root.state.exclusive && !root.state.calibrating }
}
