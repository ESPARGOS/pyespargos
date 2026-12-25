import QtQuick
import QtQuick.Controls
import "."

// An array in the list. A click on its name uses only this one, the box adds it to the others.
Rectangle {
    id: chip
    property alias text: label.text
    property bool selected: false
    signal chosen()
    signal toggled()

    implicitWidth: row.implicitWidth
    implicitHeight: 42
    radius: 8
    color: selected ? "#202d35" : "#b0151f26"
    border { width: 1; color: selected ? "#3a4a54" : Theme.border }

    Row {
        id: row
        TickBox {
            objectName: "tick:" + chip.text
            height: chip.height
            ticked: chip.selected
            Accessible.name: "Use " + chip.text + " too"
            onClicked: chip.toggled()
            ToolTip.visible: hovered && !ticked
            ToolTip.delay: 600
            ToolTip.text: "Use together with the others"
        }
        LauncherButton {
            id: label
            height: chip.height
            flat: true
            leftPadding: 2
            rightPadding: 12
            Accessible.name: "Use only " + text
            onClicked: chip.chosen()
        }
    }
}
