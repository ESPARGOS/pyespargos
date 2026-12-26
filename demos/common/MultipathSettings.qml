import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

RowLayout {
    id: root
    required property var configManager
    required property string method
    visible: method === "MUSIC" || method === "Root-MUSIC"
    Layout.columnSpan: 2
    spacing: 16

    HoverHandler { id: hover }
    ToolTip.visible: hover.hovered
    ToolTip.text: "Estimate the number of arrivals from the measurements. Turn off to assume one arrival."

    Label { text: "Multipath"; Layout.preferredWidth: 120 }
    Switch {
        property string configKey: "beamformer.resolve_multiple_arrivals"
        property string configProp: "checked"
        Component.onCompleted: root.configManager.register(this)
        onToggled: root.configManager.onControlChanged(this)
    }
}
