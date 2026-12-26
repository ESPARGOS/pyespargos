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
        id: methodSelector
        objectName: "beamformingMethod"
        Layout.preferredWidth: 180
        model: ["Bartlett", "MVDR", "MUSIC", "Root-MUSIC"]
        property string configKey: "beamformer.method"
        property string configProp: "currentIndex"
        property var encode: function(v) { return model[v] }
        property var decode: function(v) { return Math.max(0, model.indexOf(v)) }
        Component.onCompleted: root.configManager.register(this)
        onActivated: root.configManager.onControlChanged(this)
    }
    MultipathSettings { configManager: root.configManager; method: methodSelector.currentText }
    PolarizationDisplaySettings { configManager: root.configManager }
}
