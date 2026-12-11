import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

// A number shown on a button. Tapping it opens the on-screen keypad.
Button {
    id: root
    property real value: 0
    property real minimum: -1e9
    property real maximum: 1e9
    property int decimals: 3
    property string unit: ""
    property string title: ""
    // Controls that mirror a backend value leave the assignment to the backend.
    property bool assignOnEdit: true
    signal edited(real number)

    function format(number) { return Number(Number(number).toFixed(decimals)).toString() }
    readonly property bool editing: pad.active
    function openPad() { pad.active = true }
    function commit(number) {
        if (assignOnEdit)
            value = number
        edited(number)
    }

    text: format(value) + (unit.length ? " " + unit : "")
    implicitWidth: Math.max(100, implicitContentWidth + leftPadding + rightPadding)
    font.capitalization: Font.MixedCase
    Accessible.name: title
    onClicked: openPad()

    Loader {
        id: pad
        active: false
        sourceComponent: NumberPad {
            title: root.title
            unit: root.unit
            minimum: root.minimum
            maximum: root.maximum
            decimals: root.decimals
            onAccepted: number => root.commit(number)
            onClosed: pad.active = false
        }
        onLoaded: item.show(root.value)
    }
}
