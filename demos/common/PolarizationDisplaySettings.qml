import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GridLayout {
    id: root
    property var configManager
    columns: 2
    columnSpacing: 16
    Layout.columnSpan: 2
    Layout.fillWidth: true
    RowLayout {
        Layout.columnSpan: 2
        spacing: root.columnSpacing
        HoverHandler { id: hover }
        ToolTip.visible: hover.hovered
        ToolTip.text: show.enabled
            ? "Draw an ellipse at each measured direction. Its tilt and shape show how the electric field rotates.\n"
              + "Turn off to hide the ellipses. Direction estimation still uses the antenna feed selections."
            : "Polarization needs measurements from both antenna feeds. Select Random for the RF input\n"
              + "and collect more packets."
        Label { text: "Polarization"; Layout.preferredWidth: 120; enabled: show.enabled }
        Switch {
            enabled: overlayModel.polarizationAvailable
            id: show
            objectName: "showPolarization"
            property string configKey: "beamformer.polarization_mode"
            property string configProp: "checked"
            property var encode: function(value) { return value ? "show" : "incorporate" }
            property var decode: function(value) { return value === "show" }
            Component.onCompleted: root.configManager.register(this)
            onToggled: root.configManager.onControlChanged(this)
        }
    }
    Label { text: "Equal ellipse sizes"; visible: show.enabled && show.checked }
    Switch {
        visible: show.enabled && show.checked
        property string configKey: "beamformer.normalize_polarization"
        property string configProp: "checked"
        Component.onCompleted: root.configManager.register(this)
        onToggled: root.configManager.onControlChanged(this)
        ToolTip.visible: hovered
        ToolTip.text: "By default the ellipse size follows the received power."
    }
    Label { text: "Grid spacing"; visible: show.enabled && show.checked }
    GainSlider {
        visible: show.enabled && show.checked
        Layout.preferredWidth: 180
        from: 8; to: 128; stepSize: 1
        valueText: Math.round(value) + " px"
        property string configKey: "beamformer.grid_spacing"
        property string configProp: "value"
        Component.onCompleted: root.configManager.register(this)
        onEdited: root.configManager.onControlChanged(this)
    }
    Label { text: "Phasor speed"; visible: show.enabled && show.checked }
    GainSlider {
        visible: show.enabled && show.checked
        Layout.preferredWidth: 180
        from: 0; to: 8; stepSize: 0.25
        valueText: value === 0 ? "Paused" : value.toFixed(2) + " Hz"
        property string configKey: "beamformer.polarization_speed"
        property string configProp: "value"
        Component.onCompleted: root.configManager.register(this)
        onEdited: root.configManager.onControlChanged(this)
    }
}
