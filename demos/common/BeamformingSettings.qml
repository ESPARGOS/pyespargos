import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GridLayout {
    id: root
    property var configManager
    columns: 2
    columnSpacing: 16
    rowSpacing: 8
    Layout.columnSpan: 2
    Layout.fillWidth: true
    Label { text: "Beamforming"; color: "#9fb3c8"; Layout.columnSpan: 2 }
    Label { text: "Method"; Layout.preferredWidth: 120 }
    ComboBox {
        id: method
        objectName: "beamformingMethod"
        Layout.preferredWidth: 180
        model: ["Bartlett", "MVDR", "MUSIC", "Root-MUSIC"]
        property string configKey: "beamformer.type"
        property string configProp: "currentIndex"
        property var encode: function(v) { return model[v] }
        property var decode: function(v) { return Math.max(0, model.indexOf(v)) }
        Component.onCompleted: root.configManager.register(this)
        onActivated: root.configManager.onControlChanged(this)
    }
    Label { text: "Resolve multiple arrivals"; visible: smoothing.visible }
    Switch {
        id: smoothing
        visible: method.currentText !== "Bartlett"
        property string configKey: "beamformer.resolve_multiple_arrivals"
        property string configProp: "checked"
        Component.onCompleted: root.configManager.register(this)
        onToggled: root.configManager.onControlChanged(this)
        ToolTip.visible: hovered
        ToolTip.text: "Use the packet history to resolve additional arrivals when the measurements support them."
    }
    PolarizationDisplaySettings { configManager: root.configManager }
}
