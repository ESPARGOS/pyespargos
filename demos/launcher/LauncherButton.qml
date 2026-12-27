import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import "."

Button {
    id: button
    property bool danger: false
    font { capitalization: Font.MixedCase; pixelSize: 16; bold: highlighted }
    leftPadding: 14; rightPadding: 14
    Material.foreground: highlighted && !flat ? "#0c1613" : highlighted ? Theme.accent : flat ? Theme.muted : Theme.text
    scale: down ? 0.96 : 1
    Behavior on scale { NumberAnimation { duration: 80 } }
    background: Rectangle {
        implicitHeight: 42
        implicitWidth: 60
        radius: 8
        opacity: button.enabled ? 1 : 0.4
        color: button.danger ? (button.hovered ? "#b93a32" : "#9c2f28")
            : button.flat ? (button.hovered || button.down ? "#18ffffff" : "transparent")
            : button.highlighted ? (button.hovered ? "#4fdc7b" : Theme.accent)
            : (button.hovered || button.down ? "#2b3b45" : "#202d35")
        border { width: button.visualFocus ? 2 : button.flat || button.highlighted ? 0 : 1; color: button.visualFocus ? Theme.text : "#3a4a54" }
        Behavior on color { ColorAnimation { duration: 120 } }
    }
}
