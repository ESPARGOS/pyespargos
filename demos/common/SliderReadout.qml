import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// The value of a slider. Tapping it opens the on-screen keypad for exact entry.
Label {
    id: root
    required property var slider
    property bool keypad: true
    property int decimals: slider.stepSize > 0 && slider.stepSize < 1 ? Math.min(6, Math.ceil(-Math.log(slider.stepSize) / Math.LN10 - 1e-9)) : slider.stepSize > 0 ? 0 : 2
    property string unit: ""
    property string title: ""
    property string widthSample: ""
    // A slider that mirrors a backend value leaves the assignment to the backend.
    property bool assign: true
    signal edited(real number)
    function openPad() { pad.active = true }

    objectName: "sliderReadout"
    text: Number(slider.value.toFixed(decimals)).toString()
    horizontalAlignment: Text.AlignRight
    opacity: slider.enabled ? 1 : 0.5
    leftPadding: keypad ? 8 : 0
    rightPadding: leftPadding
    topPadding: keypad ? 6 : 0
    bottomPadding: topPadding
    Layout.minimumWidth: Math.max(28, implicitWidth - leftPadding - rightPadding, sampleMetrics.advanceWidth) + leftPadding + rightPadding
    Layout.preferredWidth: Layout.minimumWidth
    TextMetrics { id: sampleMetrics; font: root.font; text: root.widthSample }
    background: Rectangle {
        visible: root.keypad
        radius: 4
        color: tap.pressed ? Qt.rgba(0.5, 0.5, 0.5, 0.35) : "transparent"
        border.color: Qt.rgba(0.5, 0.5, 0.5, 0.6)
    }
    TapHandler { id: tap; enabled: root.keypad && root.slider.enabled; onTapped: root.openPad() }
    Loader {
        id: pad
        active: false
        sourceComponent: NumberPad {
            title: root.title
            unit: root.unit
            minimum: root.slider.from
            maximum: root.slider.to
            decimals: root.decimals
            onAccepted: number => {
                if (root.assign)
                    root.slider.value = number
                root.edited(number)
            }
            onClosed: pad.active = false
        }
        onLoaded: item.show(root.slider.value)
    }
}
