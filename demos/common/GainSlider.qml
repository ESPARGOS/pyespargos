import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

RowLayout {
    id: root
    property alias value: slider.value
    property alias from: slider.from
    property alias to: slider.to
    property alias stepSize: slider.stepSize
    readonly property alias pressed: slider.pressed
    property string toolTipText: ""
    property string valueWidthSample: ""
    property string valueText: Math.round(value).toString()
    readonly property bool hovered: hover.hovered
    // Exact entry: tapping the readout opens the keypad for the slider's own value.
    property bool keypad: true
    property int decimals: stepSize > 0 && stepSize < 1 ? Math.min(6, Math.ceil(-Math.log(stepSize) / Math.LN10)) : stepSize > 0 ? 0 : 2
    property string unit: ""
    property string title: ""
    signal edited()
    spacing: 8
    implicitWidth: 180
    function isUserActive() { return slider.pressed }
    ToolTip.visible: toolTipText.length > 0 && hover.hovered
    ToolTip.text: toolTipText
    HoverHandler { id: hover }
    Slider {
        id: slider
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredWidth: 140
        from: 0
        to: 76
        stepSize: 1
        value: 32
        onPressedChanged: if (!pressed) root.edited()
        onMoved: if (!pressed) root.edited()
    }
    SliderReadout {
        slider: slider
        text: root.valueText
        keypad: root.keypad
        decimals: root.decimals
        unit: root.unit
        title: root.title
        widthSample: root.valueWidthSample
        onEdited: root.edited()
    }
}
